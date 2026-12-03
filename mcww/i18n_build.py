"""MC-WW 自有界面的翻译词条构建脚本。

为什么需要它：上游 ``i18n/`` 属于同步路径，每次同步都会被整体替换，所以
MC-WW 新页面的中文不能写进上游的 ``ok.po``。这里的词条独立放在
``mcww/i18n/``（受保护路径），运行时由
:func:`mcww.branding._install_translation_fallback` 作为 gettext 回退层挂上去。

用法（在项目根目录）::

    .venv/Scripts/python.exe -m mcww.i18n_build

脚本会扫描 ``mcww/ui_*.py`` 里的 ``tr("...")`` 字面量：

* 已存在的词条保留原译文；
* 新出现的词条以空译文加入，提示补翻译；
* 源码里已删除的词条一并清掉，避免 po 越滚越脏。

``.mo`` 由 po 编译而来，程序运行时只读 ``.mo``。
"""

import ast
import re
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
I18N_DIR = PACKAGE_DIR / "i18n"
LOCALES = ("zh_CN", "zh_TW")

# 需要扫描的源文件（MC-WW 自有页面）
SOURCE_GLOB = "ui_*.py"

PO_HEADER = {
    "Project-Id-Version": "MC-WW",
    "Language": "{locale}",
    "MIME-Version": "1.0",
    "Content-Type": "text/plain; charset=UTF-8",
    "Content-Transfer-Encoding": "8bit",
}

# 新词条的初始译文。已有 po 条目以 po 里的人工译文为准，这里只负责「第一次
# 生成时就带上中文」，免得每次加一句文案都要手动翻一遍。译文最终仍落在 po 里，
# 想改措辞直接改 po 即可（重跑本脚本不会覆盖已有 msgstr）。
TRANSLATIONS = {
    "zh_CN": {
        "Character Code": "角色代码",
        "Open Upstream Sync": "打开上游同步",
        "Please open the Upstream Sync page manually.": "请手动打开「上游同步」页面。",
        "Try syncing upstream first. If it still fails, open an issue with the log "
        "attached.": "请先尝试同步上游代码；如仍失败，请附上日志提交问题。",
        "The character code editor from {app}'s upstream is missing, most likely "
        "because upstream renamed or moved it.":
            "未找到 {app} 上游的角色代码编辑器，可能是上游改名或移动了该模块。",
        "Upstream Sync": "上游同步",
        "Check for Updates": "检查更新",
        "Sync Now": "立即同步",
        "Version Status": "版本状态",
        "Sync Settings": "同步设置",
        "Upstream Sources": "上游来源",
        "Syncing upstream code, please wait…": "正在同步上游代码，请稍候…",
        "Download → replace → verify. The window may freeze briefly.":
            "下载 → 替换 → 校验。期间窗口可能短暂卡顿。",
        "Check upstream on startup": "启动时检查上游",
        "Checks the upstream version quietly after startup and shows a hint when a "
        "newer version exists. It never changes code on its own.":
            "启动后在后台静默检查上游版本，发现新版本时给出提示；不会自行改动代码。",
        "Syncing replaces upstream code only (src / ok / assets / i18n and so on). "
        "MC-WW branding and its own pages are never overwritten, and a failed check "
        "rolls everything back.":
            "同步只替换上游代码（src / ok / assets / i18n 等），MC-WW 的品牌配置与自有页面"
            "不会被覆盖；校验失败会自动回滚。",
        "Not synced yet — currently running on the bundled baseline.":
            "尚未同步过，当前运行的是内置基线版本。",
        "Click \"Sync Now\" to pull the latest ok-ww code.":
            "点击「立即同步」拉取最新的 ok-ww 代码。",
        "Click \"Sync Now\" to update to it.": "点击「立即同步」升级到该版本。",
        "Check finished": "检查完成",
        "Sync failed": "同步失败",
        "Local upstream version: {version}": "本地上游版本：{version}",
        "Synced to upstream {version}": "已同步至上游 {version}",
        "Updated paths: {paths}. Restart {app} to apply.":
            "已更新：{paths}。请重启 {app} 生效。",
        "Sync finished — restart {app} to apply": "同步完成，请重启 {app} 生效",
        "Quit Now": "立即退出",
        "Last sync: {time}": "上次同步：{time}",
        "Source: {source}": "来源：{source}",
        "New upstream version found: {version} (local {local})":
            "发现上游新版本：{version}（本地 {local}）",
        "Already up to date: {version}": "已是最新版本：{version}",
        "Sync failed: {error}": "同步失败：{error}",
        "none": "无",
        "Check failed: {error}": "检查失败：{error}",
        "Release Repository": "发布仓库",
        "No release repository configured yet — the app runs locally, "
        "but packaging needs one. Run: python tools/set_repo.py <your repo>":
            "尚未配置发布仓库地址 —— 程序可以本地运行，但打包前必须设置。"
            "请执行：python tools/set_repo.py <你的仓库地址>",
        "No release repository configured yet — the app runs locally, "
        "but packaging needs one. Run: "
        "python tools/set_repo.py --cnb <url> --github <url>":
            "尚未配置发布仓库地址 —— 程序可以本地运行，但打包前必须设置。"
            "请执行：python tools/set_repo.py --cnb <CNB地址> --github <GitHub地址>",
        "primary": "优先",
        "fallback": "保底",
        "only": "仅此一个",
        "Releases": "发布页",
        "Only one channel is configured. Add the missing one as a mirror: {command}":
            "只配置了一个通道。建议补上缺的那个做镜像：{command}",

        # ---- 交互地图页 ----
        "Interactive Map": "交互地图",
        "Location Status": "定位状态",
        "Map Settings": "地图设置",
        "Point Types": "点位类型",
        "Route": "路线",
        "Map Data": "地图数据",
        "Start": "启动",
        "Stop": "停止",
        "Stopped": "已停止",
        "Press Start to overlay points on the game window.":
            "点击「启动」后，点位会叠加在游戏窗口上。",
        "Map overlay started": "地图叠加已启动",
        "Could not start: {error}": "无法启动：{error}",
        "unknown error": "未知错误",
        "Waiting for a readable coordinate…": "正在等待可识别的坐标…",
        "Stand still with the minimap visible so the coordinate under it "
        "can be read.":
            "请保持不动并让游戏小地图可见，以便读取其下方的坐标。",
        "Scene: {scene} — position {x}, {y}": "场景：{scene} — 坐标 {x}, {y}",
        "Recognised text: {text} (confidence {score})":
            "识别到的文本：{text}（置信度 {score}）",
        "Frames processed: {frames}, last pass took {elapsed} ms":
            "已处理 {frames} 帧，单次耗时 {elapsed} ms",
        "Last error: {error}": "最近一次错误：{error}",
        "Minimap measured from screen: centre ({x}, {y}), radius {r} px":
            "小地图已按画面实测：圆心 ({x}, {y})，半径 {r} 像素",
        "Minimap not detected — point placement is estimated and may be off. "
        "Keep the minimap and HUD visible.":
            "未检测到小地图，点位位置为估算值，可能不准。请保持小地图与 HUD 可见。",
        "Processing interval": "处理间隔",
        "How often the map reads the on-screen coordinates, in milliseconds. "
        "Lower is smoother but uses more CPU.":
            "每隔多少毫秒读取一次屏幕上的坐标。数值越小越跟手，但更费 CPU。",
        "Scene": "场景",
        "Auto Detect": "自动判定",
        "Auto Detect picks the scene by matching your coordinate against each "
        "scene's point data. Lock one manually if it guesses wrong.":
            "「自动判定」会用你的坐标去匹配各场景的点位数据来判断所在场景；"
            "如果判错可以手动锁定。",
        "Full-screen map": "全屏地图",
        "Draw the map across the whole game window instead of the minimap area.":
            "把地图铺满整个游戏窗口，而不是只画在小地图区域内。",
        "Show labels": "显示标签",
        "Show the name and distance of the nearest point under the minimap.":
            "在小地图下方显示最近点位的名称与距离。",
        "Hide completed": "隐藏已完成",
        "Hide points already marked as done.": "隐藏已标记为完成的点位。",
        "Leave everything unchecked to show all types.":
            "全部不勾选时显示所有类型。",
        "Start the map first — types are listed per scene.":
            "请先启动地图 —— 类型列表按场景生成。",
        "No map data downloaded for this scene yet.":
            "这个场景的点位数据还没下载。",
        "Search point types": "搜索点位类型",
        "Showing {shown} of {total} types.": "共 {total} 种类型，当前显示 {shown} 种。",
        "Showing {shown} of {total} types, {checked} selected.":
            "共 {total} 种类型，当前显示 {shown} 种，已选 {checked} 种。",
        "How to Use": "使用说明",
        "Right-click a point on the overlay to mark it as done; "
        "right-click it again to undo.":
            "在覆盖层上右键点击点位即可标记为已完成；再右键一次取消标记。",
        "Marked as done in this scene: {count}": "本场景已标记完成：{count} 个",
        "Just marked: {name}": "刚刚标记：{name}",
        "Just unmarked: {name}": "刚刚取消：{name}",
        "Add Current Position": "记录当前位置",
        "Remove Last": "撤销上一站",
        "Clear Route": "清空路线",
        "Route points: {count}. Add at least two to draw a line.":
            "路线站点：{count} 个。至少记录两个才能画线。",
        "Route points: {count}, total length {length} m":
            "路线站点：{count} 个，总长度 {length} 米",
        "No location yet — start the map and stand still until a coordinate is read.":
            "还没有定位结果 —— 请先启动地图并保持不动，直到读到坐标。",
        "Download Missing Data": "下载缺失数据",
        "Downloading map data, please wait…": "正在下载地图数据，请稍候…",
        "Map data downloaded": "地图数据已下载",
        "Download failed for: {scenes}": "以下场景下载失败：{scenes}",
        "All map data is already downloaded.": "地图数据已全部下载。",
        "Map data missing for: {scenes}. Download it first.":
            "以下场景缺少地图数据：{scenes}，请先下载。",
        "{scene}: {count} points": "{scene}：{count} 个点位",
        "{scene}: not downloaded": "{scene}：未下载",
        "World": "大世界",
        "Tethys": "泰缇斯之底",
        "Fabricatorium": "隐海试验厂",
        "Avinoleum": "阿维纽林",
        "Lahai": "罗伊冰原",
    },
    "zh_TW": {
        "Character Code": "角色代碼",
        "Open Upstream Sync": "開啟上游同步",
        "Please open the Upstream Sync page manually.": "請手動開啟「上游同步」頁面。",
        "Try syncing upstream first. If it still fails, open an issue with the log "
        "attached.": "請先嘗試同步上游程式碼；如仍失敗，請附上日誌提交問題。",
        "The character code editor from {app}'s upstream is missing, most likely "
        "because upstream renamed or moved it.":
            "未找到 {app} 上游的角色代碼編輯器，可能是上游改名或移動了該模組。",
        "Upstream Sync": "上游同步",
        "Check for Updates": "檢查更新",
        "Sync Now": "立即同步",
        "Version Status": "版本狀態",
        "Sync Settings": "同步設定",
        "Upstream Sources": "上游來源",
        "Syncing upstream code, please wait…": "正在同步上游程式碼，請稍候…",
        "Download → replace → verify. The window may freeze briefly.":
            "下載 → 取代 → 校驗。期間視窗可能短暫卡頓。",
        "Check upstream on startup": "啟動時檢查上游",
        "Checks the upstream version quietly after startup and shows a hint when a "
        "newer version exists. It never changes code on its own.":
            "啟動後在背景靜默檢查上游版本，發現新版本時給出提示；不會自行變更程式碼。",
        "Syncing replaces upstream code only (src / ok / assets / i18n and so on). "
        "MC-WW branding and its own pages are never overwritten, and a failed check "
        "rolls everything back.":
            "同步只取代上游程式碼（src / ok / assets / i18n 等），MC-WW 的品牌設定與自有頁面"
            "不會被覆寫；校驗失敗會自動回滾。",
        "Not synced yet — currently running on the bundled baseline.":
            "尚未同步過，目前執行的是內建基線版本。",
        "Click \"Sync Now\" to pull the latest ok-ww code.":
            "點擊「立即同步」取得最新的 ok-ww 程式碼。",
        "Click \"Sync Now\" to update to it.": "點擊「立即同步」升級至該版本。",
        "Check finished": "檢查完成",
        "Sync failed": "同步失敗",
        "Local upstream version: {version}": "本地上游版本：{version}",
        "Synced to upstream {version}": "已同步至上游 {version}",
        "Updated paths: {paths}. Restart {app} to apply.":
            "已更新：{paths}。請重新啟動 {app} 生效。",
        "Sync finished — restart {app} to apply": "同步完成，請重新啟動 {app} 生效",
        "Quit Now": "立即結束",
        "Last sync: {time}": "上次同步：{time}",
        "Source: {source}": "來源：{source}",
        "New upstream version found: {version} (local {local})":
            "發現上游新版本：{version}（本地 {local}）",
        "Already up to date: {version}": "已是最新版本：{version}",
        "Sync failed: {error}": "同步失敗：{error}",
        "none": "無",
        "Check failed: {error}": "檢查失敗：{error}",
        "Release Repository": "發布倉庫",
        "No release repository configured yet — the app runs locally, "
        "but packaging needs one. Run: python tools/set_repo.py <your repo>":
            "尚未設定發布倉庫位址 —— 程式可本機執行，但封裝前必須設定。"
            "請執行：python tools/set_repo.py <你的倉庫位址>",
        "No release repository configured yet — the app runs locally, "
        "but packaging needs one. Run: "
        "python tools/set_repo.py --cnb <url> --github <url>":
            "尚未設定發布倉庫位址 —— 程式可本機執行，但封裝前必須設定。"
            "請執行：python tools/set_repo.py --cnb <CNB位址> --github <GitHub位址>",
        "primary": "優先",
        "fallback": "保底",
        "only": "僅此一個",
        "Releases": "發布頁",
        "Only one channel is configured. Add the missing one as a mirror: {command}":
            "只設定了一個通道。建議補上缺的那個作為鏡像：{command}",

        # ---- 交互地圖頁 ----
        "Interactive Map": "互動地圖",
        "Location Status": "定位狀態",
        "Map Settings": "地圖設定",
        "Point Types": "點位類型",
        "Route": "路線",
        "Map Data": "地圖資料",
        "Start": "啟動",
        "Stop": "停止",
        "Stopped": "已停止",
        "Press Start to overlay points on the game window.":
            "點擊「啟動」後，點位會疊加在遊戲視窗上。",
        "Map overlay started": "地圖疊加已啟動",
        "Could not start: {error}": "無法啟動：{error}",
        "unknown error": "未知錯誤",
        "Waiting for a readable coordinate…": "正在等待可辨識的座標…",
        "Stand still with the minimap visible so the coordinate under it "
        "can be read.":
            "請保持不動並讓遊戲小地圖可見，以便讀取其下方的座標。",
        "Scene: {scene} — position {x}, {y}": "場景：{scene} — 座標 {x}, {y}",
        "Recognised text: {text} (confidence {score})":
            "辨識到的文字：{text}（信心度 {score}）",
        "Frames processed: {frames}, last pass took {elapsed} ms":
            "已處理 {frames} 幀，單次耗時 {elapsed} ms",
        "Last error: {error}": "最近一次錯誤：{error}",
        "Minimap measured from screen: centre ({x}, {y}), radius {r} px":
            "小地圖已按畫面實測：圓心 ({x}, {y})，半徑 {r} 像素",
        "Minimap not detected — point placement is estimated and may be off. "
        "Keep the minimap and HUD visible.":
            "未偵測到小地圖，點位位置為估算值，可能不準。請保持小地圖與 HUD 可見。",
        "Processing interval": "處理間隔",
        "How often the map reads the on-screen coordinates, in milliseconds. "
        "Lower is smoother but uses more CPU.":
            "每隔多少毫秒讀取一次螢幕上的座標。數值越小越跟手，但更耗 CPU。",
        "Scene": "場景",
        "Auto Detect": "自動判定",
        "Auto Detect picks the scene by matching your coordinate against each "
        "scene's point data. Lock one manually if it guesses wrong.":
            "「自動判定」會用你的座標去比對各場景的點位資料來判斷所在場景；"
            "如果判錯可以手動鎖定。",
        "Full-screen map": "全螢幕地圖",
        "Draw the map across the whole game window instead of the minimap area.":
            "把地圖鋪滿整個遊戲視窗，而不是只畫在小地圖區域內。",
        "Show labels": "顯示標籤",
        "Show the name and distance of the nearest point under the minimap.":
            "在小地圖下方顯示最近點位的名稱與距離。",
        "Hide completed": "隱藏已完成",
        "Hide points already marked as done.": "隱藏已標記為完成的點位。",
        "Leave everything unchecked to show all types.":
            "全部不勾選時顯示所有類型。",
        "Start the map first — types are listed per scene.":
            "請先啟動地圖 —— 類型清單依場景產生。",
        "No map data downloaded for this scene yet.":
            "這個場景的點位資料還沒下載。",
        "Search point types": "搜尋點位類型",
        "Showing {shown} of {total} types.": "共 {total} 種類型，目前顯示 {shown} 種。",
        "Showing {shown} of {total} types, {checked} selected.":
            "共 {total} 種類型，目前顯示 {shown} 種，已選 {checked} 種。",
        "How to Use": "使用說明",
        "Right-click a point on the overlay to mark it as done; "
        "right-click it again to undo.":
            "在覆蓋層上按滑鼠右鍵點擊點位即可標記為已完成；再按一次取消標記。",
        "Marked as done in this scene: {count}": "本場景已標記完成：{count} 個",
        "Just marked: {name}": "剛剛標記：{name}",
        "Just unmarked: {name}": "剛剛取消：{name}",
        "Add Current Position": "記錄目前位置",
        "Remove Last": "復原上一站",
        "Clear Route": "清空路線",
        "Route points: {count}. Add at least two to draw a line.":
            "路線站點：{count} 個。至少記錄兩個才能畫線。",
        "Route points: {count}, total length {length} m":
            "路線站點：{count} 個，總長度 {length} 公尺",
        "No location yet — start the map and stand still until a coordinate is read.":
            "還沒有定位結果 —— 請先啟動地圖並保持不動，直到讀到座標。",
        "Download Missing Data": "下載缺少的資料",
        "Downloading map data, please wait…": "正在下載地圖資料，請稍候…",
        "Map data downloaded": "地圖資料已下載",
        "Download failed for: {scenes}": "以下場景下載失敗：{scenes}",
        "All map data is already downloaded.": "地圖資料已全部下載。",
        "Map data missing for: {scenes}. Download it first.":
            "以下場景缺少地圖資料：{scenes}，請先下載。",
        "{scene}: {count} points": "{scene}：{count} 個點位",
        "{scene}: not downloaded": "{scene}：未下載",
        "World": "大世界",
        "Tethys": "泰緹斯之底",
        "Fabricatorium": "隱海試驗廠",
        "Avinoleum": "阿維紐林",
        "Lahai": "羅伊冰原",
    },
}


def collect_msgids() -> list:
    """抓 ``tr("...")`` 调用里的字符串字面量，按出现顺序去重。"""
    found = []
    for path in sorted(PACKAGE_DIR.glob(SOURCE_GLOB)):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = getattr(func, "attr", None) or getattr(func, "id", None)
            if name != "tr" or not node.args:
                continue
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                text = first.value
                if text and text not in found:
                    found.append(text)
    for text in dynamic_msgids():
        if text not in found:
            found.append(text)
    return found


def dynamic_msgids() -> list:
    """``tr(变量)`` 形式的词条，扫描器抓不到字面量，这里手工列出。

    两处来源：

    * 交互地图页用 ``self.tr(scene[3])`` 显示场景名；
    * 同步页的发布仓库卡用 ``self.tr(role)`` 显示通道角色
      （``mcww.release.channel_roles()`` 返回的 ``primary`` / ``fallback`` /
      ``only``）。

    不在这里登记的话，它们会被当成「源码里已不再出现」而被清理掉，
    界面就会退回显示英文键名。
    """
    texts = []
    try:
        from mcww import map_data
        texts.extend(scene[3] for scene in map_data.SCENES)
    except Exception:
        pass
    try:
        from mcww import release
        # 三种角色**全部**登记，不能只登记当前生效的那个：词条是按源码静态
        # 收集的，而配置会变（补一个通道、或清掉一个），漏登记的角色会在
        # 下一次重编译时被当成过时词条清掉，界面上就退回显示英文键名了。
        texts.extend(release.CHANNEL_ROLES)
    except Exception:
        texts.extend(("primary", "fallback", "only"))
    return texts


def build_locale(locale: str, msgids: list) -> tuple:
    """把 msgids 合并进该语言的 po 并编译 mo，返回 (新增数, 未翻译数)。"""
    import polib

    folder = I18N_DIR / locale / "LC_MESSAGES"
    folder.mkdir(parents=True, exist_ok=True)
    po_path = folder / "mcww.po"
    mo_path = folder / "mcww.mo"

    if po_path.exists():
        po = polib.pofile(str(po_path))
    else:
        po = polib.POFile()
        po.metadata = dict(PO_HEADER, Language=locale)

    seeds = TRANSLATIONS.get(locale, {})

    existing = {entry.msgid: entry for entry in po}
    added = 0
    for msgid in msgids:
        if msgid in existing:
            continue
        po.append(polib.POEntry(msgid=msgid, msgstr=seeds.get(msgid, "")))
        added += 1

    # 之前漏翻（空译文）但种子表里有译文的，顺手补上
    for entry in po:
        if entry.msgid in msgids and not entry.msgstr and seeds.get(entry.msgid):
            entry.msgstr = seeds[entry.msgid]

    # 源码里已经不再出现的词条没有保留价值
    kept = [entry for entry in po if entry.msgid in msgids and not entry.obsolete]
    for entry in po:
        if entry.msgid not in msgids:
            entry.obsolete = True
    del po[:]
    po.extend(kept)

    po.save(str(po_path))
    po.save_as_mofile(str(mo_path))

    untranslated = sum(1 for entry in kept if not entry.msgstr)
    return added, untranslated


def main():
    msgids = collect_msgids()
    if not msgids:
        print("没有扫描到任何 tr() 字面量，请检查 mcww/ui_*.py 是否存在。")
        return
    print(f"共 {len(msgids)} 条界面文案")
    for locale in LOCALES:
        try:
            added, untranslated = build_locale(locale, msgids)
        except ImportError:
            print("缺少 polib，无法编译 .mo：pip install polib")
            return
        print(f"  {locale}: 新增 {added} 条，待翻译 {untranslated} 条")


if __name__ == "__main__":
    main()
