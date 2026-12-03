<div align="center">
  <h1 align="center">
    <img src="icons/icon.png" width="200" alt="MC-WW logo"/>
    <br/>
    MC-WW
  </h1>

  <p>
    一个基于图像识别的鸣潮自动化程序，支持后台运行，基于 <a href="https://ok-script.com">ok-script</a> 框架开发。
    <br />
    代码与识别模板来自 <a href="https://github.com/ok-oldking/ok-wuthering-waves">ok-ww</a> 上游，可在线同步更新。
    <br />
    An image-recognition-based automation tool for Wuthering Waves, built on the <a href="https://ok-script.com">ok-script</a> framework.
  </p>

  <p><i>通过 Windows 接口模拟用户进行操作，无内存读取、无文件修改</i></p>
</div>

<!-- Badges -->
<div align="center">

![平台](https://img.shields.io/badge/platform-Windows-blue)

</div>

---

## ⚠️ 免责声明

本软件为外部辅助工具，旨在自动化《鸣潮》的部分游戏流程。它完全通过模拟常规用户界面与游戏交互，遵循相关法律法规。本项目旨在简化用户的重复性操作，不会破坏游戏平衡或提供不公平优势，也绝不会修改任何游戏文件或数据。

本软件开源、免费，仅供个人学习与交流使用，请勿用于任何商业或营利性目的。因使用本软件而产生的任何问题，均与开发者无关。

请注意，根据库洛官方的《鸣潮》公平运营声明：
> 严禁利用任何第三方工具破坏游戏体验。
> 我们将严厉打击使用外挂、加速器、作弊软件、宏脚本等违规工具的行为，这些行为包括但不限于自动挂机、技能加速、无敌模式、瞬移、修改游戏数据等操作。
> 一经查证，我们将视违规情况和次数，采取包括但不限于扣除违规收益、冻结或永久封禁游戏账号等措施。

**使用本软件即表示您已阅读、理解并同意以上声明，并自愿承担一切潜在风险。**

## ✨ 主要功能

*   **高分辨率支持**: 流畅运行于 4K 及以下所有 16:9 分辨率（最低 1280x720）。部分功能兼容 21:9 等超宽屏。
*   **后台模式**: 支持游戏窗口最小化或被遮挡时在后台运行，不影响您使用电脑。
*   **智能识别**: 全角色自动识别，无需手动配置技能序列，一键启动。
*   **自动静音**: 在后台运行时，可自动将游戏静音。
*   **上游同步**: 内置「上游同步（Upstream Sync）」页面，可在线检查并拉取 ok-ww 最新代码。
*   **角色代码**: 内置「角色代码（Character Code）」页面，可查看与修改角色战斗逻辑。
*   **交互地图**: 内置「交互地图（Interactive Map）」页面，在游戏画面上实时标出附近的可收集物，支持两点折线路线与右键标记完成。

## 🗺️ 交互地图

功能参考 [IMao-Wuthering-Waves](https://github.com/Yepin2022/IMao-Wuthering-Waves) 的叠加式地图，用 Python 重写了算法（原实现是 C++/WinUI3）。做法上有两处必须偏离参考实现，原因写在代码里：

*   **定位走 OCR，不走图像匹配**。参考实现靠预计算的 `Map_features.yml` 做 SURF 匹配反推位置，但该文件不在它仓库里，且 OpenCV 5 已移除 `xfeatures2d`。我们直接读游戏界面上的世界坐标 —— 不依赖底图，也不会随地图改版失效。
*   **不叠自己的窗口**，直接用 ok-script 已有的覆盖层（点击穿透、跟随窗口、逐帧重绘）。自己再造一个要处理置顶、DPI、焦点一堆问题。

能力清单：

| 能力 | 说明 |
|---|---|
| 小地图视图 | 以玩家为中心，只画小地图圆形范围内的点位，每帧跟随移动 |
| 自动标定 | 小地图圆心与半径运行时从画面上量，不受游戏「界面缩放」设置影响（见下方「坐标换算」） |
| 大地图视图 | 打开游戏大地图时铺满窗口（近似放大，见下方「已知限制」） |
| 类型过滤 | 按场景列出点位类型，支持关键词搜索；界面高度固定，不会因类型多而撑爆 |
| 折线路线 | 记录当前位置为站点，连成折线并显示总长度 |
| 标记完成 | 在覆盖层上**右键**点位设为已完成，再右键取消；按场景落盘，重启不丢 |
| 可调间隔 | 处理间隔 50–2000ms，默认 200ms |

### 使用前提与步骤

1.  游戏内 **设置 → 其他 → 显示坐标** 打开。这是 OCR 定位的唯一前提，关了就读不到坐标。
2.  打开「交互地图」页 → 点「下载缺失数据」，等 5 个场景的点位数据下完（大世界 1.6 万点）。
3.  点「启动」，覆盖层会叠在游戏窗口上。此时切回游戏，小地图上就会出现附近点位。
4.  想记路线就点「记录当前位置」，至少两个站点才会画线。
5.  想标记某个点位已完成，把鼠标移到它上面**右键**一次；点位变灰表示已记录。

> 为什么是右键：覆盖层是点击穿透的，左键要留给游戏本身。右键在探索时没有默认行为，不抢操作。

### 坐标换算

```
游戏显示的世界坐标  --×1.205 + 场景原点-->  图像坐标
图像坐标差 × 小地图比例 + 小地图中心       -->  小地图上的屏幕坐标
```

换算系数（1.205、`1.25` 缩放）沿用参考实现的实测值，已用纯数学用例验证到 0.0000px 偏差。**y 轴这里有个坑**：参考实现在两处各取反一次，两次抵消后等价于小地图与大地图都用加号 —— 只改一处会让所有点位上下镜像。

**小地图的圆心和半径不写死，运行时从画面上量。** 参考实现把区域硬编码在 1600×900 基准上，这套做法在别处会偏：游戏的「界面缩放」设置会改变小地图在屏幕上的大小，而它**不按窗口分辨率等比缩放**。实测某台机器 1536×864 下，按基线算出的圆心是 (103,96)、半径 74，真实画面是圆心 (138,159)、半径 94 —— 圆心差 62 像素，圆根本没盖住地图区域，点位会整体飘到小地图外面。

所以程序每帧窗口尺寸变化时用霍夫圆检测量一次（约 8ms，只在启动和改分辨率时跑），并用「圆边界显著度」挡住噪声误检（真机 11.7~19.4，纯噪声 2.5~5.8，阈值取 8）。检测成功时页面会显示“小地图已按画面实测：圆心 (x, y)，半径 r 像素”；检测不到时明确提示改用估算，避免你误以为是坐标算错了。估算值来自实机标定并在 1280×720 / 1600×900 / 1920×1080 / 2560×1440 上验证过，归一化偏差 < 0.0011，其中半径按**窗口高度**归一化 —— 小地图是正圆，窗口不是 16:9 时按宽度算会随宽高比拉伸。

### 已知限制

*   **大地图是近似**：没有真实地图中心与单应矩阵，用的是固定 2.5 倍放大并以推算中心为锚点。小地图视图是精确的。
*   **小地图被遮挡时装不准**：开着大地图、隐藏 HUD、或小地图被其他窗口挡住时检测不到圆，会退回估算比例，此时点位可能偏几十像素（页面有提示）。
*   **某些情况下会判错场景**：站在这两个场景的交界处时自动判定可能猜错，可在页面里手动锁定场景。
*   **色弱/滤镜影响**：若开了强滤镜导致坐标文字偏色，OCR 可能读不出，页面会显示「等待可读坐标」。


## 🔄 上游同步

MC-WW 与上游 ok-ww 的关系是**派生 + 同步**，不是一次性复制。程序内置同步引擎，可随时把上游最新代码拉到本地：

*   **同步路径**（每次同步由上游整体替换）：`src/`、`ok/`、`assets/`、`i18n/`、`pyappify/`、`requirements.txt` 等。上游新增任务、新增角色、修改识别模板都会自动带进来。
*   **受保护路径**（同步绝不覆盖）：`mcww/`（品牌层、自有页面、翻译词条）、`config.py`（品牌入口）、`main.py`、`pyappify.yml`、`icons/icon.png`、`icons/icon.ico`、`README.md`。
*   **安全保障**：同步前后对受保护路径做 MD5 校验，一旦发现被改动就整批回滚；同步前自动备份到 `backups/`，只保留最近 3 份，无实际改动时不占空间。
*   **两条通道，按实测速度排序**：CNB（`ok-ww-update2`，浅克隆整仓约 5 秒）优先，GitHub（`ok-ww-update`）兜底。国内网络下 GitHub 归档实测约 35 KB/s，同一个 46MB 代码树要跑二十多分钟，所以不作为首选。检查版本号时只读单文件 `config.py`，任意通道都在 1 秒内返回。
*   **首次同步实测**：v3.7.20 → v3.8.0 用时约 7 秒，受保护文件零改动。

用法：打开程序左侧「上游同步」→ 点「检查更新」看是否有新版本 → 点「立即同步」拉取 → 按提示重启程序生效。

> 同步只改代码，不自动重启。框架有单实例互斥，旧进程没退干净时新实例会被挡住，所以同步完成后请手动退出再重开。

## 🎭 角色代码

「角色代码」页面让你直接查看和编辑角色的战斗逻辑（技能循环、连招判定、 Buff 处理等）：

*   角色代码来自上游 `src/char/`，可直接在页面内编辑并保存到 `configs/custom_chars/`；
*   自定义代码优先级高于内置实现，上游更新不会覆盖你的改动；
*   可导出 / 导入自定义角色代码，便于分享与备份。

## 🔧 疑难解答 (Troubleshooting)

如果遇到问题，请在提问前按以下步骤逐一排查：

1.  **杀毒软件**：将软件的安装目录添加到您的杀毒软件（包括 Windows Defender）的**信任区或白名单**中，以防文件被误删或拦截。
2.  **显示设置**：
    *   一般可以开启游戏内滤镜。
    *   可以开启 Windows HDR，但必须关闭 Auto HDR（自动 HDR）。
    *   建议关闭显卡滤镜，例如 RTX HDR、RTX 动态亮丽（RTX Dynamic Vibrance）、AMD 锐化等。
    *   使用游戏默认的亮度设置。
    *   关闭任何在游戏画面上显示信息的叠加层（如 MSI Afterburner、Fraps 等显示的帧率）。
3.  **自定义按键**：如果您修改了游戏内的默认按键，请务必在 `MC-WW` 的设置中进行同步配置。仅支持设置中列出的按键。
4.  **软件版本**：在「上游同步」页检查并同步到最新代码。
5.  **游戏性能**：请确保游戏能稳定在 **60 FPS** 运行。如果帧率不稳定，请尝试降低游戏画质或分辨率。
6.  **游戏断线**：在 `MC-WW` 设置中开启“启动后关闭启动器”，确保启动器进程未在运行；或者使用源码运行。
7.  **OpenVINO 报错**：如果遇到 `0x000005` 报错，并且使用的是带 NPU 的 Intel CPU，请更新至 Intel 最新的 NPU 驱动。
8.  **上游已改名或移动模块**：如果「角色代码」页显示降级提示，说明上游把该模块改名了，请先在「上游同步」页同步，再查看 `logs/mc-ww.log` 定位原因。
9.  **关闭自动奔跑**：游戏设置里关闭自动奔跑。
10. **为所有角色装备主声骸**：队伍中的每个角色都必须装备主声骸（画面右下角应显示声骸技能图标）。任何一个角色未装备主声骸时，自动战斗将无法正常运行，并可能反复锁定敌人而不攻击。

---

## 💻 开发者专区

### 从源码运行

```powershell
# 建议使用项目本地虚拟环境
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

> 本工作副本的虚拟环境建在工作区根目录（`MC-WW/` 的上一级），所以本文所有命令
> 开头的 `.\.venv` 要写成 `..\.venv`。正常从仓库克隆下来时 `.venv` 就在项目根目录，
> 照抄即可。

### 命令行参数

您可以通过命令行参数实现自动化启动。

```powershell
# 示例：启动后自动执行第一个任务（一条龙），并在任务完成后退出程序
.\.venv\Scripts\python.exe main.py -t 1 -e
```

*   `-t` 或 `--task`: 启动后自动执行第 N 个任务。`1` 代表任务列表中的第一个。
*   `-e` 或 `--exit`: 任务执行完毕后自动退出程序。

### 发布仓库配置（双通道：CNB 国内优先，GitHub 保底）

打包器（pyappify）会用 `pyappify.yml` 里的 `git_url` 生成安装包的更新源。这个地址
和程序里「关于」页的仓库链接是同一个事实的两个消费者，所以**只有一处配置**：

```
mcww/release.json   # 唯一配置源（不要手改，用下面的脚本写）
    ↓ 自动同步
pyappify.yml        # 两个 profile 的 git_url
```

通道分工是写在代码里的（`mcww/release.py` 的 `CHANNEL_ORDER`），不是手工维护的约定：

| profile | 绑定 | 给谁用 |
|---|---|---|
| `China` | `cnb_url` | 国内网络，走 cnb.cool |
| `Global` | `github_url` | 海外网络，走 github.com |

一次写入两处，保证永远一致：

```powershell
.\.venv\Scripts\python.exe tools\set_repo.py --cnb https://cnb.cool/你的路径/mc-ww --github https://github.com/你的用户名/mc-ww
```

直接粘网页地址即可，脚本会自动补 `.git`。校验 / 清空：

```powershell
.\.venv\Scripts\python.exe tools\set_repo.py --check   # 绑定是否正确 + 仓库可达
.\.venv\Scripts\python.exe tools\check_release.py      # 发布前全面检查（静态，不用 Qt）
.\.venv\Scripts\python.exe tools\set_repo.py --clear   # 清空（回到未配置状态）
```

地址留空时程序照常本地运行（链接回退到上游说明页），但发版检查会拒绝打 tag ——
避免发出一个更新必然 404 的安装包。也可以用环境变量 `MC_WW_CNB_URL` /
`MC_WW_GITHUB_URL` 临时覆盖，不落盘。

`tools/check_release.py` 分两档，这是有意的：普通 push 时配置缺失只警告（仓库刚
建、地址还没填的阶段不该每次 push 都红），带上 `--tag` 才是发版检查，配置缺失直接
判失败。

#### 界面上的「发布仓库」卡片

「上游同步」页底部有一张 `Release Repository` 卡片，直接显示当前配置的实际状态 ——
不用跑脚本或等打包就能发现地址没填。三种状态对应三种标注：

| 配置情况 | 卡片标注 | 含义 |
|---|---|---|
| 两个通道都配 | `CNB（优先）`、`GitHub（保底）` | 国内走 CNB，海外自动落 GitHub |
| 只配了一个 | `GitHub（仅此一个）` | **没有后备通道**，那一边断了就没有替代 |
| 都没配 | 「尚未配置发布仓库」 | 程序可本地运行，但打包前必须设置 |

单通道时刻意标成「仅此一个」而不是「优先」：设计上 GitHub 只是海外保底，标成
「优先」会让人以为国内还有一条更快的通道。同时卡片只给出**缺的那一边**的补齐命令
（如 `python tools/set_repo.py --cnb <url>`），避免把已配好的地址再填一遍而覆盖错。

角色判定只有 `mcww/release.py` 的 `channel_roles()` 一处，界面只负责把它画出来 ——
这类「界面和脚本各判一次」的分叉是配置类 bug 的常见来源。

### 发布新版本

一个 git tag = 一个可安装版本。pyappify 会把该 tag 的整棵工作树拉下来覆盖安装，
所以 tag 内容必须就是当前主干的内容：

```powershell
# 1) 演练：跑检查 + 打印要执行的命令，不联网、不打 tag
.\.venv\Scripts\python.exe tools\publish.py v1.0.0 --dry-run

# 2) 真发布（CNB 优先，失败或未配自动降级到 GitHub）
$env:MC_WW_CNB_TOKEN    = "你的 CNB 访问令牌"      # 用户名固定为 cnb
$env:MC_WW_GITHUB_TOKEN = "你的 GitHub PAT"        # 需要 repo 权限
.\.venv\Scripts\python.exe tools\publish.py v1.0.0

# 只推单个通道 / 查看状态
.\.venv\Scripts\python.exe tools\publish.py --only cnb
.\.venv\Scripts\python.exe tools\publish.py --list
```

令牌**只从环境变量读**，脚本不写 remote、不写 credential 文件、输出时打码。

### 一键发版（含配 CNB 与触发安装包）

上面那串手工步骤有 6 步、跨两个远端、还要单独去点一次 Actions。`oneclick.py`
把它们串成一条命令，并且**按正确顺序**做：安装包流水线 `checkout` 的是 tag，
所以 CNB 地址和版本号必须先进提交、再打 tag —— 顺序反了，打出来的安装包
China profile 仍会去拉 GitHub。

```powershell
# 演练：只打印计划，不写文件、不联网、不打 tag
.\.venv\Scripts\python.exe tools\oneclick.py v1.0.3 --cnb https://cnb.cool/你的路径/mc-ww-push --dry-run

# 真跑：写地址 → 升版本号 → 提交 → 打 tag → 推双通道 → 触发安装包并等结果
.\.venv\Scripts\python.exe tools\oneclick.py v1.0.3 --cnb https://cnb.cool/你的路径/mc-ww-push

# 地址已配好，只升版发一版
.\.venv\Scripts\python.exe tools\oneclick.py v1.0.4

# tag 已经推过，只补触发安装包
.\.venv\Scripts\python.exe tools/oneclick.py v1.0.2 --no-bump --no-channels
```

它替你做掉的判断：

| 情况 | 处理 |
|---|---|
| 工作区有已跟踪文件的改动 | 直接拒绝 —— tag 会带上半成品 |
| 不在 `--branch`（默认 main） | 直接拒绝，避免从别的分支发版 |
| tag 已存在且要改版本号 | 拒绝覆盖，防止已装用户更新链断掉 |
| 配了 CNB 却没有 CNB 令牌 | 中止 —— 不推上去等于让国内用户拉空仓库 |
| 三处版本号只改到一处 | 每处都必须**唯一命中**，匹配数不对就报错退出 |
| 提交后推送失败 | 删掉未推送的本地 tag，提交保留，改完直接重跑 |
| 还没提交就失败 | 还原全部改动，工作区回到发版前 |

触发安装包后用 GitHub REST 轮询，直到构建结束并打印结论（`--no-wait` 可跳过，
`--wait-timeout` 调超时）。令牌来源与风险控制同 `publish.py`：环境变量优先，
其次令牌文件，GitHub 还会复用 Git 凭据管理器里已有的令牌；全程不进 argv、
不落盘、输出打码。

### 两个通道各自的流水线

推送 tag 之后，两条通道会各自跑自己那份流水线，产出**同名同结构**的源码包
（`MC-WW-<tag>.zip`），所以用户从哪边下都一样：

| 通道 | 流水线文件 | 触发 | 做的事 |
|---|---|---|---|
| CNB | `.cnb.yml` | `push` / PR / `tag_push` | 分支：只跑检查；tag：校验 → `git archive` → `git:release` → 挂附件 |
| GitHub | `.github/workflows/` | `push` / PR / `v*` tag | 同上，`check.yml` 只跑检查，`release.yml` 发版 |

两边都先建 Release 再挂附件 —— 顺序不能颠倒，附件必须挂在已存在的 Release 上。
`gh release create` 重跑时会走 `upload --clobber`，所以流水线可以安全重跑。

`tools/check_release.py` 会核对这两份流水线是否存在、是否覆盖 tag 发版；少一边
（比如只有 CNB），GitHub 就只是能推代码、产不出 Release，保底通道名存实亡。

### 首次上传到 GitHub

仓库刚建、还没有远端时，用这个脚本推第一版。它和 `publish.py` 的分工是：
`push_github.py` 管「代码上去」，`publish.py` 管「发一个版本」。

```powershell
# 演练：只打印要执行的步骤
.\.venv\Scripts\python.exe tools\push_github.py https://github.com/你的用户名/mc-ww --dry-run

# 真推（会提示粘贴令牌，输入时不回显、不进 shell 历史）
.\.venv\Scripts\python.exe tools\push_github.py https://github.com/你的用户名/mc-ww
```

三点设计约束，都是为了避免令牌泄漏：

- 令牌**不进命令行参数**。走 `http.extraheader` 经环境变量注入，进程列表里看不到。
- 令牌**不落盘**。不写 `.git/config`、不写 `.git-credentials`、不写 `.netrc`；
  `origin` 只存干净地址，之后交给 Git Credential Manager 管。
- 输出**一律打码**，包括 `mask()` 覆盖到的 git 报错。

GitHub 令牌需要 `repo` 权限（经典 PAT）或 `Contents: Read and write`（细粒度）。

要连 tag 一起推（推完 GitHub Actions 会自动发版）加 `--tags`。

CNB 访问令牌在「个人设置 → 访问令牌」生成（需 `repo-contents` 读写权限），
GitHub 在 Settings → Developer settings → Personal access tokens 生成。

推 tag 之后 CNB 会触发 `.cnb.yml` 里的发版流水线：校验 → 用 `git archive` 打包 →
建 Release → 用 `cnbcool/attachments` 挂附件。附件地址形如
`https://cnb.cool/<组>/<仓库>/-/releases/download/v1.0.0/MC-WW-v1.0.0.zip`。

### 目录结构与同步边界

```
MC-WW/
├── main.py               # 启动入口（调用 bootstrap 后启动 OK）
├── config.py             # 【受保护】品牌入口，导入 upstream_config 并改写品牌
├── upstream_config.py    # 【同步】上游原始 config.py
├── LICENSE.txt           # 【受保护】AGPL-3.0 许可证全文
├── .cnb.yml              # CNB 流水线（push 检查 / tag 发版）
├── .github/workflows/    # GitHub Actions（check.yml 只检查，release.yml 发版）
├── mcww/                 # 【受保护】MC-WW 自有代码
│   ├── branding.py       #   品牌改写、运行时补丁、翻译回退
│   ├── release.py        #   双通道地址、角色判定、可达性探测
│   ├── release.json      #   地址唯一配置源（tools/set_repo.py 写入）
│   ├── sync_engine.py    #   上游同步引擎（下载/替换/校验/回滚）
│   ├── ui_sync_tab.py    #   「上游同步」页面
│   ├── ui_char_code_tab.py # 「角色代码」页面
│   ├── ui_map_tab.py     #   「交互地图」页面（界面与调度）
│   ├── map_data.py       #     场景原点、坐标换算、点位数据、完成状态
│   ├── map_locator.py    #     截图 → OCR → 世界坐标 → 场景判定
│   ├── map_overlay.py    #     覆盖层绘制（点位/玩家/路线/悬停/右键标记）
│   ├── map_settings.json #   交互地图页的开关（自动生成，可删）
│   ├── i18n_build.py     #   MC-WW 自有词条构建脚本
│   └── i18n/             #   自有翻译（zh_CN / zh_TW）
├── tools/                # 【受保护】维护脚本
│   ├── set_repo.py       #   写入双通道地址（同步 json 与 pyappify.yml）
│   ├── check_release.py  #   发布前检查（静态，可在裸 python 镜像跑）
│   ├── push_github.py    #   首次上传 GitHub（令牌不进 argv、不落盘）
│   ├── publish.py        #   打 tag 并推送（CNB 优先、GitHub 保底）
│   └── oneclick.py       #   一键发版：配 CNB → 升版 → 推 → 触发安装包
├── src/                  # 【同步】上游任务与角色代码
├── ok/                   # 【同步】ok-script 框架
├── assets/               # 【同步】识别模板
├── i18n/                 # 【同步】上游翻译
├── icons/                # icon.png / icon.ico 受保护，任务图标可同步
└── backups/              # 同步前自动备份（已 gitignore）
```

改代码前请先看这张表：**改 `src/` 里的东西会在下次同步时丢失**，需要长期保留的逻辑请放进 `mcww/`，或用 `mcww/branding.py` 的运行时补丁挂上去。

### 回归测试

仓库根目录的 `_tmp/` 下有一组自检脚本，都不联网（发布链路那组会读本机配置但只做静态核对），
跑完以 `ALL ... PASSED` 收尾，改动相关模块后建议整组跑一遍：

```powershell
# 交互地图与小地图标定
.\.venv\Scripts\python.exe _tmp\verify_minimap_align.py   # 圆检测、多分辨率归一化、噪声零误检
.\.venv\Scripts\python.exe _tmp\verify_dataset_cache.py   # 点位数据缓存与失效
.\.venv\Scripts\python.exe _tmp\verify_filter_search.py   # 类型过滤与搜索
.\.venv\Scripts\python.exe _tmp\verify_right_click.py     # 右键标记完成与持久化
.\.venv\Scripts\python.exe _tmp\verify_publish_chain.py   # 双通道角色、缺失提示、同步页卡片、README 一致性
```

`verify_publish_chain.py` 尤其值得注意：它会在临时目录里伪造 `release.json`，分别模拟
「都没配 / 只配一个 / 两个都配」三种状态，因此不依赖本机实际配置就能验证界面文案 ——
包括「只配 GitHub 时不能标成优先」这类容易静默回归的点。

`smoke_map_tab.py` / `smoke_startup.py` 会真的启动 Qt，退出时 ok 的看门狗直接调
`os._exit`，所以它们打印不出结尾的 `PASSED`，看到 `Window has fully displayed`
且日志无 Traceback 即视为通过。

### 维护 MC-WW 自有翻译

新增 `mcww/ui_*.py` 里的 `self.tr("...")` 文案后，重跑构建脚本即可更新 `.po` / `.mo`：

```powershell
.\.venv\Scripts\python.exe -m mcww.i18n_build
```

脚本会保留已有译文、补入新词条、清掉源码里已删除的条目。

两条容易踩的规则：

*   **只能写 `self.tr("字面量")`**。构建脚本用 AST 扫的是字符串字面量，`self.tr(变量)` 抓不到，该条目会在下次构建时被当成「源码已删除」清掉。确实需要动态词条（比如 `self.tr(scene[3])` 显示场景名）时，把取值源登记到 `i18n_build.dynamic_msgids()` 里。
*   改了词条要重跑构建，`.mo` 才会重新编译；只改 `.po` 不重新构建，界面不会变。

## ❤️ 致谢

MC-WW 基于以下开源项目，遵循上游 AGPL-3.0 许可证：

*   [ok-oldking/ok-wuthering-waves](https://github.com/ok-oldking/ok-wuthering-waves) — 上游主体，任务逻辑、角色代码与识别模板均来自这里
*   [ok-oldking/ok-script](https://github.com/ok-oldking/ok-script) — 自动化框架
*   [lazydog28/mc_auto_boss](https://github.com/lazydog28/mc_auto_boss)
*   [ok-oldking/OnnxOCR](https://github.com/ok-oldking/OnnxOCR)
*   [zhiyiYo/PyQt-Fluent-Widgets](https://github.com/zhiyiYo/PyQt-Fluent-Widgets)
*   [Toufool/AutoSplit](https://github.com/Toufool/AutoSplit)
*   [Yepin2022/IMao-Wuthering-Waves](https://github.com/Yepin2022/IMao-Wuthering-Waves) — 「交互地图」的功能参考（我们用 Python 重写了算法，未复用其 C++ 代码）

上游代码版权归 ok-ww 作者所有。本项目的品牌层（`mcww/`）与自有页面由 MC-WW 维护。
