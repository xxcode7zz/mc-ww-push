"""MC-WW 交互地图的定位引擎：读出玩家世界坐标，并判断当前处于哪个场景。

**为什么用 OCR 而不是图像匹配**

参考实现（IMao）的做法是：预先从地图底图提特征点存成 ``Map_features.yml``，
每帧截小地图去和底图做 SURF 匹配 + RANSAC 求单应，从而反推玩家在哪。
这条路我们走不通，也不该走：

* 底图不在它的仓库里（``Assets/`` 只有风景图），拿不到就没法提特征；
* 底图随游戏版本变化，维护成本高；
* OpenCV 5 已经没有 ``xfeatures2d``（SURF 在其中），只剩 SIFT/ORB。

所以这里改成 **OCR 为主**：游戏左下角本来就会显示世界坐标，直接读它。
唯一前提是玩家在游戏设置里打开坐标显示 —— 这一点在页面里会明确提示。
代价是每帧多一次 OCR，换来的是「不依赖底图、不随版本失效、坐标精确到整数」。

**屏幕区域怎么定**

IMao 把界面元素位置硬编码在 1600×900 基准上，运行时按窗口实际大小等比
缩放。直接照抄这一套会有个坑：游戏的「界面缩放」设置会改变小地图在屏幕上
的尺寸，而它**不按窗口分辨率等比缩放**。同一台机器上按 1600×900 基线算出
的圆心是 (103,96)，实机画面的真实圆心是 (138,159) —— 差 62 像素，点位会整体
飘到小地图外面。

所以小地图改成**运行时检测**（:func:`detect_minimap_circle`），检测失败才退回
按比例推算。只有坐标读数区还沿用固定矩形（那块区域对精度要求低，且文字
位置不随 UI 缩放明显偏移）：

    小地图       检测出来的圆心与半径（退化时按 MINIMAP_CENTER_RATIO 推算）
    世界坐标读数 (27,865) - (160,898)

**坐标链**

    游戏显示的世界坐标  --×1.205 + 场景原点-->  图像坐标
    图像坐标差 × 小地图比例 + 小地图中心       -->  小地图上的屏幕坐标

其中「小地图比例」= ``1 - (1.25 - 窗口宽度/1600)``：窗口越宽，小地图相对
地图的比例越接近 1:1。这个 1.25 也是实测值。
"""

import re
import threading
import time

import cv2
import numpy as np

from ok import Logger

from . import map_data

logger = Logger.get_logger(__name__)

# 界面元素的基准分辨率。IMao 的硬编码坐标全部基于它，运行期等比缩放。
BASELINE_WIDTH = 1600.0
BASELINE_HEIGHT = 900.0

# 小地图区域（基准分辨率下的左上/右下角）—— **生产代码已不再使用**。
#
# 留着它只有两个用途：给 :func:`_scaled_rect` 的回归用例当对照基准，以及
# 说明「为什么不能靠硬编码」。参考实现在 1600×900 上标定出 (30,23)-(184,177)，
# 但那是它自己的游戏 UI 缩放设置下的结果；实测某台机器 1536×864 的真实小地图
# 是圆心 (138,159)、半径 94，而按本矩形推出来是 (103,96)、半径 74 —— 圆心差
# 62 像素，圆还没盖住真正的地图区域。
#
# 差异来源是游戏的「界面缩放」设置：UI 缩放一改，小地图在屏幕上就跟着变，
# 它并不严格按窗口分辨率等比缩放。所以运行时用圆检测量出来
# （见 :func:`detect_minimap_circle`）；检测失败时用下面那组比例兜底。
MINIMAP_RECT = (30.0, 23.0, 184.0, 177.0)

# 小地图圆心的相对位置（占窗口宽/高的比例），由实机 1536×864 标定，
# 并在 1600×900、1920×1080 上验证一致（见 :func:`detect_minimap_circle`
# 旁的多分辨率说明）。自动标定失败时用这组比例，比 MINIMAP_RECT 准得多。
MINIMAP_CENTER_RATIO = (0.0898, 0.1840)

# 小地图半径占窗口**高度**的比例，同上。
MINIMAP_RADIUS_RATIO = 0.1088

# 判定「检出的圆真的是小地图」所需的最小边界显著性。
#
# 霍夫圆在纯噪声上也会「检出」圆（随机噪点里总有一圈碰巧符合投票），所以
# 必须验一下圆边界是不是真的存在。判据取「沿极坐标的径向灰度剖面里，半径
# 处那道跳变比其它半径强多少倍」。实测分布：
#
#     真机帧（1280×720 ~ 2560×1440 各缩放）  11.7 ~ 19.4
#     纯噪声（20 个随机种子）                 2.5 ~  5.8
#     黑屏                                   0（没有梯度）
#
# 两侧留够余量取 8.0。注意这个数是**比值**，不是绝对亮度差，所以窗口分辨率、
# 画质档位、甚至地图地形偏单调都不影响它 —— 只要小地图外圈那道明暗分界还在。
MINIMAP_RING_MIN_CONTRAST = 8.0

# 世界坐标读数区域（基准分辨率下）
COORDINATE_RECT = (27.0, 865.0, 160.0, 898.0)

# 小地图相对地图的缩放基准。窗口宽度等于基准宽时，比例 = 1 - (1.25 - 1) = 0.75。
MINIMAP_SCALE_BASE = 1.25

# OCR 前把坐标区域放大的倍率。基准分辨率下该区域只有 133×33 像素，
# 中间还夹着千位分隔符，不放大基本读不出来。按从快到慢的顺序试：
# 4 倍通常够用，小窗口（1280×720）下 6/8 倍更稳。
OCR_UPSCALES = (4, 6, 8)
OCR_UPSCALE = OCR_UPSCALES[0]

# 合法的分隔符。游戏里可能显示成 123,456 / 123.456 / 123：456（不同语言版本）。
_SEPARATORS = ".,:：，"
_SEPARATOR_TABLE = str.maketrans({char: "|" for char in _SEPARATORS})
_LETTER_PATTERN = re.compile(r"[A-Za-z]")


# ---------------------------------------------------------------- 屏幕布局


class ScreenLayout:
    """把界面元素位置换算到当前窗口的实际像素。

    小地图的几何有两个来源：

    * **标定值**（推荐）：:func:`detect_minimap_circle` 从真实画面上量出圆心
      与半径，通过 ``circle`` 参数传进来。这是唯一能应对游戏「界面缩放」
      设置的做法 —— 那个设置不按窗口分辨率等比变化，硬编码必偏。
    * **比例兜底**：没有标定值时，用实机测出的 :data:`MINIMAP_CENTER_RATIO`
      / :data:`MINIMAP_RADIUS_RATIO` 按窗口尺寸推算。比原来的
      :data:`MINIMAP_RECT` 准得多，但不如标定。
    """

    __slots__ = ("width", "height", "minimap", "coordinate", "minimap_scale",
                 "calibrated")

    def __init__(self, width, height, circle=None):
        self.width = float(width)
        self.height = float(height)
        horizontal = self.width / BASELINE_WIDTH
        vertical = self.height / BASELINE_HEIGHT
        self.coordinate = _scaled_rect(COORDINATE_RECT, horizontal, vertical)

        if circle is not None:
            center_x, center_y, radius = circle
            self.minimap = (round(center_x - radius), round(center_y - radius),
                            round(radius * 2), round(radius * 2))
            self.calibrated = True
        else:
            # 兜底：按实机测出的比例放。半径以高度为基准 —— 小地图是正圆，
            # 窗口不是 16:9 时按宽度算会随宽高比拉伸。
            center_x = self.width * MINIMAP_CENTER_RATIO[0]
            center_y = self.height * MINIMAP_CENTER_RATIO[1]
            radius = self.height * MINIMAP_RADIUS_RATIO
            self.minimap = (round(center_x - radius), round(center_y - radius),
                            round(radius * 2), round(radius * 2))
            self.calibrated = False

        # 小地图上「1 图像像素」对应多少屏幕像素。标定过就按「实测半径 /
        # 基准半径」反推，这样比例随真实圆的大小走，不再假设固定 1.25。
        if self.calibrated:
            baseline_radius = BASELINE_HEIGHT * MINIMAP_RADIUS_RATIO
            self.minimap_scale = self.minimap_radius / baseline_radius * (
                1.0 - (MINIMAP_SCALE_BASE - self.height / BASELINE_HEIGHT))
        else:
            self.minimap_scale = 1.0 - (MINIMAP_SCALE_BASE - self.width / BASELINE_WIDTH)

    @property
    def minimap_center(self):
        x, y, w, h = self.minimap
        return x + w / 2.0, y + h / 2.0

    @property
    def minimap_radius(self):
        return self.minimap[2] / 2.0

    @property
    def minimap_world_radius(self):
        """小地图圆形区域覆盖的世界半径（米）。

        换算：屏幕半径 → 图像像素（除以 minimap_scale）→ 世界米（除以 1.205）。
        用于筛「玩家附近的点位」，取这个值比拍一个固定半径更准。
        """
        if self.minimap_scale <= 0:
            return 0.0
        image_radius = self.minimap_radius / self.minimap_scale
        return image_radius / map_data.WORLD_TO_IMAGE_SCALE

    def item_on_minimap(self, player_world, item_world):
        """玩家在 ``player_world`` 时，坐标 ``item_world`` 的点位落在小地图哪里。

        返回 ``(screen_x, screen_y)``。y 轴取反：世界 y 增大是向北，屏幕 y 增大是向下。
        """
        center_x, center_y = self.minimap_center
        scale = self.minimap_scale * map_data.WORLD_TO_IMAGE_SCALE
        delta_x = item_world[0] - player_world[0]
        delta_y = item_world[1] - player_world[1]
        return center_x + delta_x * scale, center_y + delta_y * scale

    def __repr__(self):
        return (f"ScreenLayout({self.width:.0f}x{self.height:.0f}, "
                f"minimap={self.minimap}, scale={self.minimap_scale:.3f})")


def _scaled_rect(rect, horizontal, vertical):
    left, top, right, bottom = rect
    x1, y1 = left * horizontal, top * vertical
    x2, y2 = right * horizontal, bottom * vertical
    return round(x1), round(y1), round(max(1, x2 - x1)), round(max(1, y2 - y1))


def detect_minimap_circle(frame, search=None):
    """从真实画面里量出小地图圆的 ``(center_x, center_y, radius)``。

    为什么要检测而不是写死：游戏有「界面缩放」设置，小地图在屏幕上的大小
    跟着它变，而它**不按窗口分辨率等比缩放**。同一台机器上，按 1600×900
    基线硬编码算出来的圆心是 (103,96)，实际画面的圆心是 (138,159) —— 差了
    62 像素，画上去的点位会整体飘到小地图外面。

    检测只用左上角那块（小地图固定在那个位置），既省时间又不会误检到别处
    的圆形 UI。实测 8ms 左右，所以只在分辨率变化或首次启动时做一次，不是
    每帧都跑。

    返回 ``None`` 表示没找到（比如玩家把 HUD 关了、或者正开着大地图）。
    """
    if frame is None or getattr(frame, "size", 0) == 0:
        return None
    height, width = frame.shape[:2]
    if width <= 0 or height <= 0:
        return None

    if search is None:
        search = (0, 0, int(width * 0.22), int(height * 0.35))
    left, top, right, bottom = search
    left = max(0, int(left))
    top = max(0, int(top))
    right = min(width, int(right))
    bottom = min(height, int(bottom))
    if right - left < 20 or bottom - top < 20:
        return None

    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    roi = gray[top:bottom, left:right]
    roi = cv2.medianBlur(roi, 5)

    # 半径范围放宽一些：1080p 下约 116px，720p 下约 78px，
    # 用窗口短边做基准比写死像素稳。
    shortest = min(width, height)
    min_radius = max(20, int(shortest * 0.05))
    max_radius = max(min_radius + 2, int(shortest * 0.16))
    circles = cv2.HoughCircles(
        roi, cv2.HOUGH_GRADIENT, dp=1, minDist=min_radius * 2,
        param1=120, param2=45, minRadius=min_radius, maxRadius=max_radius)
    if circles is None or len(circles[0]) == 0:
        return None

    center_x, center_y, radius = circles[0][0]
    center_x += left
    center_y += top

    # 霍夫圆在纯噪声上也会「检出」圆，必须验一下半径处真的有边。真机的小
    # 地图外圈是一道明确的明暗分界，径向灰度剖面在半径处会有一个尖峰；噪声
    # 的剖面是平的随机起伏。这个检查顺带挡掉了「HUD 被隐藏」的黑屏。
    ring_score = _ring_sharpness(gray, center_x, center_y, radius)
    if ring_score < MINIMAP_RING_MIN_CONTRAST:
        logger.debug(
            f"小地图候选圆 ({center_x:.0f},{center_y:.0f}) r={radius:.0f} "
            f"边界显著度 {ring_score:.1f} 过低，判定为误检")
        return None
    return float(center_x), float(center_y), float(radius)


def _ring_sharpness(gray, center_x, center_y, radius):
    """量圆边界有多显著：``半径处剖面跳变 / 其它半径的典型跳变``。

    做法是沿极坐标把圆环展开 —— 对每个采样半径取一整圈圆周上像素的灰度
    均值，得到一条「灰度随半径变化」的剖面。真正的小地图在半径处有一步
    明暗跳变，剖面上的峰值远高于其它位置；噪声的剖面各半径起伏相当，比值
    接近 1。

    这个指标比「环上灰度标准差」可靠：噪声的标准差很大（噪点本身就是高
    方差），但它的**径向结构**是平的，所以比值低；而真实边界的方差可能
    不大，但集中在半径这一道线上，比值高。
    """
    height, width = gray.shape[:2]
    inner = radius * 0.78
    outer = radius * 1.22
    if inner < 2:
        return 0.0
    # 圆靠近画面边缘时，外圈会有一部分取不到。不直接放弃，而是把采样范围
    # 收缩到画面内、并用 BORDER_REPLICATE 兜住越界点 —— 少采到一点外圈
    # 仍然够判断边界在不在，直接返回 0 会把「贴边的真小地图」误判成误检。
    far_x = min(center_x, width - 1 - center_x)
    far_y = min(center_y, height - 1 - center_y)
    outer = min(outer, far_x, far_y)
    if outer <= inner + 1:
        return 0.0

    frame = gray.astype(np.float32)
    angles = np.linspace(0.0, 2.0 * np.pi, 120, endpoint=False)
    cos_a = np.cos(angles).astype(np.float32).reshape(1, -1)
    sin_a = np.sin(angles).astype(np.float32).reshape(1, -1)
    samples = np.linspace(inner, outer, 36, dtype=np.float32)

    profile = np.empty(len(samples), dtype=np.float32)
    for index, sample_radius in enumerate(samples):
        # 一次取一整圈：把圆周五点映射成 remap 需要的坐标网格
        xs = center_x + sample_radius * cos_a
        ys = center_y + sample_radius * sin_a
        ring = cv2.remap(frame, xs, ys, cv2.INTER_LINEAR,
                         borderMode=cv2.BORDER_REPLICATE)
        profile[index] = float(ring.mean())

    steps = np.abs(np.diff(profile))
    peak = float(steps.max())
    typical = float(np.median(steps))
    if peak <= 0.0:
        return 0.0
    # 中位数可能为 0（地图色块极其均匀），这时用「峰 / 极小量」会得到天文
    # 数字。加一个和图像对比度同量级的下限，让比值保持在有意义范围。
    return peak / max(typical, 0.05)


def layout_for_frame(frame, circle=None):
    height, width = frame.shape[:2]
    if circle is None:
        circle = detect_minimap_circle(frame)
    return ScreenLayout(width, height, circle=circle)


# ---------------------------------------------------------------- OCR 读数


def parse_coordinate_text(text):
    """把 OCR 文本解析成世界坐标 ``(x, y)``，不合法时返回 ``None``。

    规则照抄 IMao 的 ``IsValidSingleOCRForCoords``，逐条都有原因：

    * **不能含字母** —— 坐标旁边常见的 ``m``、``X:`` 之类会把数字带偏；
    * **恰好两个分隔符** —— 三个整数、中间两个分隔符才是坐标；四个数字
      （比如混进了别的 UI 文本）要拒掉；
    * **三段都必须是整数** —— 第三段是高度，不用但必须存在，用来确认格式对。
    """
    if not text:
        return None
    text = text.strip()
    if _LETTER_PATTERN.search(text):
        return None
    normalised = text.translate(_SEPARATOR_TABLE)
    if normalised.count("|") != 2:
        return None
    parts = normalised.split("|")
    try:
        values = [int(part.strip()) for part in parts]
    except (TypeError, ValueError):
        return None
    if len(values) != 3:
        return None
    return float(values[0]), float(values[1])


# 宽容模式：OCR 偶尔把逗号吃成空格（``-1234 56789 12``），要求三个整数
# 之间恰好各有一个空格。只在严格解析全部失败后才用，避免把正常文本误认。
_LENIENT_PATTERN = re.compile(r"^\s*(-?\d+)\s+(-?\d+)\s+(-?\d+)\s*$")


def parse_coordinate_text_lenient(text):
    if not text:
        return None
    text = text.strip()
    if _LETTER_PATTERN.search(text):
        return None
    match = _LENIENT_PATTERN.match(text)
    if match is None:
        return None
    try:
        return float(match.group(1)), float(match.group(2))
    except ValueError:
        return None


def parse_ocr_rows(rows, lenient=False):
    """从 ``[(text, score), ...]`` 里挑出唯一一条合法坐标。

    要求「唯一」是 IMao 的取舍：宁可这一帧不出结果，也不要把两个候选的
    平均值当坐标 —— 那种错误不会报错，只会让标记慢慢漂移。
    """
    parser = parse_coordinate_text_lenient if lenient else parse_coordinate_text
    candidates = []
    for text, score in rows:
        if score is not None and score < 0.85:
            continue
        coordinate = parser(text)
        if coordinate is not None:
            candidates.append((coordinate, text, score or 0.0))
    if len(candidates) != 1:
        return None
    return candidates[0]


def crop_coordinate_area(frame, layout):
    x, y, w, h = layout.coordinate
    height, width = frame.shape[:2]
    x2 = min(width, x + w)
    y2 = min(height, y + h)
    if x >= x2 or y >= y2:
        return None
    return frame[y:y2, x:x2]


def prepare_for_ocr(image, upscale=OCR_UPSCALE, binary=False):
    """把坐标区域放大并转成 OCR 友好的三通道图。

    实测结论（见下），所以默认**不二值化**：

    * 纯灰度放大：``-1234,56789,12`` 识别稳定，4/6/8 倍都对；
    * Otsu 二值化：常把逗号吃成空格或句点（``-1234 56789.12``），
      因为二值化会把细小的分隔符笔画一起抹掉。

    坐标区域本来就小（1280×720 下只有 106×26），放大是必须的；二值化
    则是有害的，只有在灰度失败时作为备选变体才值得一试。
    """
    if image is None or image.size == 0:
        return None
    height, width = image.shape[:2]
    if upscale and upscale > 0:
        image = cv2.resize(image, (int(width * upscale), int(height * upscale)),
                           interpolation=cv2.INTER_CUBIC)
    if image.ndim == 3:
        image = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    if binary:
        _, image = cv2.threshold(image, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    # OCR 库普遍要求三通道输入
    return cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)


def ocr_variants(crop):
    """按「先灰度、再多倍率、最后二值化」的顺序产出待识别图。

    坐标读数只占一帧里极小一块，多试两三种变体的总开销仍远低于一次推理，
    而收益是把小窗口下的识别率从「经常读不出来」拉回到可用。
    """
    for scale in OCR_UPSCALES:
        image = prepare_for_ocr(crop, scale)
        if image is not None:
            yield f"gray@{scale}", image
    for scale in OCR_UPSCALES:
        image = prepare_for_ocr(crop, scale, binary=True)
        if image is not None:
            yield f"otsu@{scale}", image


def read_world_coordinate(frame, layout=None, ocr=None):
    """从整帧截图里读出玩家世界坐标。

    返回 ``(x, y, 原始文本, 置信度)``，读不到返回 ``None``。
    """
    if frame is None:
        return None
    if layout is None:
        layout = layout_for_frame(frame)
    crop = crop_coordinate_area(frame, layout)
    if crop is None or crop.size == 0:
        return None
    if ocr is None:
        ocr = default_ocr()
    if ocr is None:
        return None

    for variant_name, image in ocr_variants(crop):
        try:
            rows = ocr(image)
        except Exception as error:
            logger.debug(f"OCR 变体 {variant_name} 识别失败：{error}")
            continue
        if not rows:
            continue
        parsed = parse_ocr_rows(rows)
        if parsed is not None:
            (world_x, world_y), text, score = parsed
            return world_x, world_y, text, score
        # 严格解析失败时给宽容模式一次机会：OCR 可能把逗号吃成了空格。
        parsed = parse_ocr_rows(rows, lenient=True)
        if parsed is not None:
            (world_x, world_y), text, score = parsed
            logger.debug(f"坐标靠宽容解析读出：{text!r}")
            return world_x, world_y, text, score
    return None


# ---------------------------------------------------------------- OCR 后端


def _ocr_rows_from_paddle(lib, image):
    results = lib.predict(image)
    if not results:
        return []
    result = results[0]
    texts = result.get("rec_texts") or []
    scores = result.get("rec_scores") or []
    return list(zip(texts, [float(score) for score in scores]))


def _ocr_rows_from_rapid(lib, image):
    result = lib(image, use_det=True, use_cls=False, use_rec=True)
    texts = getattr(result, "txts", None)
    scores = getattr(result, "scores", None)
    if texts is None:
        return []
    return list(zip(texts, [float(score) for score in (scores or [])]))


def _ocr_rows_from_flat_list(results):
    """dgocr / onnxocr 都返回 ``[[ [pos, (text, score)], ... ]]``。"""
    rows = []
    for image_result in results or ():
        for item in image_result or ():
            try:
                text, score = item[1]
            except (IndexError, TypeError, ValueError):
                continue
            rows.append((text, float(score)))
    return rows


def ocr_config_from(config):
    """从 ok 配置里取出「默认 OCR 库」的那一段。

    ok 的 ``ocr`` 配置有两种历史形态：老版本直接是 ``{lib: ..., params: ...}``，
    新版本是 ``{default: {lib: ...}, other_lib: {...}}``。``TaskExecutor`` 在
    初始化时会把老形态包装成新形态，但我们在它之前就可能要用，所以两种都认。
    """
    if not isinstance(config, dict):
        return {}
    section = config.get("ocr")
    if not isinstance(section, dict):
        return {}
    if isinstance(section.get("default"), dict):
        return section["default"]
    return section


def build_ocr_runner(lib_name, lib):
    """把不同 OCR 库的返回值统一成 ``[(text, score)]``。

    异常在这里就地吃掉：OCR 会在后台循环里每帧调用，一次推理失败（模型
    未就绪、显存抖动）不应该把整个定位线程打死。
    """
    if lib_name == "paddleocr":
        raw = lambda image: _ocr_rows_from_paddle(lib, image)
    elif lib_name == "rapidocr":
        raw = lambda image: _ocr_rows_from_rapid(lib, image)
    elif lib_name == "dgocr":
        raw = lambda image: _ocr_rows_from_flat_list(lib.run(image))
    elif lib_name == "onnxocr":
        raw = lambda image: _ocr_rows_from_flat_list(lib.ocr(image))
    else:
        return None

    def run(image):
        try:
            return raw(image)
        except Exception as error:
            logger.debug(f"OCR 识别失败：{error}")
            return []

    return run


def default_ocr():
    """取 ok 当前配置的 OCR 库，包成 ``ocr(image) -> [(text, score)]``。

    不直接调 ``task.ocr``：那需要一个 Task 实例，而定位循环要在后台线程
    独立跑（不跟着任务生命周期），所以这里按 ``task.ocr_fun`` 的分派规则
    自己再包一层。

    优先复用 ``executor.ocr_lib()`` 已经实例好的库 —— OCR 模型加载要几秒，
    另起一份会让内存和启动时间都翻倍。
    """
    from ok import og

    executor = getattr(og, "executor", None)
    if executor is not None:
        try:
            config = getattr(executor, "config", None)
            lib_name = ocr_config_from(config).get("lib")
            lib = executor.ocr_lib("default")
            runner = build_ocr_runner(lib_name, lib)
            if runner is not None:
                return runner
        except Exception as error:
            logger.debug(f"复用 executor 的 OCR 库失败，尝试自建：{error}")

    # 兜底：自己按配置创建一个。用于没走完整初始化流程的场景（例如只开地图页）。
    config = getattr(og, "config", None)
    ocr_config = ocr_config_from(config)
    lib_name = ocr_config.get("lib")
    if not lib_name:
        logger.debug("未配置 OCR 库，交互地图无法读取坐标")
        return None
    try:
        lib = _create_ocr_lib(lib_name, ocr_config)
    except Exception as error:
        logger.warning(f"创建 OCR 库（{lib_name}）失败：{error}")
        return None
    return build_ocr_runner(lib_name, lib)


def _create_ocr_lib(lib_name, ocr_config):
    """按 ``TaskExecutor._create_ocr_lib`` 的参数约定创建 OCR 实例。"""
    params = dict(ocr_config.get("params") or {})
    if lib_name == "paddleocr":
        from paddleocr import PaddleOCR
        params.setdefault("use_textline_orientation", False)
        params.setdefault("use_doc_unwarping", False)
        params.setdefault("use_doc_orientation_classify", False)
        return PaddleOCR(**params)
    if lib_name == "rapidocr":
        from rapidocr import RapidOCR
        params.setdefault("Global.use_cls", False)
        params.setdefault("Global.max_side_len", 100000)
        params.setdefault("Global.min_side_len", 0)
        params.setdefault("EngineConfig.onnxruntime.use_dml", False)
        return RapidOCR(params=params)
    if lib_name == "dgocr":
        from dgocr import DGOCR
        return DGOCR(**params)
    if lib_name == "onnxocr":
        from onnxocr.onnx_paddleocr import ONNXPaddleOcr
        return ONNXPaddleOcr(
            use_angle_cls=False,
            use_npu=params.get("use_npu", True),
            use_openvino=params.get("use_openvino", False),
        )
    raise ValueError(f"unsupported ocr lib: {lib_name}")


# ---------------------------------------------------------------- 场景判定


class SceneGuess:
    """场景猜测结果。``score`` 越大越可信，通常在 0–1.5 之间。

    ``nearest`` 是玩家到该场景最近点位的距离（米），搜索半径内没有任何
    点位时为 ``None`` —— 不要用 0 代替，那看起来像「点位就在脚下」。
    """

    __slots__ = ("scene_id", "score", "nearby", "nearest", "in_range")

    def __init__(self, scene_id, score, nearby, nearest, in_range):
        self.scene_id = scene_id
        self.score = score
        self.nearby = nearby
        self.nearest = nearest
        self.in_range = in_range

    def __repr__(self):
        nearest = "-" if self.nearest is None else f"{self.nearest:.0f}"
        return (f"SceneGuess(scene={self.scene_id}, score={self.score:.2f}, "
                f"nearest={nearest}, nearby={self.nearby})")


class SceneDetector:
    """用「这个坐标在哪个场景的点位分布里更像」来判断当前场景。

    IMao 用特征匹配判断场景；没有底图就只能换信号。踩过一次坑之后，
    这里的判据是两个量：

    1. **最近点距离**（主要信号）：真实场景里玩家脚下几乎总有点位，所以
       最近点距离接近 0；错误场景哪怕包围盒套得上，最近点也几十上百米。
       只用「附近点位数」是不行的 —— 大世界点位最多（1.6 万个），会把
       泰缇斯、阿维纽林全部盖掉。
    2. **包围盒命中**（辅助信号）：坐标落在某场景的包围盒内给一点加成，
       用来处理「玩家在空旷地带、周围根本没点位」的情况。

    两者合成 ``score = 1/(1+最近距离/50) + 命中包围盒? 0.5``。这个权重是
    拿真实数据回测出来的：单看包围盒会把泰缇斯判成大世界，单看最近距离
    在空旷地带会全盘落空。

    仍然不是百分之百可靠，所以页面允许手动锁定场景，自动判定只作为默认值。
    """

    # 找最近点的搜索半径（米）。超出就当作「这个场景里没有点位」。
    SEARCH_RADIUS = 600.0
    # 附近点数的统计半径，用于日志与排序兜底。
    NEARBY_RADIUS = 200.0
    # 距离衰减尺度：距离 50m 时得分降到一半。
    DISTANCE_DECAY = 50.0
    # 命中包围盒的加成。
    RANGE_BONUS = 0.5

    def __init__(self, config_folder=None):
        self.config_folder = config_folder
        self._datasets = {}
        self._ranges = {}

    def dataset(self, scene_id):
        if scene_id not in self._datasets:
            self._datasets[scene_id] = map_data.load_dataset(
                scene_id, config_folder=self.config_folder)
        return self._datasets[scene_id]

    def _range(self, scene_id):
        """场景的世界坐标包围盒（不加余量）。数据集为空时返回 ``None``。"""
        if scene_id in self._ranges:
            return self._ranges[scene_id]
        dataset = self.dataset(scene_id)
        if not dataset.points:
            self._ranges[scene_id] = None
            return None
        xs = [point.world_x for point in dataset.points]
        ys = [point.world_y for point in dataset.points]
        result = (min(xs), max(xs), min(ys), max(ys))
        self._ranges[scene_id] = result
        return result

    def guess(self, world_x, world_y, top=3):
        """按可信度排序返回候选场景。"""
        guesses = []
        for scene in map_data.SCENES:
            scene_id = scene[0]
            dataset = self.dataset(scene_id)
            if not dataset.points:
                continue
            candidates = dataset.near(world_x, world_y, self.SEARCH_RADIUS)
            nearest = candidates[0][0] if candidates else None
            nearby = sum(1 for distance, _ in candidates
                         if distance <= self.NEARBY_RADIUS)

            bounds = self._range(scene_id)
            in_range = (bounds is not None
                        and bounds[0] <= world_x <= bounds[1]
                        and bounds[2] <= world_y <= bounds[3])

            if nearest is None and not in_range:
                continue
            distance_score = (1.0 / (1.0 + nearest / self.DISTANCE_DECAY)
                              if nearest is not None else 0.0)
            score = distance_score + (self.RANGE_BONUS if in_range else 0.0)
            guesses.append(SceneGuess(
                scene_id, score, nearby, nearest, in_range))

        # 分数相同时优先点位多的场景：点更密说明覆盖更完整。
        guesses.sort(key=lambda item: (-item.score, -item.nearby, item.scene_id))
        return guesses[:top]

    def reload(self):
        """清掉缓存，下次判定时重新读数据（下载完数据后调用）。"""
        self._datasets.clear()
        self._ranges.clear()


# ---------------------------------------------------------------- 定位状态


class LocationFix:
    """一次成功的定位结果。"""

    __slots__ = ("world_x", "world_y", "scene_id", "text", "score", "timestamp")

    def __init__(self, world_x, world_y, scene_id, text="", score=0.0, timestamp=None):
        self.world_x = world_x
        self.world_y = world_y
        self.scene_id = scene_id
        self.text = text
        self.score = score
        self.timestamp = timestamp if timestamp is not None else time.time()

    @property
    def world(self):
        return self.world_x, self.world_y

    def age(self):
        return time.time() - self.timestamp

    def __repr__(self):
        return (f"LocationFix({self.world_x:.0f},{self.world_y:.0f} "
                f"scene={self.scene_id})")


class Locator:
    """把「截图 → OCR → 过滤 → 场景判定」串成一个可复用的定位器。

    两类异常值会被丢掉，否则界面上的标记会抖：

    * **单帧跳变**：一帧内坐标跳了几十米，基本是 OCR 认错了数字；
    * **连续失败**：读不到坐标时不要保留旧值假装还在定位，要让界面显示
      「未定位」—— 否则玩家换了场景，标记会画在完全错误的位置。
    """

    # 单帧内允许的最大位移（米）。跑得再快也不至于一帧几十米。
    MAX_JUMP = 200.0
    # 连续多少次失败就丢弃上一次定位。
    MAX_MISSES = 3

    def __init__(self, config_folder=None, scene_id=None):
        self.config_folder = config_folder
        self.scene_detector = SceneDetector(config_folder)
        self.fix = None
        self._misses = 0
        self._lock = threading.Lock()
        self._locked_scene = scene_id
        self.last_error = ""
        # 最近一次 update 用的布局。绘制层直接取它，保证「读数」和「画点」
        # 用的是同一套小地图几何 —— 两边各算一次是这类坐标 bug 的经典来源。
        self.layout = None
        # 小地图标定结果：(w, h, (cx, cy, r))。只在分辨率变化时重测。
        self._calibration = None

    # ------------------------------------------------------------ 标定

    @property
    def calibration(self):
        """当前的小地图几何 ``(cx, cy, r)``；没标定过返回 ``None``。"""
        return self._calibration[2] if self._calibration else None

    def layout_for(self, frame):
        """给这一帧配一个 :class:`ScreenLayout`，必要时重做小地图标定。

        标定按帧尺寸缓存：玩家拖窗口、切全屏都会改变尺寸，这时要重量一次。
        同一尺寸下不重复检测 —— 圆检测约 8ms，每帧都跑会白白吃掉处理预算。
        """
        if frame is None:
            return None
        height, width = frame.shape[:2]
        cached = self._calibration
        if cached is not None and cached[0] == width and cached[1] == height:
            return ScreenLayout(width, height, circle=cached[2])

        circle = detect_minimap_circle(frame)
        if circle is None:
            # 检测失败（HUD 被隐藏、开着大地图等）不要缓存失败结果，
            # 否则玩家关掉大地图后仍然一直用兜底比例。同时清掉旧的：
            # 旧尺寸的标定用在新的画面上只会更偏。
            self._calibration = None
            logger.debug(f"小地图标定失败，{width}x{height} 先用比例兜底")
            return ScreenLayout(width, height)
        self._calibration = (width, height, circle)
        logger.info(
            f"小地图已标定 {width}x{height}: 圆心 ({circle[0]:.0f}, "
            f"{circle[1]:.0f})，半径 {circle[2]:.0f}")
        return ScreenLayout(width, height, circle=circle)

    @property
    def locked_scene(self):
        return self._locked_scene

    def lock_scene(self, scene_id):
        """手动锁定场景。传 ``None`` 恢复自动判定。"""
        with self._lock:
            self._locked_scene = scene_id
            if self.fix is not None and scene_id is not None:
                self.fix.scene_id = scene_id

    def reset(self):
        with self._lock:
            self.fix = None
            self._misses = 0

    def update(self, frame, ocr=None, layout=None):
        """处理一帧。返回本次的 :class:`LocationFix`，失败返回 ``None``。"""
        # 先标定：坐标读数区和绘制都要用到同一套 layout，这里算一次，
        # 后面 read_world_coordinate 直接复用，避免重复检测。
        resolved = layout
        try:
            if resolved is None:
                resolved = self.layout_for(frame)
        except Exception as error:
            # 标定炸了不能拖垮定位：退回比例兜底，功能仍然可用。
            logger.debug(f"小地图标定异常，退回兜底比例：{error}")
            resolved = layout_for_frame(frame) if frame is not None else None
        self.layout = resolved
        try:
            reading = read_world_coordinate(frame, layout=resolved, ocr=ocr)
        except Exception as error:
            self.last_error = f"{error}"
            logger.debug(f"读取世界坐标失败：{error}")
            reading = None

        with self._lock:
            if reading is None:
                self._misses += 1
                if self._misses >= self.MAX_MISSES:
                    self.fix = None
                return None

            world_x, world_y, text, score = reading
            previous = self.fix
            if (previous is not None
                    and map_data.world_distance(
                        previous.world_x, previous.world_y, world_x, world_y)
                    > self.MAX_JUMP):
                # 跳变视为本帧无效，但仍算一次失败，避免卡在错值上。
                self._misses += 1
                if self._misses >= self.MAX_MISSES:
                    self.fix = None
                return None

            self._misses = 0
            scene_id = self._resolve_scene(world_x, world_y, previous)
            self.fix = LocationFix(world_x, world_y, scene_id, text, score)
            self.last_error = ""
            return self.fix

    def _resolve_scene(self, world_x, world_y, previous):
        if self._locked_scene is not None:
            return self._locked_scene
        if previous is not None:
            # 已经定位到时优先保持场景不变：换场景意味着加载，代价高，
            # 而相邻两帧几乎不可能真的跨场景。
            guesses = self.scene_detector.guess(world_x, world_y)
            if guesses and guesses[0].scene_id == previous.scene_id:
                return previous.scene_id
        guesses = self.scene_detector.guess(world_x, world_y)
        if guesses:
            return guesses[0].scene_id
        return previous.scene_id if previous is not None else 1

    def scene_candidates(self, world_x=None, world_y=None):
        if world_x is None or world_y is None:
            if self.fix is None:
                return []
            world_x, world_y = self.fix.world
        return self.scene_detector.guess(world_x, world_y)
