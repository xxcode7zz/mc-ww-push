"""MC-WW 交互地图页。

对应需求：「参考 IMao-Wuthering-Waves 的功能，加进 MC-WW」—— 即一张叠加在
游戏窗口上的交互地图：小地图上标出附近的可收集物、大地图上标出视野内的点位、
按路线连成折线、右键把点位标成「已完成」。

本模块只做**界面与调度**，实际的三层分别在：

* :mod:`mcww.map_data` —— 场景原点、坐标换算、点位数据、完成状态；
* :mod:`mcww.map_locator` —— 截图 → OCR → 世界坐标 → 场景判定；
* :mod:`mcww.map_overlay` —— 覆盖层绘制（点位、玩家、路线、悬停框）。

为什么不叠一张自己的窗口：ok-script 已经有一个和游戏窗口同尺寸、点击穿透、
每帧重绘的覆盖层（``ok/ui/overlay/win32_gdi.py``），用 ``overlay.draw(key, cb)``
注册一个 painter 就能在上面画。自己再开一个窗口要处理跟随、DPI、置顶、
点击穿透一堆事，还会和已有覆盖层抢焦点。

文案一律英文 msgid，中文由 ``mcww/i18n`` 词条提供 —— 上游 ``i18n/`` 属于
同步路径，把中文写死在源码里会随上游更新一起被替换掉。
"""

import json
import threading
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLineEdit, QScrollArea,
                               QVBoxLayout, QWidget)

from ok import Logger
from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.cards import SettingGroup, SettingRow
from ok.ui.qt.kit.feedback import show_toast
from ok.ui.qt.kit.inputs import ComboBox, NumberBox
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.switch import Switch
from ok.ui.qt.widget.CustomTab import CustomTab

from mcww import map_data, map_overlay
from mcww.branding import PACKAGE_DIR

logger = Logger.get_logger(__name__)

# 界面刷新间隔（毫秒）。定位本身按 session.interval_ms 跑，界面只是把结果
# 读出来显示；200ms 足够跟手，又不至于每帧都重排布局。
UI_TICK_MS = 200

# 鼠标位置采样间隔（毫秒）。覆盖层是点击穿透的，收不到鼠标事件，只能主动
# 轮询全局光标。50ms 一次足够让悬停高亮跟手，开销也可以忽略。
MOUSE_TICK_MS = 50

SETTINGS_FILE = PACKAGE_DIR / "map_settings.json"

# 自动场景在界面上的显示值。下拉第 0 项固定是「自动」，其余是 5 个场景。
AUTO_SCENE_INDEX = 0

# 点位类型列表的固定高度（像素）。大世界有 355 种类型，一种一行约 40px，
# 全铺出来要一万多像素；限高后靠滚动条，页面总高度就稳住了。240px 大约
# 露出 5~6 行，配合搜索框够用。
FILTER_AREA_HEIGHT = 240


class _Settings:
    """把界面开关落到受保护的 ``mcww/`` 目录，重启后仍有效。"""

    def __init__(self):
        self._data = {}
        try:
            data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._data = data
        except Exception:
            self._data = {}

    def get(self, key, default=None):
        return self._data.get(key, default)

    def set(self, key, value):
        self._data[key] = value
        try:
            SETTINGS_FILE.write_text(
                json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as error:
            logger.warning(f"保存交互地图设置失败: {error}")


class McWwMapTab(CustomTab):
    """「Interactive Map」页。"""

    def __init__(self):
        super().__init__()
        self._settings = _Settings()
        self.session = map_overlay.MapSession()
        self._downloading = False
        self._last_scene_reported = None
        self._mouse_timer = None

        self._build_header()
        self._build_status()
        self._build_settings()
        self._build_data()

        self._apply_saved_settings()
        self._refresh_status()

        # 界面状态轮询。用 QTimer 而不是在工作线程里直接改控件 —— Qt 的控件
        # 只能在主线程碰。
        self._ui_timer = QTimer(self)
        self._ui_timer.setInterval(UI_TICK_MS)
        self._ui_timer.timeout.connect(self._refresh_status)
        self._ui_timer.start()

    # ------------------------------------------------------------ 构建界面

    def _build_header(self):
        header = QWidget(self.view)
        layout = QHBoxLayout(header)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(Label(self.tr("Interactive Map"), "subtitle", header))
        layout.addStretch(1)

        self.start_button = Button(
            self.tr("Start"), icon="play", variant="primary", parent=header)
        self.start_button.clicked.connect(self._start_clicked)
        layout.addWidget(self.start_button)

        self.stop_button = Button(self.tr("Stop"), icon="stop", parent=header)
        self.stop_button.clicked.connect(self._stop_clicked)
        layout.addWidget(self.stop_button)
        self.add_widget(header)

    def _build_status(self):
        widget = QWidget(self.view)
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.status_label = Label("", "body", widget, word_wrap=True)
        layout.addWidget(self.status_label)
        self.detail_label = Label("", "secondary", widget, word_wrap=True)
        layout.addWidget(self.detail_label)
        # 小地图几何的来源。点位画得准不准全看它 —— 检测成功就是实测圆心，
        # 检测失败就退回按比例估算，后者可能偏几十像素，得让用户看得出来。
        self.calibration_label = Label("", "caption", widget, word_wrap=True)
        layout.addWidget(self.calibration_label)
        self.hint_label = Label("", "caption", widget, word_wrap=True)
        layout.addWidget(self.hint_label)
        self.add_card(self.tr("Location Status"), widget)

        # 操作说明。覆盖层是点击穿透的，界面上没有任何可点的东西，不写清楚
        # 「右键能标记」用户根本不会发现。
        tips = QWidget(self.view)
        tips_layout = QVBoxLayout(tips)
        tips_layout.setContentsMargins(0, 0, 0, 0)
        tips_layout.setSpacing(4)
        self.usage_label = Label(
            self.tr("Right-click a point on the overlay to mark it as done; "
                    "right-click it again to undo."),
            "secondary", tips, word_wrap=True)
        tips_layout.addWidget(self.usage_label)
        self.saved_label = Label("", "caption", tips, word_wrap=True)
        tips_layout.addWidget(self.saved_label)
        self.add_card(self.tr("How to Use"), tips)

    def _build_settings(self):
        # 处理间隔。参考实现把这个值做成可调的，默认 16ms；我们用 OCR 定位，
        # 单帧十几毫秒，200ms 已经足够顺滑，过快只是白烧 CPU。
        self.interval_box = NumberBox(
            self.session.interval_ms,
            minimum=self.session.MIN_INTERVAL_MS,
            maximum=self.session.MAX_INTERVAL_MS,
            step=50,
        )
        self.interval_box.valueChanged.connect(self._interval_changed)

        # 场景：自动判定 + 5 个手动锁定项。自动判定靠「最近邻点位距离」，
        # 但玩家站在场景交界处时可能猜错，所以留手动锁定。
        scene_items = [self.tr("Auto Detect")]
        for scene in map_data.SCENES:
            scene_items.append(self.tr(scene[3]))
        self.scene_combo = ComboBox(scene_items)
        self.scene_combo.currentIndexChanged.connect(self._scene_changed)

        # 视图模式：小地图（叠在游戏小地图上）/ 大地图（铺满窗口）
        self.bigmap_switch = Switch(False)
        self.bigmap_switch.toggled.connect(self._bigmap_changed)

        self.labels_switch = Switch(True)
        self.labels_switch.toggled.connect(self._labels_changed)

        self.hide_done_switch = Switch(False)
        self.hide_done_switch.toggled.connect(self._hide_done_changed)

        group = SettingGroup(self.tr("Map Settings"))
        group.add_row(SettingRow(
            self.tr("Processing interval"),
            self.tr("How often the map reads the on-screen coordinates, in milliseconds. "
                    "Lower is smoother but uses more CPU."),
            self.interval_box,
        ))
        group.add_row(SettingRow(
            self.tr("Scene"),
            self.tr("Auto Detect picks the scene by matching your coordinate against each "
                    "scene's point data. Lock one manually if it guesses wrong."),
            self.scene_combo,
        ))
        group.add_row(SettingRow(
            self.tr("Full-screen map"),
            self.tr("Draw the map across the whole game window instead of the minimap area."),
            self.bigmap_switch,
        ))
        group.add_row(SettingRow(
            self.tr("Show labels"),
            self.tr("Show the name and distance of the nearest point under the minimap."),
            self.labels_switch,
        ))
        group.add_row(SettingRow(
            self.tr("Hide completed"),
            self.tr("Hide points already marked as done."),
            self.hide_done_switch,
        ))
        self.add_card("", group)

        # 类型过滤：大世界有 355 种点位，全画上去会糊成一片；全列出来又会把
        # 页面撑到几千像素高。所以给一个搜索框 + 限高滚动区，只按名字筛。
        filter_widget = QWidget(self.view)
        filter_layout = QVBoxLayout(filter_widget)
        filter_layout.setContentsMargins(0, 0, 0, 0)
        filter_layout.setSpacing(6)
        self.filter_hint = Label(
            self.tr("Leave everything unchecked to show all types."),
            "caption", filter_widget, word_wrap=True)
        filter_layout.addWidget(self.filter_hint)

        self.filter_search = QLineEdit(filter_widget)
        self.filter_search.setPlaceholderText(self.tr("Search point types"))
        self.filter_search.setClearButtonEnabled(True)
        self.filter_search.textChanged.connect(self._filter_search_changed)
        filter_layout.addWidget(self.filter_search)

        self.filter_scroll = QScrollArea(filter_widget)
        self.filter_scroll.setWidgetResizable(True)
        self.filter_scroll.setFrameShape(QFrame.NoFrame)
        self.filter_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.filter_scroll.setFixedHeight(FILTER_AREA_HEIGHT)
        self.filter_box = QWidget(self.filter_scroll)
        self.filter_box_layout = QVBoxLayout(self.filter_box)
        self.filter_box_layout.setContentsMargins(0, 0, 0, 0)
        self.filter_box_layout.setSpacing(2)
        self.filter_box_layout.setAlignment(Qt.AlignTop)
        self.filter_scroll.setWidget(self.filter_box)
        filter_layout.addWidget(self.filter_scroll)
        self._filter_widgets = {}
        self._filter_rows = []
        self.add_card(self.tr("Point Types"), filter_widget)

        # 路线：参考实现的「按 Q 记 AB 两点」。这里改成显式按钮，因为
        # 我们要抢占全局热键会跟游戏自己的按键打架。
        route_widget = QWidget(self.view)
        route_layout = QVBoxLayout(route_widget)
        route_layout.setContentsMargins(0, 0, 0, 0)
        route_layout.setSpacing(6)
        self.route_label = Label("", "secondary", route_widget, word_wrap=True)
        route_layout.addWidget(self.route_label)
        route_buttons = QWidget(route_widget)
        route_button_layout = QHBoxLayout(route_buttons)
        route_button_layout.setContentsMargins(0, 0, 0, 0)
        route_button_layout.setSpacing(8)
        self.route_add_button = Button(
            self.tr("Add Current Position"), icon="plus", parent=route_buttons)
        self.route_add_button.clicked.connect(self._route_add_clicked)
        route_button_layout.addWidget(self.route_add_button)
        self.route_undo_button = Button(
            self.tr("Remove Last"), icon="reset", parent=route_buttons)
        self.route_undo_button.clicked.connect(self._route_undo_clicked)
        route_button_layout.addWidget(self.route_undo_button)
        self.route_clear_button = Button(
            self.tr("Clear Route"), icon="trash", parent=route_buttons)
        self.route_clear_button.clicked.connect(self._route_clear_clicked)
        route_button_layout.addWidget(self.route_clear_button)
        route_button_layout.addStretch(1)
        route_layout.addWidget(route_buttons)
        self.add_card(self.tr("Route"), route_widget)

    def _build_data(self):
        widget = QWidget(self.view)
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.data_label = Label("", "secondary", widget, word_wrap=True)
        layout.addWidget(self.data_label)
        self.download_button = Button(
            self.tr("Download Missing Data"), icon="download", variant="primary", parent=widget)
        self.download_button.clicked.connect(self._download_clicked)
        layout.addWidget(self.download_button)
        self.add_card(self.tr("Map Data"), widget)

    # ------------------------------------------------------------ 基本信息

    @property
    def name(self):
        return self.tr("Interactive Map")

    @property
    def icon(self):
        # 用白名单里的名字而不是语义枚举：语义枚举只有 6 个值，没有地图相关
        # 的，``nav_icon`` 会回退成 grid。``globe`` 是白名单里最贴切的。
        return "globe"

    # ------------------------------------------------------------ 生命周期

    def _start_clicked(self):
        if not self._check_data_ready():
            return
        if self.session.start():
            overlay = self._overlay()
            if overlay is not None:
                self.session.attach_overlay(overlay)
            self._start_mouse_tracking()
            show_toast(self, self.tr("Map overlay started"), tone="success")
        else:
            show_toast(self, self.tr("Could not start: {error}").format(
                error=self.session.last_error or self.tr("unknown error")), tone="danger")
        self._refresh_status()

    def _stop_clicked(self):
        self._stop_mouse_tracking()
        self.session.stop()
        self._refresh_status()

    def _overlay(self):
        """取共享覆盖层。取不到时返回 ``None``，页面其余功能照常可用。"""
        try:
            return self.get_overlay_view()
        except Exception as error:
            logger.warning(f"取覆盖层失败: {error}")
            return None

    def _start_mouse_tracking(self):
        if self._mouse_timer is not None:
            return
        self._mouse_timer = QTimer(self)
        self._mouse_timer.setInterval(MOUSE_TICK_MS)
        self._mouse_timer.timeout.connect(self._sample_mouse)
        self._mouse_timer.start()

    def _stop_mouse_tracking(self):
        if self._mouse_timer is not None:
            self._mouse_timer.stop()
            self._mouse_timer.deleteLater()
            self._mouse_timer = None
        self.session.mouse_position = None

    def _sample_mouse(self):
        """把光标位置换算成「相对游戏客户区」的坐标喂给会话。

        覆盖层坐标原点是游戏客户区左上角，而 ``QCursor.pos()`` 是屏幕坐标，
        所以要减去覆盖层自己的位置。拿不到覆盖层位置就当作光标不在窗口内。
        """
        overlay = self.session._overlay
        if overlay is None:
            self.session.mouse_position = None
            return
        try:
            origin_x = int(getattr(overlay, "_x", 0))
            origin_y = int(getattr(overlay, "_y", 0))
            width = int(getattr(overlay, "_width", 0))
            height = int(getattr(overlay, "_height", 0))
        except Exception:
            self.session.mouse_position = None
            return
        if width <= 0 or height <= 0:
            self.session.mouse_position = None
            return
        point = QCursor.pos()
        x = point.x() - origin_x
        y = point.y() - origin_y
        if 0 <= x < width and 0 <= y < height:
            self.session.mouse_position = (x, y)
        else:
            self.session.mouse_position = None

    # ------------------------------------------------------------ 设置项

    def _apply_saved_settings(self):
        interval = int(self._settings.get("interval_ms", self.session.interval_ms))
        self.session.set_interval(interval)
        self.interval_box.setValue(self.session.interval_ms)

        scene_id = self._settings.get("scene_id")
        index = AUTO_SCENE_INDEX
        if scene_id in map_data.SCENE_BY_ID:
            index = list(map_data.SCENE_BY_ID).index(scene_id) + 1
        self.scene_combo.setCurrentIndex(index)
        self.session.locator.lock_scene(None if index == AUTO_SCENE_INDEX else scene_id)

        self.bigmap_switch.setChecked(bool(self._settings.get("big_map", False)))
        self.session.big_map_mode = self.bigmap_switch.isChecked()

        self.labels_switch.setChecked(bool(self._settings.get("show_labels", True)))
        self.session.show_labels = self.labels_switch.isChecked()

        self.hide_done_switch.setChecked(bool(self._settings.get("hide_done", False)))
        self.session.hide_done = self.hide_done_switch.isChecked()

    def _interval_changed(self, value):
        self.session.set_interval(int(value))
        self._settings.set("interval_ms", self.session.interval_ms)

    def _scene_changed(self, index):
        if index == AUTO_SCENE_INDEX:
            self.session.locator.lock_scene(None)
            self._settings.set("scene_id", None)
        else:
            scene_id = list(map_data.SCENE_BY_ID)[index - 1]
            self.session.locator.lock_scene(scene_id)
            self._settings.set("scene_id", scene_id)
        self._rebuild_filter(index)
        # 换场景会改 locator.fix.scene_id，画面上的点位集合随之全变。
        self.session.request_redraw()
        self._refresh_status()

    def _bigmap_changed(self, checked):
        self.session.big_map_mode = bool(checked)
        self._settings.set("big_map", bool(checked))
        self.session.request_redraw()

    def _labels_changed(self, checked):
        self.session.show_labels = bool(checked)
        self._settings.set("show_labels", bool(checked))
        self.session.request_redraw()

    def _hide_done_changed(self, checked):
        self.session.hide_done = bool(checked)
        self._settings.set("hide_done", bool(checked))
        self.session.request_redraw()

    # ------------------------------------------------------------ 类型过滤

    def _rebuild_filter(self, index):
        """按当前场景重建类型勾选列表。

        勾选项做成普通 ``Switch``：场景里类型动辄几十上百，用多选下拉体验很差。
        但「只列出当前场景实际存在」并不足以控制数量 —— 大世界实测有 **355 种**
        类型，一行一个也要一万多像素。所以外面套一个限高滚动区，再给一个搜索框
        按名字筛，勾选状态与搜索关键词在重建时都会保留。

        勾选的类型存进 ``session.type_ids``；一个都不勾时置 ``None`` 表示「全都要」，
        与覆盖层的 ``type_ids is None`` 约定一致。
        """
        for row, _text in self._filter_rows:
            row.setParent(None)
            row.deleteLater()
        self._filter_rows = []
        self._filter_widgets = {}

        scene_id = self._current_scene_id()
        if scene_id is None:
            self.session.type_ids = None
            self.filter_hint.setText(
                self.tr("Start the map first — types are listed per scene."))
            self.filter_search.setEnabled(False)
            return
        dataset = self.session.dataset_for_scene(scene_id)
        types = dataset.types()
        if not types:
            self.session.type_ids = None
            self.filter_hint.setText(
                self.tr("No map data downloaded for this scene yet."))
            self.filter_search.setEnabled(False)
            return

        self.filter_search.setEnabled(True)
        self.filter_hint.setText(
            self.tr("Leave everything unchecked to show all types."))
        for type_id, type_name, count in types:
            switch = Switch(False)
            switch.toggled.connect(self._filter_toggled)
            label = f"{self.tr(type_name)} ({count})"
            row = SettingRow(label, None, switch, indent=False)
            self.filter_box_layout.addWidget(row)
            self._filter_widgets[type_id] = switch
            # 搜索文本用「界面上显示的文字」+「类型 id」两份：点位名本身是游戏内
            # 中文名（如「基准奇藏箱」），而 type_id 是 ``qzx_02`` / ``T_IconC_046_UI``
            # 这类符号，两种用户都可能拿来搜，一起进 haystack 最省事。
            self._filter_rows.append((row, f"{label}\n{type_id}".casefold()))

        # 重建后把当前关键词重新应用一次，否则切场景会把搜索结果清空。
        self._apply_filter_search(self.filter_search.text())

    def _filter_search_changed(self, text):
        self._apply_filter_search(text)

    def _apply_filter_search(self, text):
        """按关键词显示/隐藏类型行。空关键词表示全部显示。

        统计「显示了几行」时不能用 ``row.isVisible()`` —— 那一层父窗口还没显示
        （比如页面刚构造完、或本页不在前台）时，所有子控件都返回 ``False``，
        数字会莫名其妙全是 0。``isHidden()`` 只反映「这一行有没有被显式隐藏」，
        与本行自己的显隐意图一致。
        """
        keyword = (text or "").strip().casefold()
        total = len(self._filter_rows)
        visible = 0
        for row, haystack in self._filter_rows:
            matched = not keyword or keyword in haystack
            row.setVisible(matched)
            visible += 1 if matched else 0
        if not total:
            return
        checked = sum(1 for switch in self._filter_widgets.values()
                      if switch.isChecked())
        if keyword and checked:
            self.filter_hint.setText(
                self.tr("Showing {shown} of {total} types, {checked} selected.").format(
                    shown=visible, total=total, checked=checked))
        elif keyword:
            self.filter_hint.setText(
                self.tr("Showing {shown} of {total} types.").format(
                    shown=visible, total=total))
        elif checked:
            self.filter_hint.setText(
                self.tr("Showing {shown} of {total} types, {checked} selected.").format(
                    shown=visible, total=total, checked=checked))
        else:
            self.filter_hint.setText(
                self.tr("Leave everything unchecked to show all types."))

    def _filter_toggled(self, _checked):
        selected = {type_id for type_id, switch in self._filter_widgets.items()
                    if switch.isChecked()}
        self.session.type_ids = selected or None
        # 让提示语里的「已选 N 项」跟着更新
        self._apply_filter_search(self.filter_search.text())
        self.session.request_redraw()

    def _current_scene_id(self):
        index = self.scene_combo.currentIndex()
        if index != AUTO_SCENE_INDEX:
            return list(map_data.SCENE_BY_ID)[index - 1]
        return self.session.scene_id

    # ------------------------------------------------------------ 路线

    def _route_add_clicked(self):
        fix = self.session.fix
        if fix is None:
            show_toast(self, self.tr("No location yet — start the map and stand still "
                                     "until a coordinate is read."), tone="warning")
            return
        self.session.route.append(fix.world_x, fix.world_y)
        self._refresh_route()
        self.session.request_redraw()

    def _route_undo_clicked(self):
        self.session.route.pop()
        self._refresh_route()
        self.session.request_redraw()

    def _route_clear_clicked(self):
        self.session.route.clear()
        self._refresh_route()
        self.session.request_redraw()

    def _refresh_route(self):
        route = self.session.route
        if len(route) < 2:
            self.route_label.setText(
                self.tr("Route points: {count}. Add at least two to draw a line.").format(
                    count=len(route)))
            return
        self.route_label.setText(
            self.tr("Route points: {count}, total length {length} m").format(
                count=len(route), length=f"{route.length():.0f}"))

    # ------------------------------------------------------------ 数据

    def _check_data_ready(self):
        missing = map_data.missing_scenes()
        if not missing:
            return True
        names = "、".join(
            self.tr(map_data.SCENE_BY_ID[scene_id][3]) for scene_id in missing)
        show_toast(self, self.tr("Map data missing for: {scenes}. Download it first.").format(
            scenes=names), tone="warning", duration=6000)
        return False

    def _download_clicked(self):
        if self._downloading:
            return
        missing = map_data.missing_scenes()
        if not missing:
            show_toast(self, self.tr("All map data is already downloaded."), tone="neutral")
            return
        self._downloading = True
        self.download_button.setEnabled(False)
        self.data_label.setText(self.tr("Downloading map data, please wait…"))
        threading.Thread(target=self._download_worker, args=(missing,),
                         name="MCWW-MapDownload", daemon=True).start()

    def _download_worker(self, missing):
        results = []
        for scene_id in missing:
            name = map_data.SCENE_BY_ID[scene_id][1]
            ok, message = map_data.download_scene(scene_id)
            results.append((name, ok, message))
        # 回到主线程再动界面
        QTimer.singleShot(0, lambda: self._download_done(results))

    def _download_done(self, results):
        self._downloading = False
        self.download_button.setEnabled(True)
        failed = [item for item in results if not item[1]]
        if failed:
            names = ", ".join(item[0] for item in failed)
            show_toast(self, self.tr("Download failed for: {scenes}").format(scenes=names),
                       tone="danger", duration=8000)
        else:
            show_toast(self, self.tr("Map data downloaded"), tone="success")
        self._rebuild_filter(self.scene_combo.currentIndex())
        self._refresh_status()

    # ------------------------------------------------------------ 状态刷新

    def _refresh_status(self):
        running = self.session.running
        self.start_button.setEnabled(not running)
        self.stop_button.setEnabled(running)
        self._refresh_calibration_line(running)

        fix = self.session.fix
        if not running:
            self.status_label.setText(self.tr("Stopped"))
            self.detail_label.setText(
                self.tr("Press Start to overlay points on the game window."))
            self._refresh_data_line()
            self._refresh_route()
            self._refresh_saved_line()
            return
        if fix is None:
            self.status_label.setText(self.tr("Waiting for a readable coordinate…"))
            self.detail_label.setText(
                self.tr("Stand still with the minimap visible so the coordinate under it "
                        "can be read."))
        else:
            scene_name = map_data.SCENE_BY_ID.get(fix.scene_id, (None, None, "?", "?"))
            self.status_label.setText(
                self.tr("Scene: {scene} — position {x}, {y}").format(
                    scene=self.tr(scene_name[3]), x=f"{fix.world_x:.0f}",
                    y=f"{fix.world_y:.0f}"))
            stats = self.session.stats
            self.detail_label.setText(
                self.tr("Recognised text: {text} (confidence {score})").format(
                    text=fix.text, score=f"{fix.score:.2f}"))
            self.hint_label.setText(
                self.tr("Frames processed: {frames}, last pass took {elapsed} ms").format(
                    frames=stats.get("frames", 0),
                    elapsed=f"{stats.get('last_ms', 0):.0f}"))
            if fix.scene_id != self._last_scene_reported:
                self._last_scene_reported = fix.scene_id
                self._rebuild_filter(self.scene_combo.currentIndex())
        if self.session.last_error:
            self.hint_label.setText(self.tr("Last error: {error}").format(
                error=self.session.last_error))
        self._refresh_data_line()
        self._refresh_route()
        self._refresh_saved_line()

    def _refresh_calibration_line(self, running):
        """显示小地图几何是从画面量出来的，还是按比例估的。

        这件事必须让用户看见：点位准不准完全取决于这组几何。游戏「界面缩放」
        一改，小地图在屏幕上就变大变小，而它不按分辨率等比缩放，所以写死
        坐标必偏 —— 实测某台机器偏了 62 像素，点位会整体飘到小地图外面。
        检测成功时告诉用户量到的圆心与半径；失败时明确说「当前是估算」，
        否则用户会以为是代码算错了坐标。
        """
        if not running:
            self.calibration_label.setText("")
            return
        circle = self.session.minimap_calibration
        if circle is None:
            self.calibration_label.setText(
                self.tr("Minimap not detected — point placement is estimated and may "
                        "be off. Keep the minimap and HUD visible."))
            return
        center_x, center_y, radius = circle
        self.calibration_label.setText(
            self.tr("Minimap measured from screen: centre ({x}, {y}), radius {r} px").format(
                x=f"{center_x:.0f}", y=f"{center_y:.0f}", r=f"{radius:.0f}"))

    def _refresh_saved_line(self):
        """显示当前场景的已完成点位数，以及最近一次右键操作的结果。

        数量直接问 ``SavedPoints``（内存里的 set，不读盘），200ms 刷一次也不
        心疼；``len()`` 是 O(1) 的。
        """
        scene_id = self.session.scene_id or self._current_scene_id()
        if scene_id is None:
            self.saved_label.setText("")
            return
        saved = self.session.renderer.saved_for(scene_id)
        text = self.tr("Marked as done in this scene: {count}").format(count=len(saved))
        toggle = self.session.last_toggle
        if toggle is not None:
            marker, done = toggle
            if done:
                text += "　" + self.tr("Just marked: {name}").format(
                    name=self.tr(marker.point.type_name))
            else:
                text += "　" + self.tr("Just unmarked: {name}").format(
                    name=self.tr(marker.point.type_name))
        self.saved_label.setText(text)

    def _refresh_data_line(self):
        parts = []
        for scene in map_data.SCENES:
            path_exists = map_data.data_file(scene[1]).exists()
            if path_exists:
                dataset = self.session.dataset_for_scene(scene[0])
                parts.append(self.tr("{scene}: {count} points").format(
                    scene=self.tr(scene[3]), count=len(dataset.points)))
            else:
                parts.append(self.tr("{scene}: not downloaded").format(
                    scene=self.tr(scene[3])))
        self.data_label.setText("　".join(parts))
        self.download_button.setEnabled(
            not self._downloading and bool(map_data.missing_scenes()))

    # ------------------------------------------------------------ 页面钩子

    def on_activated(self):
        """切到本页时刷新一次，避免显示停留在几分钟前的状态。"""
        self._refresh_status()

    def closeEvent(self, event):
        self._stop_mouse_tracking()
        self.session.stop()
        super().closeEvent(event)
