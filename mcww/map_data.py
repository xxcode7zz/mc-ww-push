"""MC-WW 交互地图的数据层：场景原点、坐标换算、点位数据与完成状态。

本模块对应「叠加在游戏窗口上的交互地图」这条需求的数据部分，职责只有三件：

1. 把游戏里 OCR 读到的**世界坐标**换算成点位数据使用的**图像坐标**；
2. 加载各场景的点位数据（``itemsData_*.json``），并按玩家位置做邻域筛选；
3. 记住哪些点位已被标记为「已完成」（保存在受保护的 ``configs/map_data``）。

换算关系来自公开的坐标约定（多个鸣潮地图工具一致）：

    图像坐标 = 世界坐标 × 1.205 + 场景原点

其中 1.205 是「世界坐标 1 米 = 地图图 1.205 像素」，各场景原点不同
（大世界、泰缇斯之底、隐海试验厂、阿维纽林、罗伊冰原）。

**点位数据不随程序打包**：它体积大（大世界一份约 7.7MB）、且会随游戏版本
变化，所以单独下载到 ``configs/map_data/``。缺数据时页面给出下载入口，
而不是让整个程序起不来。
"""

import json
import math
from pathlib import Path

from ok import Logger

logger = Logger.get_logger(__name__)

# 世界坐标 → 图像坐标的缩放。来自公开坐标约定，与 IMao 等工具一致。
WORLD_TO_IMAGE_SCALE = 1.205

# 场景定义：(场景 id, 数据文件名后缀, 中文名, 英文名, 原点 x, 原点 y)
# 原点表示「该场景世界坐标 (0,0) 落在图像坐标的哪里」。
SCENES = (
    (1, "World", "大世界", "World", 2474.0, 1957.0),
    (2, "Tethys", "泰缇斯之底", "Tethys", 8593.0, 1382.0),
    (3, "Fabricatorium", "隐海试验厂", "Fabricatorium", 7437.0, 13783.0),
    (4, "Avinoleum", "阿维纽林", "Avinoleum", 2433.0, 9030.0),
    (5, "Lahai", "罗伊冰原", "Lahai", 21662.0, 13138.0),
)

SCENE_BY_ID = {scene[0]: scene for scene in SCENES}
SCENE_BY_NAME = {scene[1]: scene for scene in SCENES}

# 点位原始数据里坐标是「世界坐标 × 100」的整数（库街区导出的单位），
# 加载时统一除以这个系数还原成米。
RAW_COORDINATE_DIVISOR = 100.0

# 数据默认放在 configs/ 下：configs 已在 .gitignore 里，属于用户本地产物，
# 且位于受保护路径之外，上游同步不会碰它。
DATA_FOLDER_NAME = "map_data"

# 数据来源，按顺序尝试。用 jsDelivr 系列镜像而不是 raw.githubusercontent：
# 国内直连 GitHub raw 实测经常 80s 超时，7MB 的文件基本拉不下来。
# 实测 jsDelivr 有两个坑，所以这里放了多个 CDN 节点轮换：
#   - 单个节点偶发 403（限流），换 fastly / gcore 节点即可；
#   - raw.githack 作为与 jsDelivr 完全独立的兜底通道。
DATA_SOURCES = (
    "https://cdn.jsdelivr.net/gh/Yepin2022/IMao-Wuthering-Waves@main/IMao-Core/src/Resource/itemsData_{name}.json",
    "https://fastly.jsdelivr.net/gh/Yepin2022/IMao-Wuthering-Waves@main/IMao-Core/src/Resource/itemsData_{name}.json",
    "https://gcore.jsdelivr.net/gh/Yepin2022/IMao-Wuthering-Waves@main/IMao-Core/src/Resource/itemsData_{name}.json",
    "https://raw.githack.com/Yepin2022/IMao-Wuthering-Waves/main/IMao-Core/src/Resource/itemsData_{name}.json",
    "https://raw.githubusercontent.com/Yepin2022/IMao-Wuthering-Waves/main/IMao-Core/src/Resource/itemsData_{name}.json",
)

# 上游导出的 JSON 带 UTF-8 BOM，用 utf-8 直接解析会抛
# "Unexpected UTF-8 BOM"，所以所有读取点统一走这个编码。
_DATA_ENCODING = "utf-8-sig"

# (scene_id, 文件绝对路径) -> ((mtime_ns, size), MapDataset)
_DATASET_CACHE = {}


def invalidate_dataset(scene_id=None):
    """丢弃点位缓存。下载完新数据后调一次，让新文件立刻生效。"""
    if scene_id is None:
        _DATASET_CACHE.clear()
        return
    for key in [k for k in _DATASET_CACHE if k[0] == scene_id]:
        _DATASET_CACHE.pop(key, None)


def data_dir(config_folder=None):
    """点位数据的本地目录。"""
    if config_folder is None:
        try:
            from ok.util.config import Config
            config_folder = Config.config_folder
        except Exception:
            config_folder = "configs"
    return Path(config_folder) / DATA_FOLDER_NAME


def data_file(scene_name, config_folder=None):
    return data_dir(config_folder) / f"itemsData_{scene_name}.json"


def scene_display_name(scene_id, chinese=True):
    scene = SCENE_BY_ID.get(scene_id)
    if scene is None:
        return ""
    return scene[2] if chinese else scene[3]


# ---------------------------------------------------------------- 坐标换算


def world_to_image(world_x, world_y, scene_id):
    """世界坐标（米）→ 图像坐标（地图图像素）。"""
    scene = SCENE_BY_ID.get(scene_id)
    if scene is None:
        return None
    origin_x, origin_y = scene[4], scene[5]
    return (
        world_x * WORLD_TO_IMAGE_SCALE + origin_x,
        world_y * WORLD_TO_IMAGE_SCALE + origin_y,
    )


def image_to_world(image_x, image_y, scene_id):
    """图像坐标 → 世界坐标，:func:`world_to_image` 的逆运算。"""
    scene = SCENE_BY_ID.get(scene_id)
    if scene is None:
        return None
    origin_x, origin_y = scene[4], scene[5]
    return (
        (image_x - origin_x) / WORLD_TO_IMAGE_SCALE,
        (image_y - origin_y) / WORLD_TO_IMAGE_SCALE,
    )


def world_distance(x1, y1, x2, y2):
    return math.hypot(x2 - x1, y2 - y1)


# ---------------------------------------------------------------- 点位数据


class MapPoint:
    """一个地图点位。坐标统一存**世界坐标（米）**，画的时候再换算。"""

    __slots__ = ("point_id", "type_id", "type_name", "world_x", "world_y", "description")

    def __init__(self, point_id, type_id, type_name, world_x, world_y, description=""):
        self.point_id = point_id
        self.type_id = type_id
        self.type_name = type_name
        self.world_x = world_x
        self.world_y = world_y
        self.description = description

    def __repr__(self):
        return f"MapPoint({self.type_name} @ {self.world_x:.0f},{self.world_y:.0f})"


class MapDataset:
    """某个场景的点位集合。

    数据文件结构（库街区导出）：

    .. code-block:: json

        [ {"id": "qzx_02", "name": "基准奇藏箱",
           "location": [{"x": 123456, "y": 654321, "description": "...", "id": "..."}]} ]

    其中 x/y 是「世界坐标 × 100」的整数。
    """

    def __init__(self, scene_id, points=None, type_names=None):
        self.scene_id = scene_id
        self.points = points or []
        self.type_names = type_names or {}

    def __len__(self):
        return len(self.points)

    def types(self):
        """返回 ``[(type_id, type_name, count), ...]``，按数量降序。"""
        counts = {}
        for point in self.points:
            entry = counts.setdefault(point.type_id, [point.type_name, 0])
            entry[1] += 1
        return sorted(
            ((type_id, name, count) for type_id, (name, count) in counts.items()),
            key=lambda item: (-item[2], item[1]),
        )

    def near(self, world_x, world_y, radius, type_ids=None, exclude_done=None):
        """取玩家附近 ``radius`` 米内的点位，按距离升序。

        逐点遍历即可：单场景最多几万个点，Python 里一次过滤在毫秒级，
        不值得为它引入空间索引结构。
        """
        radius_sq = radius * radius
        result = []
        for point in self.points:
            if type_ids is not None and point.type_id not in type_ids:
                continue
            if exclude_done is not None and point.point_id in exclude_done:
                continue
            dx = point.world_x - world_x
            dy = point.world_y - world_y
            distance_sq = dx * dx + dy * dy
            if distance_sq <= radius_sq:
                result.append((math.sqrt(distance_sq), point))
        result.sort(key=lambda item: item[0])
        return result


def load_dataset(scene_id, config_folder=None):
    """加载某场景点位。文件不存在或损坏时返回空数据集，不抛异常。

    这里是「可选功能」的边界：没下载数据时地图页仍要能打开并提示下载，
    所以缺文件属于正常状态，一律安静返回空集。

    结果按「文件路径 + 修改时间 + 大小」缓存：界面状态栏每 200ms 刷新一次，
    而大世界那个 JSON 有 16000+ 点位，不缓存会把 CPU 烧在一个纯显示用的
    统计数字上。文件被重新下载时会因指纹变化自动失效。
    """
    scene = SCENE_BY_ID.get(scene_id)
    if scene is None:
        return MapDataset(scene_id)

    path = data_file(scene[1], config_folder)
    try:
        stat = path.stat()
        fingerprint = (str(path), stat.st_mtime_ns, stat.st_size)
    except OSError:
        _DATASET_CACHE.pop((scene_id, str(path)), None)
        return MapDataset(scene_id)

    key = (scene_id, str(path))
    cached = _DATASET_CACHE.get(key)
    if cached is not None and cached[0] == fingerprint:
        return cached[1]

    try:
        raw = json.loads(path.read_text(encoding=_DATA_ENCODING))
    except FileNotFoundError:
        return MapDataset(scene_id)
    except Exception as error:
        logger.warning(f"读取点位数据失败（{path}）：{error}")
        return MapDataset(scene_id)

    points = []
    type_names = {}
    try:
        for group in raw:
            type_id = str(group.get("id") or "")
            type_name = str(group.get("name") or type_id)
            if not type_id:
                continue
            type_names[type_id] = type_name
            for location in group.get("location") or ():
                try:
                    world_x = float(location["x"]) / RAW_COORDINATE_DIVISOR
                    world_y = float(location["y"]) / RAW_COORDINATE_DIVISOR
                except (KeyError, TypeError, ValueError):
                    continue
                points.append(MapPoint(
                    point_id=str(location.get("id") or f"{type_id}:{len(points)}"),
                    type_id=type_id,
                    type_name=type_name,
                    world_x=world_x,
                    world_y=world_y,
                    description=str(location.get("description") or ""),
                ))
    except Exception as error:
        logger.warning(f"解析点位数据失败（{path}）：{error}")
        return MapDataset(scene_id)

    logger.info(f"已加载 {scene[1]} 点位 {len(points)} 个，类型 {len(type_names)} 种")
    dataset = MapDataset(scene_id, points, type_names)
    _DATASET_CACHE[key] = (fingerprint, dataset)
    return dataset


# ---------------------------------------------------------------- 完成状态


class SavedPoints:
    """已标记为「已完成」的点位 id 集合，按场景分文件保存。

    存在 ``configs/map_data/saved/``：跟着用户配置走，重装/同步都不会丢。
    """

    def __init__(self, scene_id, config_folder=None):
        self.scene_id = scene_id
        self._path = data_dir(config_folder) / "saved" / f"saved_{scene_id}.json"
        self._ids = set()
        self._load()

    def _load(self):
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except Exception as error:
            logger.warning(f"读取已完成点位失败（{self._path}）：{error}")
            return
        if isinstance(raw, list):
            self._ids = {str(item) for item in raw}

    def __contains__(self, point_id):
        return point_id in self._ids

    def __len__(self):
        return len(self._ids)

    def save(self):
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(
                json.dumps(sorted(self._ids), ensure_ascii=False), encoding="utf-8")
            return True
        except OSError as error:
            logger.warning(f"保存已完成点位失败（{self._path}）：{error}")
            return False

    def add(self, point_id):
        if point_id in self._ids:
            return False
        self._ids.add(point_id)
        self.save()
        return True

    def remove(self, point_id):
        if point_id not in self._ids:
            return False
        self._ids.discard(point_id)
        self.save()
        return True

    def clear(self):
        self._ids.clear()
        self.save()


# ---------------------------------------------------------------- 数据下载


def missing_scenes(config_folder=None):
    """返回本地还没有数据的场景 id 列表。"""
    return [scene[0] for scene in SCENES
            if not data_file(scene[1], config_folder).exists()]


def download_scene(scene_id, config_folder=None, timeout=60, on_progress=None):
    """下载单个场景的点位数据。返回 ``(成功, 提示文本)``。

    多个镜像依次尝试（见 :data:`DATA_SOURCES`）。分块写入临时文件再原子替换，
    避免下载中断留下半个 JSON —— 那种文件下次加载会解析失败，而用户很难
    看出是「下载没完成」。
    """
    scene = SCENE_BY_ID.get(scene_id)
    if scene is None:
        return False, f"unknown scene: {scene_id}"

    import urllib.request

    target = data_file(scene[1], config_folder)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".part")

    last_error = ""
    for template in DATA_SOURCES:
        url = template.format(name=scene[1])
        try:
            request = urllib.request.Request(
                url, headers={"User-Agent": "MC-WW"})
            with urllib.request.urlopen(request, timeout=timeout) as response:
                total = int(response.headers.get("Content-Length") or 0)
                received = 0
                with open(temp, "wb") as handle:
                    while True:
                        chunk = response.read(64 * 1024)
                        if not chunk:
                            break
                        handle.write(chunk)
                        received += len(chunk)
                        if on_progress is not None and total:
                            on_progress(received, total)
            if temp.stat().st_size < 1024:
                raise ValueError("downloaded file looks empty")
            # 校验一下确实是 JSON（上游带 BOM，必须用 utf-8-sig 读）
            payload = json.loads(temp.read_text(encoding=_DATA_ENCODING))
            if not isinstance(payload, list) or not payload:
                raise ValueError("unexpected json structure")
            temp.replace(target)
            invalidate_dataset(scene_id)
            logger.info(f"点位数据下载完成: {scene[1]} -> {target}")
            return True, str(target)
        except Exception as error:
            last_error = f"{error}"
            logger.warning(f"从 {url} 下载点位数据失败: {error}")
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass

    return False, last_error or "all sources failed"
