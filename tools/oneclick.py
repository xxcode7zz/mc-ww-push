"""一键发版：配 CNB → 升版本号 → 提交 → 打 tag → 推双通道 → 触发安装包。

为什么要有这个脚本
------------------
一个可安装版本 = 一个 git tag，而安装包流水线（``.github/workflows/installer.yml``）
是 ``workflow_dispatch`` 手动触发的，且它 ``checkout`` 的是 **tag**。于是三件事
有严格的先后关系，顺序错了就会发出「配置和代码对不上」的包：

1. 先把 CNB 地址写进 ``mcww/release.json`` 与 ``pyappify.yml``；
2. 再把版本号改成新 tag（``config.py`` / ``mcww/branding.py`` /
   ``installer.yml`` 的 tag 默认值），缺一处就会出现「装了却显示旧版本」；
3. **提交之后**才打 tag —— 反过来，tag 指向的提交里没有 CNB 配置，
   打出来的安装包 China profile 仍会去拉 GitHub，国内用户照样慢。

手动执行这串命令有 6 步、跨两个远端、还要调 REST 触发 Actions，任何一步漏掉
都是「看起来成功了、用户装完才发现不对」。所以这里合成一条命令。

与其它脚本的分工
----------------
* ``set_repo.py``      —— 只写发布地址（本脚本调用它，不重复实现）；
* ``check_release.py`` —— 只做静态检查（本脚本在打 tag 前调用）；
* ``publish.py``       —— 打 tag 并推送，**假定地址已配好**、只管 git；
* ``oneclick.py``（本脚本）—— 在上面三者之上编排，并补上「触发安装包」
  和「等构建结果」这两步（``publish.py`` 不做，因为它只管 git）。

用法（在 MC-WW 目录下）::

    # 演练：只打印将要做的事，不写文件、不联网、不打 tag
    python tools/oneclick.py v1.0.3 --cnb https://cnb.cool/xxcode7zz/mc-ww-push --dry-run

    # 真跑（会先问一次 y/N）
    python tools/oneclick.py v1.0.3 --cnb https://cnb.cool/xxcode7zz/mc-ww-push

    # 地址已经配好，只升版发一版
    python tools/oneclick.py v1.0.4

    # 只触发安装包、不重复发版（补跑用）
    python tools/oneclick.py v1.0.2 --no-bump --no-channels

令牌（只从环境变量 / 文件 / 隐藏输入读，绝不落盘、绝不进 argv）
--------------------------------------------------------------
===========================  ==========================================
``MC_WW_CNB_TOKEN``          CNB 访问令牌（用户名固定 ``cnb``）
``MC_WW_GITHUB_TOKEN``       GitHub PAT（经典令牌需要 ``repo`` + ``workflow``）
===========================  ==========================================

没设环境变量时，GitHub 会先尝试复用 Git 凭据管理器里已有的令牌（平时
``git push`` 用的那个），再不行才提示粘贴。CNB 没有凭据助手可复用，
第一次需要 ``--cnb-token-file`` 或直接粘贴。

为什么 CNB 令牌缺失是硬错误而不是跳过：地址写进配置后 China profile 就指向
它，没推上去等于让国内用户去拉一个不存在的仓库。
"""

import argparse
import base64
import getpass
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

VERSION_RE = re.compile(
    r"^v?(\d+)\.(\d+)\.(\d+)(?:(-|\.)(alpha|beta|rc)(?:\.(\d+))?)?$")

# 三处版本号必须一起改：缺任何一处都会出现「装了却显示旧版本」。
#
# installer.yml 里有两个 `default:`（tag 与 profiles），不能用「匹配所有
# default」的写法 —— 那样会把 profiles 的 "" 也改成版本号。这里用
# `required: true` 锚定：只有 tag 那个输入是必填的。
#
# 第三个元素是「把匹配到的旧行换成新行」的构造函数：传入 tag，返回一个
# `re.sub` 用的回调。前两个是整行重写，第三个只替换引号内的值（保留缩进与
# 键名）。用回调而不是模板字符串，是为了不依赖 `\g<...>` 转义 —— tag 里若混
# 进反斜杠，字符串模板会静默出错。
VERSION_FILES = (
    ("config.py",
     r'^version\s*=\s*"[^"]*"',
     lambda tag: lambda match: f'version = "{tag}"',
     "打包链路按 tag 改写此行，运行时 _packaged_version() 优先读它"),
    ("mcww/branding.py",
     r'^APP_VERSION\s*=\s*"[^"]*"',
     lambda tag: lambda match: f'APP_VERSION = "{tag}"',
     "源码直跑时的兜底值，check_release 拿它与 tag 比对"),
    (".github/workflows/installer.yml",
     r'^(\s*required:\s*true\s*\n\s*default:\s*")[^"]*(")',
     lambda tag: lambda match: match.group(1) + tag + match.group(2),
     "手动触发安装包时的默认 tag"),
)

CONFIG_FILES = ("mcww/release.json", "pyappify.yml")

API = "https://api.github.com"
GITHUB_ENV = "MC_WW_GITHUB_TOKEN"
CNB_ENV = "MC_WW_CNB_TOKEN"

_ACTIVE_TOKENS = []


# ---------------------------------------------------------------- 基础工具


def mask(text):
    """把可能出现的令牌打码 —— 本脚本的输出会被截图贴进 issue。"""
    for token in _ACTIVE_TOKENS:
        if token and len(token) >= 8:
            text = str(text).replace(token, "***")
    return text


def run_git(args, check=True, capture=True, env=None, timeout=180):
    try:
        result = subprocess.run(
            ["git", *args], cwd=ROOT, text=True, capture_output=capture,
            timeout=timeout, env={**os.environ, **(env or {})})
    except subprocess.TimeoutExpired:
        raise SystemExit(
            f"git {' '.join(args)} 超过 {timeout}s 没响应 —— 该通道基本不可达，"
            "检查网络或换另一个通道。")
    if check and result.returncode != 0:
        detail = mask((result.stderr or result.stdout or "").strip())
        raise SystemExit(f"git {' '.join(args)} 失败：\n{detail}")
    return result


def run_tool(script, args):
    """调用同级脚手架，用当前解释器（保证与 venv 里的依赖一致）。"""
    return subprocess.run([sys.executable, f"tools/{script}", *args],
                          cwd=ROOT, text=True).returncode


def normalize(url):
    from mcww.release import _normalize

    return _normalize(url)


def host_of(url):
    return url.split("://", 1)[1].split("/", 1)[0]


def clean_url(url):
    """去掉 .git 与末尾斜杠，只用于打印。"""
    return url[:-4] if url.endswith(".git") else url


def auth_env(url, username, token):
    """用 extraheader 传认证，令牌不进 argv（``ps`` 里看不到）。

    不用 ``https://token@host`` 那种写法：地址会进进程列表，也常被 git
    的进度输出原样打出来。
    """
    raw = f"{username}:{token}".encode()
    header = "Authorization: basic " + base64.b64encode(raw).decode()
    return {
        **os.environ,
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": f"http.https://{host_of(url)}/.extraheader",
        "GIT_CONFIG_VALUE_0": header,
        "GIT_TERMINAL_PROMPT": "0",     # 别让凭据助手在推送途中弹窗打断
    }


def credential_from_git(host):
    """从 Git 凭据管理器取已有令牌（平时 git push 用的那个）。

    省掉再粘一次 PAT 的麻烦，但取到的可能是浏览器登录发的 OAuth 令牌，
    不一定带 ``workflow`` scope —— 触发流水线被拒时会给出对应提示。
    """
    try:
        result = subprocess.run(
            ["git", "credential", "fill"], cwd=ROOT, text=True, capture_output=True,
            input=f"protocol=https\nhost={host}\n\n", timeout=20)
    except subprocess.TimeoutExpired:
        return ""
    if result.returncode != 0:
        return ""
    for line in result.stdout.splitlines():
        if line.startswith("password="):
            return line.split("=", 1)[1].strip()
    return ""


def read_token(env_name, token_file, label, host_for_git="", dry_run=False):
    token = os.environ.get(env_name, "").strip()
    if token:
        print(f"  {label}：环境变量 {env_name}")
        return token
    if token_file:
        path = Path(token_file).expanduser()
        if not path.is_file():
            raise SystemExit(f"{label} 令牌文件不存在：{path}")
        token = path.read_text(encoding="utf-8").strip()
        if not token:
            raise SystemExit(f"{label} 令牌文件是空的：{path}")
        print(f"  {label}：从文件读取（{path.name}）")
        return token
    if host_for_git:
        token = credential_from_git(host_for_git)
        if token:
            print(f"  {label}：复用 Git 凭据管理器里的令牌")
            return token
    if not dry_run and sys.stdin.isatty():
        token = getpass.getpass(f"  粘贴 {label} 令牌（输入不回显）: ").strip()
        if token:
            print(f"  {label}：已输入")
            return token
    return ""


# ---------------------------------------------------------------- GitHub API


def api(method, path, token, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(API + path, data=data, method=method)
    request.add_header("Authorization", "Bearer " + token)
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("X-GitHub-Api-Version", "2022-11-28")
    request.add_header("User-Agent", "mc-ww-oneclick")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            raw = response.read().decode() or "{}"
            try:
                return response.status, json.loads(raw)
            except ValueError:
                return response.status, {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode(errors="replace")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"message": raw[:300]}
    except urllib.error.URLError as exc:
        raise SystemExit(f"连不上 api.github.com：{exc.reason}")


def split_owner_repo(url):
    parts = clean_url(url).rstrip("/").split("/")
    if len(parts) < 2:
        raise SystemExit(f"从 {url} 里看不出 owner/repo")
    return parts[-2], parts[-1]


def dispatch_installer(token, owner, repo, tag, profiles):
    path = f"/repos/{owner}/{repo}/actions/workflows/installer.yml/dispatches"
    status, info = api("POST", path, token,
                       {"ref": tag, "inputs": {"tag": tag, "profiles": profiles}})
    if status in (201, 204):
        return True, ""
    message = info.get("message") or f"HTTP {status}"
    if status == 404:
        return False, ("仓库或 installer.yml 不存在，或令牌看不到 Actions"
                       "（私有仓库还需确认 Actions 已启用）")
    if status == 403:
        return False, (f"令牌被拒：{message} —— 触发 workflow 需要经典 PAT 的 "
                       "`repo` + `workflow`，或细粒度 PAT 的 Actions: Read and write")
    if status == 422:
        return False, f"ref {tag} 在远端不存在或不可调度：{message}"
    return False, f"触发失败（HTTP {status}）：{message}"


def find_run(token, owner, repo, tag, tag_sha):
    status, info = api(
        "GET", f"/repos/{owner}/{repo}/actions/runs?event=workflow_dispatch&per_page=30",
        token)
    if status != 200:
        return None
    for run in info.get("workflow_runs", []):
        if not str(run.get("path", "")).endswith("installer.yml"):
            continue
        # tag 触发时 head_branch 是 tag 名，但不同 API 版本有差异，
        # 再按 commit 对一次，避免认错成别的运行。
        if run.get("head_branch") == tag or run.get("head_sha") == tag_sha:
            return run
    return None


def wait_run(token, owner, repo, tag, tag_sha, timeout):
    deadline = time.time() + timeout
    run = None
    while True:
        if run is None:
            run = find_run(token, owner, repo, tag, tag_sha)
            if run is None:
                if time.time() >= deadline:
                    return None
                print("  等待流水线出现在队列里 …")
                time.sleep(8)
                continue
            print(f"  已入队：{run.get('html_url')}")
        elif run.get("status") == "completed":
            return run
        else:
            status, info = api("GET", f"/repos/{owner}/{repo}/actions/runs/{run['id']}", token)
            if status == 200:
                run = info
                if run.get("status") == "completed":
                    return run
            print(f"  状态 {run.get('status')} …")
        if time.time() >= deadline:
            return run
        time.sleep(20)


# ---------------------------------------------------------------- 各步骤


def preflight(args):
    if run_git(["rev-parse", "--git-dir"], check=False).returncode != 0:
        raise SystemExit(f"{ROOT} 不是 git 仓库")
    if not VERSION_RE.match(args.tag):
        raise SystemExit(
            f"版本号 {args.tag!r} 不合规，pyappify 只认 v1.2.3 或 v1.2.3-beta.1，"
            "别的 tag 不会出现在更新列表里，用户永远升不到。")

    branch = run_git(["rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip()
    if branch != args.branch:
        raise SystemExit(
            f"当前在 {branch} 分支，脚本只从 {args.branch} 发版 —— "
            "从别的分支打 tag 会让已装用户更新到未测内容。")

    # 已跟踪文件的改动必须为空：tag 会带上它们，等于把半成品发出去。
    # 未跟踪文件不进 commit，只提示（工具脚本本身可能还没提交）。
    lines = run_git(["status", "--porcelain"]).stdout.splitlines()
    modified = [line for line in lines if not line.startswith("??")]
    untracked = [line for line in lines if line.startswith("??")]
    if modified:
        shown = "\n".join("  " + line for line in modified)
        raise SystemExit(f"工作区有未提交的改动，先提交或还原再发版：\n{shown}")
    if untracked:
        print(f"  提示：{len(untracked)} 个未跟踪文件不进本次提交")

    head = run_git(["rev-parse", "HEAD"]).stdout.strip()
    if run_git(["tag", "--list", args.tag]).stdout.strip() and not args.no_bump:
        raise SystemExit(
            f"tag {args.tag} 已存在。改版本号后内容与旧 tag 不同，"
            "覆盖会让已装用户的更新链断掉 —— 换一个新版本号。")
    print(f"  分支 {branch}，HEAD {head[:8]}，目标 tag {args.tag}")
    return head


def resolve_channels(args):
    """算出这次要推哪些通道、地址分别是什么。"""
    from mcww import release

    channels = dict(release.configured_channels())
    if args.cnb:
        channels["cnb"] = normalize(args.cnb)
    if args.github:
        channels["github"] = normalize(args.github)
    if args.no_channels:
        channels = {}

    order = [c for c in ("cnb", "github") if c in channels]
    return {c: channels[c] for c in order}


def configure_repo(args):
    """写发布地址。复用 set_repo.py —— 地址只允许有一处写入逻辑。"""
    if not (args.cnb or args.github):
        print("  未指定 --cnb/--github，沿用已有发布地址")
        return
    argv = []
    if args.cnb:
        argv += ["--cnb", normalize(args.cnb)]
    if args.github:
        argv += ["--github", normalize(args.github)]
    if run_tool("set_repo.py", argv) != 0:
        raise SystemExit("写入发布地址失败")


def bump_versions(tag):
    changed = []
    for rel, pattern, build_repl, _purpose in VERSION_FILES:
        path = ROOT / rel
        text = path.read_text(encoding="utf-8")
        matches = re.findall(pattern, text, flags=re.MULTILINE)
        if len(matches) != 1:
            raise SystemExit(
                f"{rel} 里唯一地匹配到 {len(matches)} 处版本号（应为 1），"
                "文件结构可能变了，请手动确认后再发版。")
        new_text, count = re.subn(pattern, build_repl(tag), text,
                                  count=1, flags=re.MULTILINE)
        if count != 1:
            raise SystemExit(f"{rel} 版本号替换失败")
        if new_text != text:
            path.write_text(new_text, encoding="utf-8")
            changed.append(rel)
    if changed:
        print(f"  已改：{', '.join(changed)} → {tag}")
    else:
        print(f"  三处版本号已是 {tag}，无需改动")
    return changed


def commit_if_needed(tag, files):
    run_git(["add", "--", *files])
    if run_git(["diff", "--cached", "--quiet"], check=False).returncode == 0:
        print("  没有需要提交的配置改动")
        return False
    message = (f"chore(release): {tag} 发布配置\n\n"
               f"同改版本号三处与发布地址（CNB 国内优先、GitHub 保底），\n"
               f"合在一个提交里，保证 tag 指向的树与安装包读到的配置一致。")
    run_git(["commit", "-m", message])
    print(f"  已提交：{run_git(['log', '--oneline', '-1']).stdout.strip()}")
    return True


def rollback(files, commit_made, tag_created, tag):
    """推送失败时收拾现场，别把半个版本留在仓库里。

    分两种程度，按「已经落盘到哪一步」决定：

    * 还没提交 —— 文件改动与暂存全部还原，工作区回到发版前；
    * 已经提交 —— 提交保留（它本身是完整的配置改动，删了反而丢信息），
      只把没推出去的本地 tag 删掉，否则下次发版会被「tag 已存在」拦住。
    """
    if commit_made:
        if tag_created:
            run_git(["tag", "-d", tag], check=False)
            print(f"  已删除本地 tag {tag}（未推送，下次可直接重跑）")
        print(f"  配置提交已保留（{tag} 的提交本身是完整的），修正问题后重跑即可")
        return
    run_git(["reset", "-q", "--", *files], check=False)
    run_git(["checkout", "--", *files], check=False)
    print("  已还原配置与版本号改动，工作区回到发版前")


def push_channel(channel, url, branch, tag, token, username):
    label = "CNB" if channel == "cnb" else "GitHub"
    if token:
        env = auth_env(url, username, token)
    else:
        # 没令牌时交给凭据管理器（push_github.py 验证过这条路可行）
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    for ref in (branch, tag):
        result = run_git(["push", "--quiet", url, ref], check=False, env=env)
        if result.returncode != 0:
            detail = mask((result.stderr or result.stdout or "").strip())
            last = detail.splitlines()[-1] if detail else "未知原因"
            raise SystemExit(f"  ✗ {label} 推送 {ref} 失败：{last}")
        print(f"  ✓ {label} 已推送 {ref}")


def print_plan(args, channels, bump):
    print("\n将执行：")
    step = 0

    def line(text):
        nonlocal step
        step += 1
        print(f"  {step}. {text}")

    if args.cnb:
        line(f"写发布地址：CNB → {normalize(args.cnb)}")
    elif args.github:
        line(f"写发布地址：GitHub → {normalize(args.github)}")
    else:
        line("发布地址：沿用已有配置")
    if bump:
        line(f"版本号：{args.tag}（config.py / branding.py / installer.yml）")
    else:
        line("版本号：不改（--no-bump）")
    line(f"提交 → 打 tag {args.tag}")
    if channels:
        line(f"推送：{', '.join(channels)} 的 {args.branch} 与 {args.tag}")
    else:
        line("不推送任何通道（--no-channels）")
    if args.no_dispatch:
        line("不触发安装包")
    else:
        line(f"触发 GitHub「安装包」流水线（tag={args.tag}）")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="一键发版：配 CNB → 升版本号 → 提交 → 打 tag → 推双通道 → 触发安装包",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="先跑一次 --dry-run 看清步骤，再真跑。")
    parser.add_argument("tag", help="新版本 tag，如 v1.0.3")
    parser.add_argument("--cnb", default="", metavar="URL", help="CNB 仓库地址（写入配置并推送）")
    parser.add_argument("--github", default="", metavar="URL", help="GitHub 仓库地址（覆盖已有配置）")
    parser.add_argument("--branch", default="main", help="发版分支（默认 main）")
    parser.add_argument("--profiles", default="", help="传给安装包的 profile，留空=全部")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划，不写文件、不联网")
    parser.add_argument("-y", "--yes", action="store_true", help="不再交互确认")
    parser.add_argument("--no-bump", action="store_true", help="不改版本号（tag 已存在且指向 HEAD）")
    parser.add_argument("--no-channels", action="store_true",
                        help="不推任何通道（只触发安装包时用）")
    parser.add_argument("--no-dispatch", action="store_true", help="不触发安装包流水线")
    parser.add_argument("--no-wait", action="store_true", help="触发后不等待结果")
    parser.add_argument("--wait-timeout", type=int, default=2400, help="等待构建的秒数（默认 40 分钟）")
    parser.add_argument("--skip-checks", action="store_true", help="跳过发布前检查（不建议）")
    parser.add_argument("--github-token-file", default="", help="从文件读 GitHub 令牌")
    parser.add_argument("--cnb-token-file", default="", help="从文件读 CNB 令牌")
    args = parser.parse_args(argv)

    print("=== 1/6 预检 ===")
    preflight(args)
    channels = resolve_channels(args)
    if args.no_channels:
        # 地址会写进配置，但这次不推 —— 那等于让用户去拉一个我们没推上去的仓库。
        # 只允许「什么都不改」的补触发用法。
        if args.cnb or args.github:
            raise SystemExit("--no-channels 不能和 --cnb/--github 一起用："
                             "写了地址却不推送，安装包会指向一个空仓库。")
        if args.no_dispatch:
            # 两个开关同时给，就真的什么都不做了 —— 与其静默成功，不如说清楚。
            raise SystemExit("--no-channels 又不触发安装包，就什么都不做了。"
                             "要么去掉 --no-channels，要么去掉 --no-dispatch。")
        print("  不推任何通道（--no-channels），本次只触发安装包")
    # --no-channels 会把 channels 清空，但触发流水线仍要知道是哪个仓库，
    # 所以这里回落到配置里的 GitHub 地址，而不是只看本次要推的通道。
    github_url = channels.get("github") or ""
    if not args.no_dispatch:
        if not github_url:
            from mcww import release
            # configured_channels() 返回 [(channel, url), ...]，转成 dict 便于取值
            github_url = dict(release.configured_channels()).get("github", "")
        if not github_url:
            # 安装包流水线在 GitHub Actions 上，没有 GitHub 就触发不了
            raise SystemExit("缺少 GitHub 地址：安装包流水线在 GitHub Actions 上，"
                             "先配 GitHub 通道（--github <地址>），或加 --no-dispatch。")

    print("\n=== 2/6 令牌 ===")
    github_token = read_token(GITHUB_ENV, args.github_token_file, "GitHub",
                              host_for_git="github.com", dry_run=args.dry_run)
    cnb_token = ""
    if "cnb" in channels:
        cnb_token = read_token(CNB_ENV, args.cnb_token_file, "CNB", dry_run=args.dry_run)
    for token in (github_token, cnb_token):
        if token:
            _ACTIVE_TOKENS.append(token)

    if not args.dry_run:
        missing = []
        if "cnb" in channels and not cnb_token:
            missing.append(f"CNB（{CNB_ENV} 或 --cnb-token-file）")
        if "github" in channels and not github_token:
            # 推送可退回凭据管理器，但触发 Actions 一定需要令牌
            if not args.no_dispatch:
                missing.append(f"GitHub（{GITHUB_ENV} 或 --github-token-file）")
        # --no-channels 时 github 不在 channels 里，但触发流水线照样要令牌 ——
        # 漏了这一条，后面 dispatch 只会拿到 401，报错还看不出是缺令牌。
        if args.no_channels and not args.no_dispatch and not github_token:
            missing.append(f"GitHub（{GITHUB_ENV} 或 --github-token-file）")
        if missing:
            raise SystemExit("缺少令牌：" + "、".join(missing)
                             + "\n配了 CNB 地址却没推上去，等于让国内用户拉一个不存在的仓库，"
                               "所以这里直接中止。")

    print("\n=== 3/6 发布配置 ===")
    print_plan(args, channels, bump=not args.no_bump)
    if args.dry_run:
        print("\n  演练：不写文件、不联网、不打 tag。")
        if args.cnb:
            print(f"  （真跑会执行 python tools/set_repo.py --cnb {normalize(args.cnb)}）")
        if not args.no_dispatch:
            print(f"  （真跑会 POST installer.yml/dispatches，ref={args.tag}）")
        return 0

    if not args.yes:
        if input("\n继续？[y/N] ").strip().lower() not in ("y", "yes"):
            raise SystemExit("已取消")

    configure_repo(args)

    print("\n=== 4/6 版本号 ===")
    changed = [] if args.no_bump else bump_versions(args.tag)
    if args.no_bump:
        print(f"  --no-bump：保持现有版本号")

    print("\n=== 5/6 提交并推送 ===")
    touched = CONFIG_FILES + tuple(changed)
    commit_made = False
    tag_created = False
    try:
        if not args.no_bump:
            commit_made = commit_if_needed(args.tag, touched)

        if not args.skip_checks:
            print("  发布前检查 …")
            if run_tool("check_release.py", ["--tag", args.tag]) != 0:
                raise SystemExit("发布前检查未通过，已中止（确实要跳：--skip-checks）")

        if not run_git(["tag", "--list", args.tag]).stdout.strip():
            run_git(["tag", "-a", args.tag, "-m", f"MC-WW {args.tag}"])
            tag_created = True
            print(f"  已创建 tag {args.tag}")
        else:
            target = run_git(["rev-parse", f"{args.tag}^{{commit}}"]).stdout.strip()
            if target != run_git(["rev-parse", "HEAD"]).stdout.strip():
                raise SystemExit(f"tag {args.tag} 指向 {target[:8]}，不是当前 HEAD，拒绝覆盖。")
            print(f"  tag {args.tag} 已存在且指向 HEAD，只补推送")

        for channel, url in channels.items():
            token = github_token if channel == "github" else cnb_token
            username = "" if channel == "github" else "cnb"
            push_channel(channel, url, args.branch, args.tag, token, username)
    except BaseException:
        print("\n· 收尾")
        rollback(touched, commit_made, tag_created, args.tag)
        raise

    tag_sha = run_git(["rev-parse", f"{args.tag}^{{commit}}"]).stdout.strip()
    print("\n=== 6/6 安装包流水线 ===")
    if args.no_dispatch:
        print("  已跳过（--no-dispatch）")
    else:
        owner, repo = split_owner_repo(github_url)
        ok, reason = dispatch_installer(github_token, owner, repo, args.tag, args.profiles)
        if not ok:
            print(f"  ✗ {reason}")
            print(f"  手动：https://github.com/{owner}/{repo}/actions/workflows/installer.yml")
            return 1
        print(f"  ✓ 已触发：https://github.com/{owner}/{repo}/actions/workflows/installer.yml")
        if args.no_wait:
            print("  不等待结果（--no-wait）")
        else:
            print(f"  等待构建（最多 {args.wait_timeout // 60} 分钟）…")
            run = wait_run(github_token, owner, repo, args.tag, tag_sha, args.wait_timeout)
            if not run:
                print("  ✗ 没等到流水线，去 Actions 页面看一眼")
            else:
                print(f"\n  构建结果：{run.get('conclusion')}  {run.get('html_url')}")
                if run.get("conclusion") != "success":
                    print("  失败时安装包不会挂到 Release，看日志定位。")

    print("\n=== 汇总 ===")
    for channel, url in channels.items():
        suffix = "/-/releases/tag/" if channel == "cnb" else "/releases/tag/"
        print(f"  {channel.upper():6s} {clean_url(url)}{suffix}{args.tag}")
    print("  界面「发布仓库」卡片应显示 CNB（优先）、GitHub（保底）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
