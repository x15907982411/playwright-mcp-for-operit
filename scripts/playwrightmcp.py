#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Playwright MCP for Operit —— 自举转发器 (v1.1.1)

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
       ③ 都没有 → 自动下载（node cli.js install-browser chromium）
  4. exec 到 node cli.js --headless --no-sandbox --executable-path <chrome>

环境变量（均可选）：
  NODE_BIN                 指定 node 可执行文件
  PLAYWRIGHT_CHROME_BIN    指定 Chromium 可执行文件
  PW_MCP_VER               MCP 版本，默认 0.0.86
  PW_MCP_MIN_BUILD         期望的 chromium build 下限，默认 1237（低于此值仅告警不报错）
  PW_MCP_PREFERRED_BUILD   多个 build 并存时优先选用，默认 1237；设 0 关闭偏好
                           （proot 下 rev1246+ 启动即 SIGTRAP，见 docs/TROUBLESHOOTING.md 问题 13）
  PW_MCP_KNOWN_BAD_MIN     已知坏 build 下限，默认 1246（选中 build >= 此值且 != 1237 时拒绝启动）
  PW_MCP_AUTO_INSTALL      0 = 不自动安装 MCP 包
  PW_MCP_AUTO_DOWNLOAD     0 = 不自动下载 Chromium
  PW_MCP_LOG_MAX           日志轮转阈值（字节），默认 1048576（1MB），超限转 bootstrap.log.1
  PLAYWRIGHT_BROWSERS_PATH 显式设置时只搜该目录，不回退默认路径（Playwright 标准变量）
  PLAYWRIGHT_DOWNLOAD_HOST 浏览器下载源（Playwright 标准变量；国内可换镜像）
  PW_MCP_NPM_REGISTRY      指定 npm registry（例如国内镜像）
  PW_MCP_EXTRA_ARGS        追加给 MCP server 的参数，空格分隔

诊断日志全部输出到 stderr（Operit 日志可见），且同步落盘到插件目录下的
bootstrap.log，便于用户事后排查。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import shlex
import time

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


def find_mcp_cli(node: str) -> tuple[str | None, str]:
    """返回 (cli.js 路径, 来源描述)。检查顺序：插件内 → 全局。
    仅接受版本与 MCP_VER 一致的候选（外审#2：本地旧版/版本不符不再盲用）。
    （注：node 参数当前未使用，保留以兼容既有调用签名/未来扩展。）"""
    local = os.path.join(HERE, "node_modules", MCP_PKG, "cli.js")
    if os.path.isfile(local) and _cli_usable(local):
        v = _pkg_version(local)
        if v == MCP_VER:
            return local, "插件本地 node_modules"
        log(f"本地 {MCP_PKG} 版本={v or '未知'}，与期望 {MCP_VER} 不符，将尝试校准安装", "WARN")

    roots: list[str] = []
    try:
        proc = run(["npm", "root", "-g"], timeout=30)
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


def install_mcp(node: str) -> str | None:
    """自动安装 MCP 包（本地优先）。返回安装后的 cli.js 路径或 None。"""
    if os.environ.get("PW_MCP_AUTO_INSTALL", "1") == "0":
        return None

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
        proc = run(["npm", "install", "--no-audit", "--no-fund", *npm_registry_args(), spec], timeout=900, cwd=HERE)  # #3 显式 cwd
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
        proc = run(["npm", "install", "-g", "--no-audit", "--no-fund", *npm_registry_args(), spec], timeout=900)
        if proc.returncode == 0:
            cli, src = find_mcp_cli(node)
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
                try:
                    if os.path.getsize(full) <= 1024 * 1024:  # 过滤残缺/空文件
                        continue
                    # 没有执行权限的 chrome 选了也起不来（缓存里的残缺/降权文件）
                    if not os.access(full, os.X_OK):
                        continue
                except OSError:
                    continue
                build = _chrome_build(full)
                if pref and build == pref:
                    # 命中已知可用 build：直接采用（最稳，且不会选到会崩的新版）
                    return full
                if best is None or build > best[0]:
                    best = (build, full)
            dirnames[:] = []  # 命中目录后不再深入
    return best[1] if best else None


def download_chrome(node: str, cli: str) -> str | None:
    if os.environ.get("PW_MCP_AUTO_DOWNLOAD", "1") == "0":
        return None
    log("未找到 Chromium，开始自动下载（约 150MB，首次可能耗时数分钟）……")
    env = {}
    host = os.environ.get("PLAYWRIGHT_DOWNLOAD_HOST")
    if host:
        env["PLAYWRIGHT_DOWNLOAD_HOST"] = host
    try:
        # install-browser 才是 @playwright/mcp 0.0.86 的浏览器安装入口
        # （cli.js 内部再映射为下游的 install）；直接传 "install chromium"
        # 会被顶层解析器拒绝：too many arguments. Expected 0 arguments but got 2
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
            "请在 proot/终端安装：apt install -y nodejs npm（或使用 NODE_BIN 环境变量指定路径）",
        )
    log(f"node = {node}")

    cli, source = find_mcp_cli(node)
    if not cli:
        cli = install_mcp(node)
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
