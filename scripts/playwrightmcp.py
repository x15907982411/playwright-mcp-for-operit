#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Playwright MCP for Operit —— 自举转发器 (v1.1.2)

设计目标：无论从 Operit 市场（自动 npm install）还是手动解压安装，
首次启动都能自己把依赖补齐，做到真正的「装完即用」。

启动流程：
  1. 定位 node（PATH / NODE_BIN）
  2. 定位 @playwright/mcp 的 cli.js：
       ① 插件目录内 node_modules（市场 npm install 产物 / 手动 npm i 产物）
       ② 全局 npm root -g
       ③ 都没有 → 自动 npm i（本地优先，失败回退全局）
  3. 定位 Chromium（headless）：
       ① PLAYWRIGHT_CHROME_BIN 环境变量
       ② ~/.cache/ms-playwright 与 /root/.cache/ms-playwright（多路径 + 非空 + build 校验；多个 build 并存时优先 PW_MCP_PREFERRED_BUILD，默认 1237）
       ③ 都没有 → 受控下载已知可用 build（PW_MCP_BROWSER_BUILD，默认 1237）；
          设 PW_MCP_BROWSER_BUILD=0 回到上游默认 install-browser 行为
  4. exec 到 node cli.js --headless --no-sandbox --executable-path <chrome>

环境变量（均可选）：
  NODE_BIN                 指定 node 可执行文件
  NPM_BIN                  指定 npm 可执行文件（默认：与 NODE_BIN 同目录 → PATH）
  PLAYWRIGHT_CHROME_BIN    指定 Chromium 可执行文件
  PW_MCP_VER               MCP 版本，默认 0.0.86
  PW_MCP_MIN_BUILD         期望的 chromium build 下限，默认 1237（低于此值仅告警不报错）
  PW_MCP_PREFERRED_BUILD   多个 build 并存时优先选用，默认 1237；设 0 关闭偏好
                           （proot 下 rev1246+ 启动即 SIGTRAP，见 docs/TROUBLESHOOTING.md 问题 13）
  PW_MCP_KNOWN_BAD_MIN     已知坏 build 下限，默认 1246（选中 build >= 此值且 != 1237 时拒绝启动）
  PW_MCP_AUTO_INSTALL      0 = 不自动安装 MCP 包
  PW_MCP_AUTO_DOWNLOAD     0 = 不自动下载 Chromium
  PW_MCP_BROWSER_BUILD     无缓存时受控下载的目标 build，默认 1237；设 0 回到上游默认下载
  PW_MCP_BROWSER_URL       覆盖受控下载 URL（默认按架构拼官方 CDN）
  PW_MCP_BROWSER_SHA256    受控下载的预期 SHA-256；默认 arm64+1237 有内置值，自定义 URL 必须显式提供（不构成来源真实性证明）
  PW_MCP_LOG_MAX           日志轮转阈值（字节），默认 1048576（1MB），超限转 bootstrap.log.1
  PLAYWRIGHT_BROWSERS_PATH 显式设置时只搜该目录，不回退默认路径（Playwright 标准变量）
  PLAYWRIGHT_DOWNLOAD_HOST 仅对 PW_MCP_BROWSER_BUILD=0 的上游 install-browser 生效（受控下载用 PW_MCP_BROWSER_URL）
  PW_MCP_NPM_REGISTRY      指定 npm registry（例如国内镜像）
  PW_MCP_EXTRA_ARGS        追加给 MCP server 的参数，空格分隔

诊断日志全部输出到 stderr（Operit 日志可见），且同步落盘到插件目录下的
bootstrap.log，便于用户事后排查。
"""

from __future__ import annotations

import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
import shlex
import time
import urllib.request
import zipfile
import zlib
try:
    import fcntl  # Linux/proot 用于下载锁；其他平台降级为无锁
except ImportError:  # pragma: no cover
    fcntl = None

def _int_env(name: str, default: int) -> int:
    """读取整数型环境变量；非法值只告警并回退默认值，不让配置笔误搞崩进程。

    ⚠️ 这里不能用 log()：它依赖 LOG_MAX_BYTES，而本函数可能在其之前被调用。
    """
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        print("[warn] 环境变量 %s=%r 不是合法整数，已回退默认值 %d" % (name, raw, default),
              file=sys.stderr)
        return default


MCP_PKG = "@playwright/mcp"
MCP_VER = os.environ.get("PW_MCP_VER", "0.0.86")
MIN_CHROMIUM_BUILD = _int_env("PW_MCP_MIN_BUILD", 1237)
# 已知可用 build：proot 环境下 rev1246+（CFT 154.x）启动即 SIGTRAP，
# 而 1237 在旧/新驱动下均实测完全兼容。多个 build 并存时优先选它，
# 避免「选最新」反而选到会崩的版本。设 PW_MCP_PREFERRED_BUILD=0 关闭偏好。
PREFERRED_BUILD = _int_env("PW_MCP_PREFERRED_BUILD", 1237)
# 已知坏 build 下限：proot 环境下 rev1246+（CFT 154.x）启动即 SIGTRAP。
# 最终选中的 build 若 >= 此值且 != 1237，将直接拒绝启动（外审#1）。
KNOWN_BAD_BUILD_MIN = _int_env("PW_MCP_KNOWN_BAD_MIN", 1246)
KNOWN_GOOD_BUILD = 1237
# A-01：无缓存时的受控下载目标（已知可用 build）。设 0 关闭受控下载，回到上游默认行为。
BROWSER_BUILD = _int_env("PW_MCP_BROWSER_BUILD", 1237)
# 内置 SHA-256：默认官方 URL、build 1237、arm64 资产（2026-12-13 在目标设备真实下载后记录）。
# 用途是检测 CDN 文件变化与下载损坏，**不构成来源真实性证明**。
DEFAULT_BROWSER_SHA256 = "a188a0c13a944da8eb9b327dd473bf0378a10e170b2729d75b7be4520a9cfa1a"
# 环境变量可覆盖；自定义 URL 必须显式提供。
BROWSER_SHA256 = os.environ.get("PW_MCP_BROWSER_SHA256", "").strip().lower()

def _expected_sha(build: int, custom: bool) -> str:
    """返回本次下载的预期 SHA-256（空串表示没有可信预期值）。"""
    if custom or BROWSER_SHA256:
        return BROWSER_SHA256
    arch = platform.machine().lower()
    if build == 1237 and arch in ("aarch64", "arm64"):
        return DEFAULT_BROWSER_SHA256
    return ""
HERE = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(HERE, "bootstrap.log")


# ---------------------------------------------------------------- 日志

def _stamp() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


LOG_MAX_BYTES = _int_env("PW_MCP_LOG_MAX", 1024 * 1024)
_log_rotated = False  # 仅在进程首次 log() 时检查一次大小；此后不再 stat（转发器生命周期极短）


def _rotate_log_if_needed() -> None:
    """日志超过 LOG_MAX_BYTES 时轮转一份（bootstrap.log.1），避免无限膨胀。"""
    global _log_rotated
    if _log_rotated:
        return
    _log_rotated = True
    try:
        if os.path.isfile(LOG_PATH) and os.path.getsize(LOG_PATH) > LOG_MAX_BYTES:
            os.replace(LOG_PATH, LOG_PATH + ".1")
    except OSError:
        pass


def log(msg: str, level: str = "INFO") -> None:
    line = f"[{_stamp()}][{level}] {msg}"
    print(f"[playwrightmcp] {msg}", file=sys.stderr, flush=True)
    try:
        _rotate_log_if_needed()
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def die(msg: str, hint: str = "") -> None:
    log(msg, "ERROR")
    if hint:
        log(hint, "HINT")
    print(f"\n[playwrightmcp] 启动失败：{msg}", file=sys.stderr, flush=True)
    if hint:
        print(f"[playwrightmcp] 建议：{hint}", file=sys.stderr, flush=True)
    print("[playwrightmcp] 详细日志见插件目录 bootstrap.log", file=sys.stderr, flush=True)
    sys.exit(1)


# ---------------------------------------------------------------- 查找

def find_node() -> str | None:
    env_bin = os.environ.get("NODE_BIN")
    candidates = [env_bin] if env_bin else []
    candidates += [
        shutil.which("node"),
        "/usr/bin/node",
        "/usr/local/bin/node",
        os.path.expanduser("~/.local/bin/node"),
    ]
    for cand in candidates:
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            major = _node_major(cand)
            if major is None:
                log(f"跳过 {cand}（无法解析版本）", "WARN")
                continue
            if major < 20:
                log(f"跳过 {cand}（node {major} < 20，不满足要求）", "WARN")
                continue
            return cand
    return None


def _node_major(node_path: str) -> int | None:
    """返回 node 主版本号；解析失败返回 None。"""
    try:
        proc = subprocess.run(
            [node_path, "-p", "process.versions.node.split('.')[0]"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15,
        )
        raw = (proc.stdout or b"").decode("utf-8", "replace").strip()
        return int(raw) if raw.isdigit() else None
    except Exception:
        return None


def run(cmd: list[str], timeout: int = 900, env: dict | None = None,
        cwd: str | None = None) -> subprocess.CompletedProcess:
    merged = os.environ.copy()
    if env:
        merged.update(env)
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=timeout,
        env=merged,
        cwd=cwd,
    )


def npm_registry_args() -> list[str]:
    # 默认用官方源：0.0.86 依赖 playwright-core@1.66.0-alpha-*（alpha），
    # 国内镜像 npmmirror 可能未同步 -> ETARGET。如需镜像，设 PW_MCP_NPM_REGISTRY。
    registry = os.environ.get("PW_MCP_NPM_REGISTRY") or "https://registry.npmjs.org"
    return ["--registry", registry]


def _pkg_version(cli_path: str) -> str | None:
    """读取 @playwright/mcp 包的 package.json 版本（cli.js 同目录），失败返回 None。"""
    import json as _json
    pkg = os.path.join(os.path.dirname(cli_path), "package.json")
    try:
        with open(pkg, encoding="utf-8") as fh:
            return _json.load(fh).get("version")
    except Exception:  # noqa: BLE001
        return None


def _cli_usable(cli_path: str) -> bool:
    """cli.js 最低可用性：文件大小 > 1KB（防“包目录残缺/损坏”被当可用，外审v4#3）。"""
    try:
        return os.path.getsize(cli_path) > 1024
    except OSError:
        return False


def find_npm(node: str | None = None) -> str | None:
    """解析 npm 可执行文件。优先 NPM_BIN；其次与 NODE_BIN 同目录（成套 runtime）；最后 PATH。"""
    explicit = os.environ.get("NPM_BIN", "").strip()
    if explicit:
        if os.path.isfile(explicit) and os.access(explicit, os.X_OK):
            return explicit
        log(f"NPM_BIN={explicit} 不可执行，回退探测", "WARN")
    if node:
        base = os.path.dirname(node)
        for name in ("npm", "npm.cmd"):
            cand = os.path.join(base, name)
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                return cand
    return shutil.which("npm")

def _node_env(node: str | None) -> dict | None:
    """让 npm 的 #!/usr/bin/env node 也指向我们选定的 Node（PATH 前置）。"""
    if not node:
        return None
    d = os.path.dirname(node)
    path = os.environ.get("PATH", "")
    return {"PATH": d + (os.pathsep + path if path else "")}

def find_mcp_cli(node: str, npm: str | None = None) -> tuple[str | None, str]:
    """返回 (cli.js 路径, 来源描述)。检查顺序：插件内 → 全局。
    仅接受版本与 MCP_VER 一致的候选（外审#2：本地旧版/版本不符不再盲用）。
    （node/npm 用于定位与之配套的全局 npm 根目录。）"""
    npm = npm or "npm"
    local = os.path.join(HERE, "node_modules", MCP_PKG, "cli.js")
    if os.path.isfile(local) and _cli_usable(local):
        v = _pkg_version(local)
        if v == MCP_VER:
            return local, "插件本地 node_modules"
        log(f"本地 {MCP_PKG} 版本={v or '未知'}，与期望 {MCP_VER} 不符，将尝试校准安装", "WARN")

    roots: list[str] = []
    try:
        proc = run([npm, "root", "-g"], timeout=30, env=_node_env(node))
        if proc.stdout.strip():
            roots.append(proc.stdout.strip().splitlines()[-1].strip())
    except Exception:
        pass
    roots += [
        "/usr/lib/node_modules",
        "/usr/local/lib/node_modules",
        os.path.expanduser("~/.npm-global/lib/node_modules"),
    ]
    for root in roots:
        if not root:
            continue
        cand = os.path.join(root, MCP_PKG, "cli.js")
        if os.path.isfile(cand) and _cli_usable(cand):
            v = _pkg_version(cand)
            if v == MCP_VER:
                return cand, f"全局 node_modules（{root}）"
            log(f"全局 {cand} 版本={v or '未知'}，与期望 {MCP_VER} 不符，跳过", "WARN")
    return None, "未找到（或版本不符）"


def install_mcp(node: str, npm: str | None = None) -> str | None:
    """自动安装 MCP 包（本地优先）。返回安装后的 cli.js 路径或 None。"""
    if os.environ.get("PW_MCP_AUTO_INSTALL", "1") == "0":
        return None

    npm = npm or "npm"
    spec = f"{MCP_PKG}@{MCP_VER}"
    log(f"未找到 {MCP_PKG}，开始自动安装（{spec}）……")

    # ① 插件本地安装（优先：随插件目录走，不污染全局）
    pkg_json = os.path.join(HERE, "package.json")
    if not os.path.isfile(pkg_json):
        try:
            with open(pkg_json, "w", encoding="utf-8") as fh:
                fh.write('{\n  "name": "playwright-mcp-for-operit-runtime",\n  "private": true\n}\n')
        except OSError:
            pass
    try:
        proc = run([npm, "install", "--no-audit", "--no-fund", *npm_registry_args(), spec], timeout=900, cwd=HERE, env=_node_env(node))  # #3 显式 cwd
        if proc.returncode == 0:
            cli = os.path.join(HERE, "node_modules", MCP_PKG, "cli.js")
            if os.path.isfile(cli):
                v_after = _pkg_version(cli)
                if v_after == MCP_VER:
                    log(f"本地安装成功：{cli}")
                    return cli
                log(f"本地安装后版本={v_after or '未知'}，与期望 {MCP_VER} 不符，转全局回退", "WARN")
            else:
                log("本地安装返回 0 但未找到 cli.js，转全局回退", "WARN")
        else:
            log(f"本地安装失败（exit={proc.returncode}）：{(proc.stdout or '')[-500:]}", "WARN")
    except Exception as exc:  # noqa: BLE001
        log(f"本地安装异常：{exc}", "WARN")

    # ② 全局安装（回退）
    log("尝试全局安装……")
    try:
        proc = run([npm, "install", "-g", "--no-audit", "--no-fund", *npm_registry_args(), spec], timeout=900, env=_node_env(node))
        if proc.returncode == 0:
            cli, src = find_mcp_cli(node, npm)
            if cli:
                log(f"全局安装成功：{cli}（{src}）")
                return cli
            log("全局安装返回 0 但未找到匹配版本的 cli.js", "WARN")
        else:
            log(f"全局安装失败（exit={proc.returncode}）：{(proc.stdout or '')[-500:]}", "WARN")
    except Exception as exc:  # noqa: BLE001
        log(f"全局安装异常：{exc}", "WARN")
    return None


# 目录名可能是 chromium-1237，也可能是 chromium_headless_shell-1237（下划分段）。
# 2026-12-06 外审 R1：旧实现只认 part.startswith("chromium-")，headless shell 路径
# 会被解析成 0，于是「rev>=1246 拒绝启动」的拦截被静默绕过。这里与 install.sh
# 里 sed 的提取规则保持一致；Shell 的贪婪匹配取最后一个目录段，这里从右往左扫。
_CHROMIUM_DIR_RE = re.compile(r"^chromium(?:[_-][a-z]+)*[_-](\d+)")

def _chrome_build(path: str) -> int:
    """从路径中提取 chromium build 号（chromium-1237 / chromium_headless_shell-1237），失败返回 0。"""
    try:
        path = os.path.realpath(path)
    except Exception:  # noqa: BLE001
        pass
    parts = path.replace("\\", "/").split("/")
    for part in reversed(parts):
        match = _CHROMIUM_DIR_RE.match(part)
        if match:
            return int(match.group(1))
    return 0

def _is_valid_chrome_candidate(path: str, expected_build: int | None = None) -> bool:
    """判断一个 chrome 路径是否是可复用的候选（find_chrome 与下载锁内复查共用）。"""
    try:
        if not (os.path.isfile(path) and os.access(path, os.X_OK)):
            return False
        if os.path.getsize(path) <= 1024 * 1024:  # 过滤残缺/空文件
            return False
        if expected_build is not None and _chrome_build(path) != expected_build:
            return False
        return True
    except OSError:
        return False


def find_chrome() -> str | None:
    env_bin = os.environ.get("PLAYWRIGHT_CHROME_BIN")
    if env_bin and os.path.isfile(env_bin) and os.access(env_bin, os.X_OK) and os.path.getsize(env_bin) > 1024 * 1024:
        return env_bin

    pref = PREFERRED_BUILD
    best: tuple[int, str] | None = None
    # PLAYWRIGHT_BROWSERS_PATH 是 Playwright 的标准环境变量，显式设置时应独占优先：
    # 用户指定了目录却仍去扫默认路径，会选到「不在预期位置」的浏览器，也让测试不可控。
    env_path = os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or ""
    if env_path:
        # 显式指定了就只认这个目录：即使目录不存在也不回退到默认路径，
        # 否则「指定了却没生效」会被静默掩盖，排查时极难定位。
        if not os.path.isdir(env_path):
            log(f"PLAYWRIGHT_BROWSERS_PATH={env_path} 不存在或不是目录，不会回退到默认路径", "WARN")
        bases = [env_path]
    else:
        bases = [
            os.path.expanduser("~/.cache/ms-playwright"),
            "/root/.cache/ms-playwright",
        ]
    for base in bases:
        if not base or not os.path.isdir(base):
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            if "chrome-linux" not in dirpath:
                continue
            for name in filenames:
                if name != "chrome":
                    continue
                full = os.path.join(dirpath, name)
                if not _is_valid_chrome_candidate(full):
                    continue
                build = _chrome_build(full)
                if pref and build == pref:
                    # 命中已知可用 build：直接采用（最稳，且不会选到会崩的新版）
                    return full
                if best is None or build > best[0]:
                    best = (build, full)
            dirnames[:] = []  # 命中目录后不再深入
    return best[1] if best else None


# ---------------------------------------------------------------- A-01 受控下载
def _browsers_bases() -> list[str]:
    env_path = os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or ""
    if env_path:
        return [env_path]
    return [os.path.expanduser("~/.cache/ms-playwright"), "/root/.cache/ms-playwright"]

def _browser_url(build: int) -> str:
    """返回该 build 的下载 URL；未支持的架构抛 ValueError（不猜资产名）。"""
    override = os.environ.get("PW_MCP_BROWSER_URL", "").strip()
    if override:
        return override
    arch = platform.machine().lower()
    if arch in ("aarch64", "arm64"):
        asset = "chromium-linux-arm64.zip"
    elif arch in ("x86_64", "amd64"):
        asset = "chromium-linux.zip"
    else:
        raise ValueError(f"不支持的架构 {arch}：未确认对应的 Chromium 资产名")
    return ("https://playwright.download.prss.microsoft.com/dbazure/download"
            f"/playwright/builds/chromium/{build}/{asset}")

def _browser_url_is_custom() -> bool:
    return bool(os.environ.get("PW_MCP_BROWSER_URL", "").strip())

def _sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

def _download_file(url: str, dst: str) -> bool:
    """分块下载 + Range 续传（严格校验 Content-Range / 长度）+ 最多 3 次重试。"""
    for attempt in range(3):
        try:
            have = os.path.getsize(dst) if os.path.exists(dst) else 0
            req = urllib.request.Request(url)
            if have:
                req.add_header("Range", f"bytes={have}-")
            with urllib.request.urlopen(req, timeout=60) as resp:
                status = getattr(resp, "status", 200)  # file:// 无 status
                total = None
                expected_len = None
                if have and status == 206:
                    crange = resp.headers.get("Content-Range", "").strip()
                    m = re.match(r"^bytes (\d+)-(\d+)/(\d+|\*)$", crange)
                    if not m:
                        log(f"Content-Range 格式不符：{crange!r}，改用整包重下", "WARN")
                        os.remove(dst)
                        continue
                    start, end, tot = int(m.group(1)), int(m.group(2)), m.group(3)
                    if tot == "*":
                        # 无总长度就无法校验完整性：不猜测，直接整包重下
                        log("续传响应未提供总长度（total=*），改为整包重下", "WARN")
                        os.remove(dst)
                        continue
                    if start != have or end < start:
                        log(f"续传范围不符：期望起点 {have}，服务器 {start}-{end}，改用整包重下", "WARN")
                        os.remove(dst)
                        continue
                    total = int(tot)
                    expected_len = end - start + 1
                    mode = "ab"
                elif not have and status == 206:
                    # 初次请求不该是 206；多半是服务器/代理异常
                    log("初次请求收到 206 Partial Content，拒绝并重试", "WARN")
                    if os.path.exists(dst):
                        os.remove(dst)
                    continue
                else:
                    mode = "wb"
                    cl = resp.headers.get("Content-Length", "")
                    if cl.isdigit():
                        total = int(cl)
                received = 0
                with open(dst, mode) as fh:
                    while True:
                        chunk = resp.read(1024 * 1024)
                        if not chunk:
                            break
                        received += len(chunk)
                        fh.write(chunk)
            if expected_len is not None and received != expected_len:
                log(f"本次响应长度不符：期望 {expected_len}，实际 {received}，删除重试", "WARN")
                os.remove(dst)
                continue
            if total is not None:
                size = os.path.getsize(dst)
                if size != total:
                    log(f"下载长度不符：期望 {total}，实际 {size}，删除重试", "WARN")
                    os.remove(dst)
                    continue
            return True
        except urllib.error.HTTPError as exc:
            if exc.code == 416:
                crange = (exc.headers.get("Content-Range") or "").strip()
                m = re.match(r"^bytes \*/(\d+)$", crange)
                size = os.path.getsize(dst) if os.path.exists(dst) else 0
                if m and size == int(m.group(1)):
                    log(f"服务端返回 416，但本地临时文件已是完整长度（{size} B），交给 SHA-256 校验")
                    return True
                log(f"服务端返回 416（本地 {size} B，远端声明：{crange or '未知'}），删除临时文件整包重下", "WARN")
                try:
                    os.remove(dst)
                except OSError:
                    pass
                continue
            log(f"浏览器下载失败（第 {attempt + 1}/3 次）：HTTP {exc.code}", "WARN")
            time.sleep(2 * (attempt + 1))
        except Exception as exc:  # noqa: BLE001
            log(f"浏览器下载失败（第 {attempt + 1}/3 次）：{exc}", "WARN")
            time.sleep(2 * (attempt + 1))
    return False

def _zip_uncompressed_size(zip_path: str) -> int:
    """估算解压后总字节数（各条目 file_size 之和），用于解压前检查磁盘空间。"""
    total = 0
    try:
        with zipfile.ZipFile(zip_path) as zf:
            for info in zf.infolist():
                total += info.file_size
    except (zipfile.BadZipFile, OSError):
        return 0
    return total


def _extract_browser_zip(zip_path: str, base: str, build: int) -> str | None:
    """安全解压到临时目录（按归档元数据恢复权限），校验后原子部署为 chromium-<build>。"""
    tmp = os.path.join(base, f"chromium-{build}.tmp.{os.getpid()}")
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp, exist_ok=True)
    try:
        with zipfile.ZipFile(zip_path) as zf:
            for info in zf.infolist():
                name = info.filename.replace("\\", "/")
                if name.startswith("/") or ".." in name.split("/"):
                    log(f"ZIP 结构校验失败：条目含绝对路径或路径穿越（{info.filename}）", "WARN")
                    return None
            zf.extractall(tmp)
            # zipfile.extractall 不恢复权限：按 ZipInfo.external_attr 还给每个文件。
            # 标记为可执行的文件若 chmod 失败 → 部署失败（不允许静默降级）。
            chmod_failed = []
            for info in zf.infolist():
                name = info.filename.replace("\\", "/")
                mode = (info.external_attr >> 16) & 0o777
                target = os.path.join(tmp, name)
                if not mode or not os.path.isfile(target):
                    continue
                try:
                    os.chmod(target, mode)
                except OSError as exc:
                    if mode & 0o111:
                        chmod_failed.append(f"{name}（{exc}）")
            if chmod_failed:
                log("权限恢复失败（可执行文件）：" + "; ".join(chmod_failed[:5]), "WARN")
                return None
        exe = os.path.join(tmp, "chrome-linux", "chrome")
        if os.path.isfile(exe):
            os.chmod(exe, 0o755)  # 兜底：主可执行文件必须可执行
        if not (os.path.isfile(exe) and os.access(exe, os.X_OK) and os.path.getsize(exe) > 1024 * 1024):
            log(f"ZIP 结构校验失败：解压后未找到可执行的 chrome-linux/chrome（临时目录：{tmp}）", "WARN")
            return None
        # 必需 helper 若存在，必须可执行（真实 1237 包含 crashpad/sandbox/libEGL）
        missing_x = []
        for helper in ("chrome_crashpad_handler", "chrome_sandbox", "libEGL.so", "libGLESv2.so"):
            hp = os.path.join(tmp, "chrome-linux", helper)
            if os.path.isfile(hp) and not os.access(hp, os.X_OK):
                missing_x.append(helper)
        if missing_x:
            log("helper 可执行位缺失：" + ", ".join(missing_x), "WARN")
            return None
        # 说明：浏览器 zip 内部没有版本标识，无法从内容独立验证 build；
        # build 身份由 URL + SHA-256 固定值保证，启动前的坏 build 拦截另作一层兜底。
        log(f"档案解压完成（目标 build={build}）")
        final = os.path.join(base, f"chromium-{build}")
        old = final + f".old.{os.getpid()}"
        if os.path.lexists(final):
            if os.path.isdir(final) and not os.path.islink(final):
                shutil.move(final, old)
            else:
                # 普通文件或符号链接：移动链接/文件本身，避免覆盖到链接目标
                os.replace(final, old)
        try:
            os.replace(tmp, final)
        except Exception:
            if os.path.isdir(old) and not os.path.isdir(final):
                shutil.move(old, final)
            raise
        if os.path.islink(old):
            try:
                os.unlink(old)  # rmtree 不删符号链接本身，会留下 .old 残留
            except OSError:
                pass
        else:
            shutil.rmtree(old, ignore_errors=True)
        log(f"Chromium {build} 已部署到 {final}")
        return os.path.join(final, "chrome-linux", "chrome")
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, zlib.error, OSError) as exc:
        log(f"ZIP 读取/解压失败：{type(exc).__name__}: {exc}（已清理本次下载文件）", "WARN")
        try:
            os.remove(zip_path)
        except OSError:
            pass
        return None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

def download_browser_controlled(build: int) -> str | None:
    """A-01：下载已知可用 build。失败明确返回 None，不回退到上游默认下载。

    内容校验策略：
      · 默认官方 URL：使用内置 PW_MCP_BROWSER_SHA256（作者首次真实下载后记录）。
      · 自定义 URL（PW_MCP_BROWSER_URL）：必须显式提供 PW_MCP_BROWSER_SHA256，否则拒绝。
    并发：对 build 级锁文件加 flock，覆盖下载/校验/解压/部署；锁内先复查是否已被其他进程完成。
    """
    if os.environ.get("PLAYWRIGHT_DOWNLOAD_HOST") and not os.environ.get("PW_MCP_BROWSER_URL"):
        log("检测到 PLAYWRIGHT_DOWNLOAD_HOST：受控下载不使用该变量（它只对 PW_MCP_BROWSER_BUILD=0 的上游安装生效）。"
            "如需更换下载源请用 PW_MCP_BROWSER_URL 并同时提供 PW_MCP_BROWSER_SHA256", "WARN")
    try:
        url = _browser_url(build)
    except ValueError as exc:
        log(str(exc), "WARN")
        return None
    custom = _browser_url_is_custom()
    expected = _expected_sha(build, custom)
    if custom and not expected:
        log("使用了 PW_MCP_BROWSER_URL 自定义下载源，但未设置 PW_MCP_BROWSER_SHA256。"
            "为避免无法验证的内容被当作已知可用 build，已拒绝下载。"
            "离线 ZIP 请先用 sha256sum 计算并与可信来源核对，再通过该变量传入", "WARN")
        return None
    if not expected:
        log(f"当前平台/架构（build={build}）没有内置的 SHA-256 预期值，已拒绝自动下载："
            "无法确认下载内容与已验证的包一致。可显式设置 PW_MCP_BROWSER_SHA256，"
            "或设置 PW_MCP_BROWSER_BUILD=0 回到上游 install-browser 路径", "WARN")
        return None
    bases = [b for b in _browsers_bases() if b]
    if not bases:
        log("没有可用的浏览器缓存目录", "WARN")
        return None
    base = bases[0]
    try:
        os.makedirs(base, exist_ok=True)
    except OSError as exc:
        log(f"无法创建缓存目录 {base}：{exc}", "WARN")
        return None
    lock_path = os.path.join(base, f".chromium-{build}.lock")
    lockf = None
    try:
        if fcntl is None:
            log("当前平台不支持 flock，无法避免并发下载竞争；已拒绝自动下载（可手动准备浏览器或用 PW_MCP_BROWSER_BUILD=0 走上游安装）", "WARN")
            return None
        try:
            lockf = open(lock_path, "a+")
            fcntl.flock(lockf, fcntl.LOCK_EX)
        except OSError as exc:
            log(f"下载锁不可用（{exc}）；为避免并发损坏，已拒绝自动下载", "WARN")
            return None
        # 锁内复查：其他进程可能已经完成
        final_exe = os.path.join(base, f"chromium-{build}", "chrome-linux", "chrome")
        if os.path.exists(final_exe) and not _is_valid_chrome_candidate(final_exe, build):
            log(f"锁内发现无效的缓存目录（{final_exe} 不是可复用候选），继续下载", "WARN")
        if _is_valid_chrome_candidate(final_exe, build):
            log("检测到其他进程已完成下载，直接复用", "WARN")
            return final_exe
        # 下载文件按 URL 派生，避免不同下载源的部分文件被拼接
        url_tag = hashlib.sha256(url.encode()).hexdigest()[:8]
        zip_path = os.path.join(base, f".chromium-{build}.{url_tag}.part.zip")
        log(f"未找到可用 Chromium，开始受控下载 build={build}：{url}")
        if not _download_file(url, zip_path):
            log("下载失败：三次重试均未完成（已下载的部分文件按 URL 保留，可用于下次续传）", "WARN")
            return None
        actual = _sha256_of(zip_path)
        if expected:
            if actual != expected:
                log(f"哈希不符：期望 {expected}，实际 {actual}（已删除下载文件）", "WARN")
                try:
                    os.remove(zip_path)
                except OSError:
                    pass
                return None
            log(f"SHA-256 校验通过：{actual}")
        else:
            log(f"SHA-256（当前组合无内置预期值，仅记录）：{actual}", "WARN")
        need = _zip_uncompressed_size(zip_path)
        try:
            free = shutil.disk_usage(base).free
        except OSError:
            free = 0
        if need and free and free < int(need * 1.1):
            log(f"磁盘空间不足：解压需约 {need // (1024 * 1024)} MiB，当前可用 {free // (1024 * 1024)} MiB。"
                f"已保留校验通过的下载包（{zip_path}）：释放空间后重启即可直接复用，无需重新下载", "WARN")
            return None
        exe = _extract_browser_zip(zip_path, base, build)
        try:
            os.remove(zip_path)
        except OSError:
            pass
        return exe
    finally:
        if lockf is not None:
            try:
                if fcntl is not None:
                    fcntl.flock(lockf, fcntl.LOCK_UN)
                lockf.close()
            except OSError:
                pass

def download_chrome(node: str, cli: str) -> str | None:
    if os.environ.get("PW_MCP_AUTO_DOWNLOAD", "1") == "0":
        return None
    # A-01：优先受控下载已知可用 build；失败即明确失败，不回退到上游默认下载
    if BROWSER_BUILD:
        got = download_browser_controlled(BROWSER_BUILD)
        if got:
            return got
        die(
            f"Chromium 自动准备失败（受控下载 build={BROWSER_BUILD}）",
            "请手动准备兼容浏览器，或设置 PLAYWRIGHT_CHROME_BIN 指向 chromium-1237；"
            "也可用 PW_MCP_BROWSER_URL 指定可访问的下载地址。详见 docs/TROUBLESHOOTING.md 问题 13",
        )
    log("未找到 Chromium，开始自动下载（上游默认版本，体积取决于上游版本与架构）……")
    env = {}
    host = os.environ.get("PLAYWRIGHT_DOWNLOAD_HOST")
    if host:
        env["PLAYWRIGHT_DOWNLOAD_HOST"] = host
    try:
        # install-browser 才是 @playwright/mcp 0.0.86 的浏览器安装入口
        proc = run([node, cli, "install-browser", "chromium"], timeout=1800, env=env)
        tail = (proc.stdout or "")[-800:]
        if proc.returncode != 0:
            log(f"Chromium 下载失败（exit={proc.returncode}）：{tail}", "WARN")
            return None
        log("Chromium 下载完成")
    except Exception as exc:  # noqa: BLE001
        log(f"Chromium 下载异常：{exc}", "WARN")
        return None
    return find_chrome()

# ---------------------------------------------------------------- 主流程

def main() -> None:
    log(f"自举启动（插件目录：{HERE}）")

    node = find_node()
    if not node:
        die(
            "未找到 node（需要 Node.js ≥ 20）",
            "请在 proot/终端安装：apt install -y nodejs npm（或用 NODE_BIN / NPM_BIN 环境变量指定路径）",
        )
    log(f"node = {node}")
    npm_bin = find_npm(node)
    log(f"npm = {npm_bin or '未找到（依赖安装/全局探测将跳过）'}")

    cli, source = find_mcp_cli(node, npm_bin)
    if not cli:
        cli = install_mcp(node, npm_bin)
        if cli:
            source = "自动安装（本地/全局）"
        if not cli:
            # 保底（外审#2）：校准失败时，若本地仍有可用 cli.js 则降级使用并明确告警
            fallback = os.path.join(HERE, "node_modules", MCP_PKG, "cli.js")
            if os.path.isfile(fallback):
                log(f"校准安装失败，回退使用现有本地版本（{_pkg_version(fallback) or '未知'}），与期望 {MCP_VER} 不一致，可能有兼容风险", "WARN")
                cli, source = fallback, "本地（版本不符·保底）"
            else:
                die(
                    f"未找到且无法自动安装 {MCP_PKG}@{MCP_VER}",
                    f"手动安装：npm i -g {MCP_PKG}@{MCP_VER} --registry https://registry.npmjs.org（alpha 依赖需官方源，国内镜像可能报 ETARGET）；"
                    "或设置 PW_MCP_AUTO_INSTALL=0 禁用自动安装后自行准备",
                )
    log(f"MCP CLI = {cli}（来源：{source}）")

    chrome = find_chrome()
    downloaded_build = 0
    if chrome:
        build = _chrome_build(chrome)
        log(f"Chromium = {chrome}（build={build or '未知'}）")
        if build and build < MIN_CHROMIUM_BUILD:
            log(
                f"本机 Chromium build={build} 低于期望下限 {MIN_CHROMIUM_BUILD}；"
                "跨 build 实测通常兼容，可先观察"
                "（若启动异常，优先换用已知可用的 1237，见 docs/TROUBLESHOOTING.md 问题 13）",
                "WARN",
            )
    else:
        chrome = download_chrome(node, cli)
        downloaded_build = _chrome_build(chrome) if chrome else 0
        if not chrome:
            die(
                "未找到且无法自动下载 Chromium",
                "可手动执行：node <MCP cli.js> install-browser chromium；"
                "或设置 PLAYWRIGHT_CHROME_BIN 指向已有的 chrome 可执行文件"
                "（注意：proot 下新版 Chromium 会 SIGTRAP，推荐 chromium-1237，"
                "见 docs/TROUBLESHOOTING.md 问题 13）",
            )

    # 已知坏 build 拦截（外审#1）：proot 下 rev>=1246 启动即 SIGTRAP，拒绝静默启动
    final_build = _chrome_build(chrome) if chrome else 0
    if not final_build and chrome and os.environ.get("PLAYWRIGHT_CHROME_BIN"):
        # 路径无法解析 build（重命名/符号链接/自定义目录）：尽力校验并告警（外审v2#1）
        try:
            _proc = run([chrome, "--version"], timeout=30)
            _vtxt = (_proc.stdout or "").strip()[:120]
        except Exception:  # noqa: BLE001
            _vtxt = ""
        log(
            f"无法从路径解析 Chromium build；chrome --version = {_vtxt or '未知'}。"
            "若该浏览器为 CFT 154.x（rev>=1246），proot 下可能 SIGTRAP；建议改设 PLAYWRIGHT_CHROME_BIN 指向 chromium-1237！",
            "WARN",
        )
    if final_build and final_build >= KNOWN_BAD_BUILD_MIN and final_build != KNOWN_GOOD_BUILD:
        die(
            f"检测到 Chromium build={final_build}（proot 下 rev>={KNOWN_BAD_BUILD_MIN} 启动即 SIGTRAP），已拒绝启动",
            f"请安装已知可用的 chromium-{KNOWN_GOOD_BUILD}，或设置 PLAYWRIGHT_CHROME_BIN 指向兼容浏览器；"
            "详见 docs/TROUBLESHOOTING.md 问题 13",
        )
    if downloaded_build and PREFERRED_BUILD and downloaded_build != PREFERRED_BUILD:
        log(
            f"注意：自动下载得到的是 build={downloaded_build}（本机没有已知可用的 "
            f"{PREFERRED_BUILD}）；若出现「启动即崩 / SIGTRAP」，见 "
            "docs/TROUBLESHOOTING.md 问题 13（回退 chromium-1237）",
            "WARN",
        )

    args = [node, cli, "--headless", "--no-sandbox", "--executable-path", chrome]
    try:
        extra = shlex.split(os.environ.get("PW_MCP_EXTRA_ARGS", ""))
    except ValueError as _e:
        log(f"PW_MCP_EXTRA_ARGS 解析失败（{_e}），已忽略", "WARN")
        extra = []
    args += extra
    args += sys.argv[1:]

    log("启动 MCP server：" + " ".join(args[:3]) + " ...")
    try:
        os.execv(node, args)
    except OSError as exc:
        die(f"exec 启动失败：{exc}", "请确认 node 可执行且 cli.js 路径正确")


if __name__ == "__main__":
    main()
