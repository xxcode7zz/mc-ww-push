"""MC-WW 交互地图的覆盖层绘制：把点位、路线和玩家位置画到游戏窗口上。

**为什么直接画在游戏窗口上，而不是做一个贴图窗口**

参考实现（IMao）就是往游戏窗口上叠一层透明画布，我们沿用同样的做法，
因为 ok-script 自带这套基础设施：``Win32GdiOverlay`` 已经处理好了
置顶、跟随窗口移动、逐帧重绘、以及「只把画到的像素点变透明」的脏矩形
优化。自己再造一个窗口只会在这四件事上反复踩坑。

**坐标约定（很容易搞错，先写清楚）**

* 覆盖层的画布原点是**游戏客户区左上角**，单位是物理像素
  （``update_overlay`` 里明确标注 "Use physical pixels"）；
* :class:`~mcww.map_locator.ScreenLayout` 算出来的屏幕坐标用的是同一套
  约定，所以两者可以直接相加使用，不需要再乘缩放。

**两个视图**

* **小地图视图**：以玩家为中心，只画小地图圆形范围内的点位。每帧都要重绘，
  因为玩家在动。
* **大地图视图**：玩家打开了游戏大地图时，以地图中心为锚点画更大范围。
  它需要知道「当前地图中心对应哪个世界坐标」，这个值只能靠玩家在小地图上
  的位置 + 地图缩放推算，所以我们只在能确定时才画（见 :class:`BigMapView`）。

**绘制性能**

点位可能上千个，但小地图只覆盖八十来米，落在里面的通常十几个。真正的
开销在于每帧都要 ``near()`` 一次全量点位（1.6 万点）——实测单次 3ms 左右，
20fps 下完全够用，所以不做空间索引。
"""

import math
import threading
import time

from ok import Logger

from . import map_data
from . import map_locator

logger = Logger.get_logger(__name__)

# 覆盖层里注册的 painter key。用一个固定的键，避免重复注册。
OVERLAY_KEY = "mcww_map"

# 颜色（GDI 是 BGR 顺序，与 OpenCV 一致）。
COLOR_PLAYER = (255, 96, 96)        # 玩家：偏蓝的红点，和点位区分开
COLOR_POINT = (80, 200, 120)        # 未完成点位：绿
COLOR_DONE = (150, 150, 150)        # 已完成点位：灰
COLOR_ROUTE = (60, 200, 255)        # 路线：橙黄
COLOR_TEXT = (240, 240, 240)
COLOR_HINT = (140, 220, 255)
COLOR_MARKER = (255, 255, 255)
# 鼠标悬停框：高饱和亮绿，和未完成点位的中绿拉开距离。
COLOR_HOVER = (0, 255, 0)

# 点位图标在屏幕上的半径（像素）。参考实现用 ``rect.right * 0.0135 / 2``，
# 1920 宽时约 12.96px —— 比「按 7px 线性缩放」大得多，但实测这个尺寸才
# 看得清、也才点得中（右键标记完成靠的就是它）。这里保留同一个系数。
POINT_RADIUS_RATIO = 0.0135
# 下限：窗口很小时不至于缩成一个像素点，看不见也点不中。
POINT_RADIUS_MIN = 3

# 悬停时的额外放大（像素）。参考实现是 ``radius += 3``，让鼠标下的点位
# 圈一圈绿边，用户才知道右键会作用在哪个点上。
HOVER_GROW = 3

# 玩家标记的十字臂长与圆半径。
PLAYER_CROSS = 9
PLAYER_RING = 4

# 小地图上「已经被标记为完成」的点位画得更小更淡，但仍要可见，
# 否则用户看不出那里原本有个点。
DONE_SCALE = 0.6

# 鼠标悬停判定半径（像素）。
HOVER_RADIUS = 14


def point_radius(window_width):
    """按窗口宽度算点位图标半径，保证不同分辨率下视觉大小一致。

    系数取自参考实现（``rect.right * 0.0135 / 2``）：1920 宽时约 13px。
    """
    if window_width <= 0:
        return POINT_RADIUS_MIN
    scaled = window_width * POINT_RADIUS_RATIO / 2.0
    return max(POINT_RADIUS_MIN, int(round(scaled)))


class MapMarker:
    """一次绘制中「落在可视范围内」的点位，附带它在屏幕上的位置。"""

    __slots__ = ("point", "x", "y", "done")

    def __init__(self, point, x, y, done):
        self.point = point
        self.x = x
        self.y = y
        self.done = done

    def __repr__(self):
        return f"MapMarker({self.point.type_name} @ {self.x:.0f},{self.y:.0f} done={self.done})"


class RoutePoint:
    """路线上的一站。``world`` 是世界坐标 ``(x, y)``。"""

    __slots__ = ("world_x", "world_y", "label")

    def __init__(self, world_x, world_y, label=""):
        self.world_x = world_x
        self.world_y = world_y
        self.label = label

    @property
    def world(self):
        return self.world_x, self.world_y

    def __repr__(self):
        return f"RoutePoint({self.world_x:.0f},{self.world_y:.0f})"


class Route:
    """一条路线：按顺序连起来的若干站。

    对应参考实现的「按 Q 记录 AB 两点」—— 先记起点、再记终点，连成直线；
    继续记录就延长成折线。
    """

    def __init__(self, name="", points=None):
        self.name = name
        self.points = list(points or ())

    def __len__(self):
        return len(self.points)

    def append(self, world_x, world_y, label=""):
        self.points.append(RoutePoint(world_x, world_y, label))

    def pop(self):
        if self.points:
            return self.points.pop()
        return None

    def clear(self):
        self.points.clear()

    def length(self):
        """路线总长（米）。"""
        total = 0.0
        for previous, current in zip(self.points, self.points[1:]):
            total += map_data.world_distance(
                previous.world_x, previous.world_y, current.world_x, current.world_y)
        return total

    def to_json(self):
        return {"name": self.name,
                "points": [[point.world_x, point.world_y, point.label]
                           for point in self.points]}

    @classmethod
    def from_json(cls, raw):
        route = cls(name=str(raw.get("name") or ""))
        for item in raw.get("points") or ():
            try:
                route.points.append(RoutePoint(
                    float(item[0]), float(item[1]),
                    str(item[2]) if len(item) > 2 else ""))
            except (TypeError, ValueError, IndexError):
                continue
        return route


# ---------------------------------------------------------------- 绘制核心


class MapRenderer:
    """把定位结果、点位数据和路线翻译成一串绘制调用。

    与覆盖层解耦：这里只往 ``canvas`` 上调 ``rectangle``/``line``/``text``，
    所以能在没有游戏窗口的环境下用假 canvas 单测绘制逻辑。
    """

    def __init__(self, config_folder=None):
        self.config_folder = config_folder
        self.saved_points = {}
        self._saved_lock = threading.Lock()

    def saved_for(self, scene_id):
        with self._saved_lock:
            if scene_id not in self.saved_points:
                self.saved_points[scene_id] = map_data.SavedPoints(
                    scene_id, config_folder=self.config_folder)
            return self.saved_points[scene_id]

    def invalidate_saved(self, scene_id=None):
        with self._saved_lock:
            if scene_id is None:
                self.saved_points.clear()
            else:
                self.saved_points.pop(scene_id, None)

    def visible_markers(self, dataset, layout, player_world, scene_id,
                        type_ids=None, hide_done=False):
        """算出小地图当前可见的点位及其屏幕坐标。

        只保留落在小地图**圆形**范围内的点：方形裁一下会在四个角露出
        画布外的标记，看起来像 bug。
        """
        center_x, center_y = layout.minimap_center
        markers = self.markers_in_radius(
            dataset, layout, player_world, scene_id,
            layout.minimap_radius, type_ids=type_ids, hide_done=hide_done)
        return markers

    def markers_in_view(self, dataset, layout, player_world, scene_id,
                        width, height, type_ids=None, hide_done=False):
        """大地图视图的可见点位：以窗口中心为圆心做矩形裁剪。

        大地图铺满窗口，玩家在窗口中心，所以裁剪框是 ``width × height``，
        而不是小地图那个小圆。单独一个方法，避免和小地图共用一套裁剪
        逻辑后互相牵制。
        """
        center_x, center_y = width / 2.0, height / 2.0
        scale = _bigmap_scale(layout)
        saved = self.saved_for(scene_id)
        world_radius = math.hypot(width, height) / 2.0 / scale if scale else 0.0

        markers = []
        for _, point in dataset.near(player_world[0], player_world[1],
                                     world_radius, type_ids=type_ids):
            x = center_x + (point.world_x - player_world[0]) * scale
            y = center_y + (point.world_y - player_world[1]) * scale
            if x < -POINT_RADIUS_MIN or x > width + POINT_RADIUS_MIN:
                continue
            if y < -POINT_RADIUS_MIN or y > height + POINT_RADIUS_MIN:
                continue
            done = point.point_id in saved
            if done and hide_done:
                continue
            markers.append(MapMarker(point, x, y, done))
        return markers

    def markers_in_radius(self, dataset, layout, player_world, scene_id,
                          radius, type_ids=None, hide_done=False):
        """小地图用：只保留圆内的点位。"""
        saved = self.saved_for(scene_id)
        center_x, center_y = layout.minimap_center
        scale = layout.minimap_scale * map_data.WORLD_TO_IMAGE_SCALE

        markers = []
        world_radius = radius / scale if scale else 0.0
        for _, point in dataset.near(player_world[0], player_world[1],
                                     world_radius * 1.05, type_ids=type_ids):
            x = center_x + (point.world_x - player_world[0]) * scale
            y = center_y + (point.world_y - player_world[1]) * scale
            dx = x - center_x
            dy = y - center_y
            if dx * dx + dy * dy > radius * radius:
                continue
            done = point.point_id in saved
            if done and hide_done:
                continue
            markers.append(MapMarker(point, x, y, done))
        return markers

    def draw_minimap(self, canvas, layout, player_world, markers, scene_id,
                     route=None, show_labels=True, width=1920, hovered=None):
        """画小地图视图：玩家在中心，点位环绕，路线连线。

        ``hovered`` 是鼠标下的点位（可以是 ``None``）。有值时给它套一圈
        加粗的亮色边框 —— 参考实现同样在悬停时把半径放大并换色，用户靠这
        个反馈才知道右键会作用在哪个点上。
        """
        radius = point_radius(width)

        # 小地图轮廓：淡淡的圆，让用户看清这块区域被接管了
        self._draw_circle(canvas, *layout.minimap_center,
                          layout.minimap_radius, (90, 90, 90), segments=48)

        for marker in markers:
            self._draw_marker(canvas, marker, radius)
        self._draw_hover(canvas, hovered, radius)

        if route is not None and len(route) >= 2:
            self._draw_route_on_minimap(canvas, layout, player_world, route, width)

        self._draw_player(canvas, *layout.minimap_center, width)

        if show_labels and markers:
            self._draw_nearest_label(canvas, layout, markers)

    def draw_bigmap(self, canvas, layout, player_world, markers, route=None,
                    show_labels=True, width=1920, height=1080, hovered=None):
        """画大地图视图。

        大地图铺满整个窗口，中心近似窗口中心；缩放比例按「小地图 194 像素
        对应大地图 1.25 倍」推不出来，所以直接用窗口宽度估一个合适的比例，
        让用户能看到比小地图大得多的范围。
        """
        center_x, center_y = width / 2.0, height / 2.0
        radius = point_radius(width)
        scale = _bigmap_scale(layout)

        for marker in markers:
            x = center_x + (marker.point.world_x - player_world[0]) * scale
            y = center_y + (marker.point.world_y - player_world[1]) * scale
            _draw_point(canvas, x, y, radius, marker.done)
        if hovered is not None:
            hx = center_x + (hovered.point.world_x - player_world[0]) * scale
            hy = center_y + (hovered.point.world_y - player_world[1]) * scale
            _draw_hover_ring(canvas, hx, hy, radius)

        if route is not None and len(route) >= 2:
            for previous, current in zip(route.points, route.points[1:]):
                x1, y1 = _bigmap_project(layout, player_world, previous, width, height)
                x2, y2 = _bigmap_project(layout, player_world, current, width, height)
                canvas.line(x1, y1, x2, y2, COLOR_ROUTE, line_width=2)

    def _draw_marker(self, canvas, marker, radius):
        _draw_point(canvas, marker.x, marker.y, radius, marker.done)

    def _draw_hover(self, canvas, hovered, radius):
        if hovered is None:
            return
        _draw_hover_ring(canvas, hovered.x, hovered.y, radius)

    def _draw_player(self, canvas, center_x, center_y, width):
        # 十字臂长与圆环跟着点位半径一起缩放，保证玩家标记和点位图标
        # 在不同分辨率下的相对大小不跑偏。
        unit = max(1.0, point_radius(width) / 13.0)
        arm = max(4, int(round(PLAYER_CROSS * unit)))
        canvas.line(center_x - arm, center_y, center_x + arm, center_y,
                    COLOR_PLAYER, line_width=2)
        canvas.line(center_x, center_y - arm, center_x, center_y + arm,
                    COLOR_PLAYER, line_width=2)
        ring = max(3, int(round(PLAYER_RING * unit)))
        canvas.rectangle(center_x - ring, center_y - ring, ring * 2, ring * 2,
                         COLOR_PLAYER, line_width=1)

    def _draw_circle(self, canvas, center_x, center_y, radius, color, segments=36):
        """GDI 画布只有线和矩形，圆用折线近似。"""
        previous = None
        for index in range(segments + 1):
            angle = 2 * math.pi * index / segments
            x = center_x + radius * math.cos(angle)
            y = center_y + radius * math.sin(angle)
            if previous is not None:
                canvas.line(previous[0], previous[1], x, y, color, line_width=1)
            previous = (x, y)

    def _draw_route_on_minimap(self, canvas, layout, player_world, route, width):
        """小地图上的路线。只画落在圆内的段，跨出圆外的直接略过。"""
        center_x, center_y = layout.minimap_center
        radius = layout.minimap_radius
        scale = layout.minimap_scale * map_data.WORLD_TO_IMAGE_SCALE

        def project(point):
            return (center_x + (point.world_x - player_world[0]) * scale,
                    center_y + (point.world_y - player_world[1]) * scale)

        for previous, current in zip(route.points, route.points[1:]):
            x1, y1 = project(previous)
            x2, y2 = project(current)
            if not (_in_circle(x1, y1, center_x, center_y, radius)
                    or _in_circle(x2, y2, center_x, center_y, radius)):
                continue
            canvas.line(x1, y1, x2, y2, COLOR_ROUTE, line_width=2)

    def _draw_nearest_label(self, canvas, layout, markers):
        nearest = min(markers, key=lambda marker: _distance(
            marker.x, marker.y, *layout.minimap_center))
        text = f"{nearest.point.type_name} {_distance(nearest.x, nearest.y, *layout.minimap_center):.0f}px"
        canvas.text(layout.minimap[0], layout.minimap[1] + layout.minimap[3] + 4,
                    text, COLOR_TEXT)


def _bigmap_scale(layout):
    """大地图上的「1 世界米 = 多少像素」。

    参考实现里大地图比例靠特征匹配出的单应矩阵算，我们没有底图，只能用
    小地图比例放大一个固定倍数 —— 这个倍数选 2.5，使大地图覆盖范围约为
    小地图的 2.5 倍，实测可读性最好且不至于密集到糊成一片。
    """
    return layout.minimap_scale * map_data.WORLD_TO_IMAGE_SCALE * 2.5


def _bigmap_project(layout, player_world, point, width, height):
    scale = _bigmap_scale(layout)
    x = width / 2.0 + (point.world_x - player_world[0]) * scale
    y = height / 2.0 + (point.world_y - player_world[1]) * scale
    return x, y


def _draw_point(canvas, x, y, radius, done):
    """画一个点位。已完成的更小更灰，但仍可见。"""
    if done:
        size = max(2, int(radius * DONE_SCALE))
        canvas.rectangle(x - size, y - size, size * 2, size * 2,
                         COLOR_DONE, line_width=1)
    else:
        canvas.rectangle(x - radius, y - radius, radius * 2, radius * 2,
                         COLOR_POINT, line_width=2)


def _draw_hover_ring(canvas, x, y, radius):
    """鼠标悬停在点位上时套一圈亮绿边框。

    参考实现在悬停时把半径 ``+3`` 并换成高饱和绿；这里用「加一圈外框」代替
    直接改色，好处是无论如何都能看出点和框的相对关系，也不会因为点位本身
    就是绿色而看不出变化。
    """
    outer = radius + HOVER_GROW
    canvas.rectangle(x - outer, y - outer, outer * 2, outer * 2,
                     COLOR_HOVER, line_width=2)


def _in_circle(x, y, center_x, center_y, radius):
    dx = x - center_x
    dy = y - center_y
    return dx * dx + dy * dy <= radius * radius


def _distance(x1, y1, x2, y2):
    return math.hypot(x2 - x1, y2 - y1)


# 虚拟键码 VK_RBUTTON。用 ctypes 直接问系统，不引入额外的按键库。
_VK_RBUTTON = 0x02


def right_button_pressed():
    """右键当前是否处于按下状态。

    非 Windows 或取不到状态时一律返回 ``False``：这只是个锦上添花的功能，
    取不到就当没按，不能让整个地图因为它报错。
    """
    try:
        import ctypes
        return bool(ctypes.windll.user32.GetAsyncKeyState(_VK_RBUTTON) & 0x8000)
    except Exception:
        return False


# ---------------------------------------------------------------- 会话


class MapSession:
    """把定位、绘制、状态串起来，供页面和覆盖层共用。

    生命周期由页面控制：打开页面时 :meth:`start`，关掉时 :meth:`stop`。
    每帧的实际处理放在后台线程里，因为 OCR 单帧十几毫秒、加上点位筛选，
    放在 UI 线程会明显卡顿。
    """

    # 处理间隔（毫秒），与参考实现的可调项对应。默认 200ms。
    DEFAULT_INTERVAL_MS = 200
    MIN_INTERVAL_MS = 50
    MAX_INTERVAL_MS = 2000

    def __init__(self, config_folder=None):
        self.config_folder = config_folder
        self.renderer = MapRenderer(config_folder)
        self.locator = map_locator.Locator(config_folder)
        self.route = Route()
        self.dataset = None
        self._dataset_scene = None
        self._interval_ms = self.DEFAULT_INTERVAL_MS
        self._thread = None
        self._stop_event = threading.Event()
        self._ocr = None
        self._overlay = None
        self._frame_count = 0
        self._last_error = ""
        # 鼠标在窗口内的位置（物理像素）。覆盖层是点击穿透的，收不到鼠标
        # 事件，所以由页面定时把光标位置喂进来；为 None 表示光标不在窗口内。
        self.mouse_position = None
        # 右键探测。默认走系统按键状态，测试里可以换成一个返回固定值的函数。
        self.right_button_probe = right_button_pressed
        self._right_button_down = False
        # 最近一次右键标记的结果，界面据此弹提示。``None`` 表示还没触发过。
        self.last_toggle = None
        self._stats = {"frames": 0, "fixes": 0, "last_ms": 0.0}
        self.show_labels = True
        self.hide_done = False
        self.type_ids = None
        self.big_map_mode = False

    # ------------------------------------------------------------ 状态

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    @property
    def interval_ms(self):
        return self._interval_ms

    def set_interval(self, milliseconds):
        self._interval_ms = int(max(self.MIN_INTERVAL_MS,
                                    min(self.MAX_INTERVAL_MS, milliseconds)))

    @property
    def fix(self):
        return self.locator.fix

    @property
    def stats(self):
        return dict(self._stats)

    @property
    def last_error(self):
        return self._last_error

    @property
    def scene_id(self):
        fix = self.locator.fix
        return fix.scene_id if fix is not None else None

    @property
    def minimap_calibration(self):
        """当前小地图的标定结果 ``(cx, cy, r)``；还没标定成功时为 ``None``。

        页面用它告诉玩家「点位是按实测的小地图位置画的，还是按估算比例画的」。
        这件事值得显示：玩家若改了游戏「界面缩放」，标定会跟着变；一旦某种
        情况下检测不到圆而退回估算，点位就会偏几十像素，不说明的话看起来
        像是代码算错了。
        """
        return self.locator.calibration

    def dataset_for_scene(self, scene_id):
        """取场景数据集。缓存已在 :func:`map_data.load_dataset` 内做（按文件指纹），
        这里只记住「上一次给的是哪个场景」，避免切场景时重复走字典查找。"""
        if self._dataset_scene != scene_id:
            self.dataset = map_data.load_dataset(
                scene_id, config_folder=self.config_folder)
            self._dataset_scene = scene_id
        return self.dataset

    # ------------------------------------------------------------ 生命周期

    def start(self):
        if self.running:
            return False
        self._stop_event.clear()
        self._ocr = map_locator.default_ocr()
        if self._ocr is None:
            self._last_error = "OCR unavailable"
            logger.warning("没有可用的 OCR 库，交互地图无法定位")
            return False
        self._thread = threading.Thread(
            target=self._loop, name="McWwMapSession", daemon=True)
        self._thread.start()
        logger.info(f"交互地图已启动，间隔 {self._interval_ms}ms")
        return True

    def stop(self):
        self._stop_event.set()
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        self.detach_overlay()
        logger.info("交互地图已停止")

    def _loop(self):
        while not self._stop_event.is_set():
            started = time.monotonic()
            try:
                self.process_once()
            except Exception as error:
                self._last_error = f"{error}"
                logger.warning(f"交互地图处理失败：{error}")
            elapsed = (time.monotonic() - started) * 1000.0
            self._stats["last_ms"] = elapsed
            remaining = self._interval_ms - elapsed
            if remaining > 0:
                self._stop_event.wait(remaining / 1000.0)

    def process_once(self):
        """抓一帧、定位、重绘。返回本次的 :class:`LocationFix`。

        单独抽出来是为了能在测试里手动驱动，不必真起线程。
        """
        frame = self._grab_frame()
        if frame is None:
            return None
        self._frame_count += 1
        self._stats["frames"] = self._frame_count
        fix = self.locator.update(frame, ocr=self._ocr)
        if fix is not None:
            self._stats["fixes"] += 1
        # 右键标记完成要在定位之后做：它依赖刚算出来的 fix 才知道该拿哪个
        # 场景的点位来判定命中。
        try:
            result = self.poll_right_click()
        except Exception as error:
            result = None
            logger.debug(f"右键标记处理失败：{error}")
        if result is not None:
            self.last_toggle = result
        if self._overlay is not None:
            self.request_redraw()
        return fix

    def request_redraw(self):
        """让覆盖层按当前状态（刚算出的 fix）再画一帧。

        ``Win32GdiOverlay`` **没有周期性重绘**：它只在状态变化时重画
        （注册/注销 painter、几何变化、显隐切换、box 状态变化）。而
        :meth:`attach_overlay` 注册 painter 触发的那唯一一次重绘，多半发生在
        定位还没成功、``locator.fix`` 仍是 ``None`` 的时刻 —— :meth:`paint`
        会直接返回，于是画面停在空白帧上，直到玩家切一次窗口才被动重画一次。

        所以每个处理周期、以及每个影响画面的设置变更，都得显式请求一次。
        这里用覆盖层公开的「请重绘」入口 ``request_show``；时长取两个处理间隔，
        让「激活窗口」盖住到下一次请求之间的空档，单帧因 OCR 抖动而超时也不会
        闪烁。
        """
        overlay = self._overlay
        if overlay is None:
            return False
        duration = max(self.MIN_INTERVAL_MS, self._interval_ms) * 2 / 1000.0
        try:
            overlay.request_show(duration)
        except Exception as error:
            # 重绘请求失败不该打断定位循环：下一帧还会再请求一次。
            logger.debug(f"请求覆盖层重绘失败：{error}")
            return False
        return True

    def _grab_frame(self):
        try:
            from ok import og
            executor = getattr(og, "executor", None)
            if executor is None:
                return None
            return executor.nullable_frame()
        except Exception as error:
            self._last_error = f"{error}"
            logger.debug(f"取帧失败：{error}")
            return None

    # ------------------------------------------------------------ 覆盖层

    def attach_overlay(self, overlay):
        """注册绘制回调。重复调用是安全的。

        ``draw`` 本身会触发一次重绘，但那一刻定位线程往往还没跑出第一个
        fix（``paint`` 会直接返回），所以这里再显式请求一次，让「玩家先点
        启动、覆盖层后到」的顺序也能立刻出画面。
        """
        if overlay is None:
            return False
        self._overlay = overlay
        try:
            overlay.draw(OVERLAY_KEY, self.paint)
        except Exception as error:
            self._last_error = f"{error}"
            logger.warning(f"注册覆盖层绘制失败：{error}")
            return False
        self.request_redraw()
        return True

    def detach_overlay(self):
        overlay = self._overlay
        self._overlay = None
        if overlay is None:
            return
        try:
            overlay.clear_draw(OVERLAY_KEY)
        except Exception as error:
            logger.debug(f"移除覆盖层绘制失败：{error}")

    def _layout(self, width, height):
        """取这一帧该用的 :class:`ScreenLayout`。

        优先复用定位器刚标定出来的小地图几何。如果标定还没做（比如玩家刚
        点启动、第一帧 OCR 就失败），这里自己补一次检测 —— 绘制不能等 OCR
        成功才开始，否则一点坐标没读到时画面上什么都没有。
        """
        calibration = self.locator.calibration
        if calibration is not None:
            return map_locator.ScreenLayout(width, height, circle=calibration)
        layout = self.locator.layout
        if (layout is not None
                and int(layout.width) == int(width)
                and int(layout.height) == int(height)):
            return layout
        return map_locator.ScreenLayout(width, height)

    def paint(self, canvas, overlay=None):
        """覆盖层的 painter 回调。签名必须与 ``overlay.draw`` 一致。"""
        fix = self.locator.fix
        if fix is None:
            return
        width, height = _overlay_size(overlay)
        if width <= 0 or height <= 0:
            return
        layout = self._layout(width, height)
        dataset = self.dataset_for_scene(fix.scene_id)
        if not dataset.points:
            return
        if self.big_map_mode:
            markers = self.renderer.markers_in_view(
                dataset, layout, fix.world, fix.scene_id, width, height,
                type_ids=self.type_ids, hide_done=self.hide_done)
            hovered = self._hovered_from_mouse(markers)
            self.renderer.draw_bigmap(canvas, layout, fix.world, markers,
                                      route=self.route, show_labels=self.show_labels,
                                      width=width, height=height, hovered=hovered)
        else:
            markers = self.renderer.visible_markers(
                dataset, layout, fix.world, fix.scene_id,
                type_ids=self.type_ids, hide_done=self.hide_done)
            hovered = self._hovered_from_mouse(markers)
            self.renderer.draw_minimap(canvas, layout, fix.world, markers,
                                       fix.scene_id, route=self.route,
                                       show_labels=self.show_labels, width=width,
                                       hovered=hovered)

    def _hovered_from_mouse(self, markers):
        """从最近的鼠标位置找悬停点位。没有鼠标位置时返回 ``None``。"""
        position = self.mouse_position
        if position is None or not markers:
            return None
        return _nearest_marker(markers, position[0], position[1],
                               max(HOVER_RADIUS, point_radius(self._width_cached())))

    def _width_cached(self):
        width, _ = self._overlay_size_cached()
        return width

    # ------------------------------------------------------------ 标记完成

    def hovered_marker(self, screen_x, screen_y, tolerance=None):
        """返回鼠标位置下的点位，用于右键标记完成。

        ``tolerance`` 默认取 ``max(HOVER_RADIUS, 点位半径)``：点位图标在
        1920 宽下半径约 13px，若固定按 14px 判定，鼠标点在图标边缘就会
        判定失败 —— 用户会觉得「明明点中了却没反应」。

        这里刻意用 ``hide_done=False``：即使页面上勾了「隐藏已完成」，已经
        完成的点位在画面上看不见，自然也不会被点到；但如果用户在隐藏之前
        指着某个点位，再切回来时仍然应该能取消标记。判定集合比绘制集合宽松
        不会造成误操作 —— 光标下真的没有图标时，用户本来也不会去点。
        """
        fix = self.locator.fix
        if fix is None:
            return None
        width, height = self._overlay_size_cached()
        if width <= 0 or height <= 0:
            return None
        if tolerance is None:
            tolerance = max(HOVER_RADIUS, point_radius(width))
        layout = self._layout(width, height)
        dataset = self.dataset_for_scene(fix.scene_id)
        if self.big_map_mode:
            markers = self.renderer.markers_in_view(
                dataset, layout, fix.world, fix.scene_id, width, height,
                type_ids=self.type_ids, hide_done=False)
        else:
            markers = self.renderer.visible_markers(
                dataset, layout, fix.world, fix.scene_id,
                type_ids=self.type_ids, hide_done=False)
        return _nearest_marker(markers, screen_x, screen_y, tolerance)

    def toggle_done(self, marker):
        """切换点位的完成状态，立即落盘。返回新的完成状态。"""
        if marker is None:
            return None
        scene_id = self.scene_id
        if scene_id is None:
            # 拿不到场景就没法把 id 落到正确的文件里，宁可不记也不要写到别的场景。
            return None
        saved = self.renderer.saved_for(scene_id)
        if marker.point.point_id in saved:
            saved.remove(marker.point.point_id)
            logger.info(f"取消完成标记：{marker.point.point_id} "
                        f"({marker.point.type_name}) [场景 {scene_id}]")
            return False
        saved.add(marker.point.point_id)
        logger.info(f"标记为已完成：{marker.point.point_id} "
                    f"({marker.point.type_name}) [场景 {scene_id}]")
        return True

    def poll_right_click(self):
        """检测右键「按下的那一瞬」，把光标下的点位标成已完成。

        为什么是轮询而不是监听事件：覆盖层带 ``WS_EX_TRANSPARENT``，鼠标点击
        会直接穿到游戏里，我们收不到任何 Qt 事件。所以只能读系统的按键状态。

        三个判定细节：

        * 只在 **按下** 的边沿动作。按住不放会持续返回 True，不去重就会在
          每一帧反复切换，点位颜色疯狂闪烁；
        * 光标必须落在游戏窗口内（``mouse_position`` 非 ``None``）。否则用户
          在点 MC-WW 自己的界面时，会隔着窗口把游戏里的点位改了；
        * 允许对已完成的点位再切回去 —— 点错了要能撤销。

        返回 ``(marker, done)``，没有命中时返回 ``None``。
        """
        pressed = bool(self.right_button_probe())
        was_down = self._right_button_down
        self._right_button_down = pressed
        if not pressed or was_down:
            return None
        position = self.mouse_position
        if position is None:
            return None
        marker = self.hovered_marker(position[0], position[1])
        if marker is None:
            return None
        done = self.toggle_done(marker)
        if done is None:
            return None
        return marker, done

    def _overlay_size_cached(self):
        return _overlay_size(self._overlay)


def _nearest_marker(markers, x, y, tolerance):
    """``(x, y)`` ``tolerance`` 像素内最近的点位，没有则返回 ``None``。"""
    best = None
    best_distance = tolerance
    for marker in markers:
        distance = _distance(x, y, marker.x, marker.y)
        if distance <= best_distance:
            best = marker
            best_distance = distance
    return best


def _overlay_size(overlay):
    if overlay is None:
        return 0, 0
    try:
        return int(overlay._width), int(overlay._height)
    except Exception:
        return 0, 0
