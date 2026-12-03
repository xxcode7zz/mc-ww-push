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
缩放。这套基准是实测出来的，直接沿用比我们自己猜位置更可靠：

    小地图       (30,23) - (184,177)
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

from ok import Logger

from . import map_data

logger = Logger.get_logger(__name__)

# 界面元素的基准分辨率。IMao 的硬编码坐标全部基于它，运行期等比缩放。
BASELINE_WIDTH = 1600.0
BASELINE_HEIGHT = 900.0

# 小地图区域（基准分辨率下的左上/右下角）
MINIMAP_RECT = (30.0, 23.0, 184.0, 177.0)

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
    """把基准分辨率下的界面区域换算到当前窗口的实际像素。"""

    __slots__ = ("width", "height", "minimap", "coordinate", "minimap_scale")

    def __init__(self, width, height):
        self.width = float(width)
        self.height = float(height)
        horizontal = self.width / BASELINE_WIDTH
        vertical = self.height / BASELINE_HEIGHT
        self.minimap = _scaled_rect(MINIMAP_RECT, horizontal, vertical)
        self.coordinate = _scaled_rect(COORDINATE_RECT, horizontal, vertical)
        # 小地图上「1 图像像素」对应多少屏幕像素。窗口比基准宽时更接近 1。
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


def layout_for_frame(frame):
    height, width = frame.shape[:2]
    return ScreenLayout(width, height)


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
        try:
            reading = read_world_coordinate(frame, layout=layout, ocr=ocr)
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
