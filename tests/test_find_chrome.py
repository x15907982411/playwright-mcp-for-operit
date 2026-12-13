#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scripts/playwrightmcp.py 的 find_chrome() 边界单元测试。

只依赖标准库（unittest / importlib / tempfile），可直接：
    python -m unittest discover -s tests -v

覆盖 4 种情形：
  1. 默认（PW_MCP_PREFERRED_BUILD 未设）      → 优先 1237
  2. PW_MCP_PREFERRED_BUILD=0                 → 关闭偏好，退回「选最大 build」
  3. PW_MCP_PREFERRED_BUILD=9999（本机没有）   → 优雅回落「选最大 build」
  4. PW_MCP_PREFERRED_BUILD=abc（非法值）      → 告警并回退默认 1237

说明：断言只比较 chromium-<build> 目录名（不比较绝对路径），
这样即使本机 ~/.cache/ms-playwright 里已有真实 build，断言依然成立。
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FORWARDER = os.path.join(REPO_ROOT, "scripts", "playwrightmcp.py")

# 与转发器 import 期可能读取的键保持同步；未备份的键会污染进程环境。
# 注：HOME 也在受管键内 —— setUp 会将其清空；若将来新增依赖 HOME 的用例，
#     请在 _find_chrome(HOME=...) 里显式传入（当前用例经 PLAYWRIGHT_BROWSERS_PATH 绕过）。
ENV_KEYS = ("PW_MCP_PREFERRED_BUILD", "PW_MCP_MIN_BUILD", "PW_MCP_KNOWN_BAD_MIN", "PW_MCP_LOG_MAX",
            "PW_MCP_AUTO_DOWNLOAD", "PW_MCP_AUTO_INSTALL",
            "PW_MCP_EXTRA_ARGS", "PW_MCP_NPM_REGISTRY", "PW_MCP_VER",
            "PW_MCP_BROWSER_BUILD", "PW_MCP_BROWSER_URL", "PW_MCP_BROWSER_SHA256",
            "NODE_BIN", "NPM_BIN", "PLAYWRIGHT_BROWSERS_PATH", "PLAYWRIGHT_CHROME_BIN",
            "PLAYWRIGHT_DOWNLOAD_HOST", "HOME")


def load_forwarder():
    """每次重新加载模块（环境变量在 import 时求值，必须 per-case 加载）。"""
    spec = importlib.util.spec_from_file_location("fwd_under_test", FORWARDER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def build_name(path: str) -> str:
    """从 .../chromium-1237/chrome-linux/chrome 取出 chromium-1237。"""
    if not path:
        return ""
    return os.path.basename(os.path.dirname(os.path.dirname(path)))


class FindChromeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="pw-mcp-test-")
        for build in (1237, 1246, 1300):
            directory = os.path.join(cls.tmp, f"chromium-{build}", "chrome-linux")
            os.makedirs(directory, exist_ok=True)
            # 转发器会过滤 <=1MB 的残缺文件，所以造 2MB 假的 chrome
            fake = os.path.join(directory, "chrome")
            with open(fake, "wb") as fh:
                fh.write(b"\0" * (2 * 1024 * 1024))
            # 转发器会跳过没有执行位的候选，测试夹具必须跟真实环境一致
            os.chmod(fake, 0o755)
        cls.backup = {k: os.environ.get(k) for k in ENV_KEYS}
        # 环境基线统一由 setUp 逐 case 设置（此处不再重复设置）

    @classmethod
    def tearDownClass(cls):
        for key, value in cls.backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        """每个 case 从干净基线开始：清掉全部受管键（含外部环境残留）。"""
        for key in ENV_KEYS:
            os.environ.pop(key, None)
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = self.tmp

    def _find_chrome(self, **env):
        for key, value in env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = str(value)
        return load_forwarder().find_chrome()

    def test_default_prefers_1237(self):
        """默认应优先已知可用 build 1237（即使本机还有 1246/1300）。"""
        got = self._find_chrome(PW_MCP_PREFERRED_BUILD=None)
        self.assertEqual(build_name(got), "chromium-1237", f"got={got}")

    def test_preferred_zero_falls_back_to_highest(self):
        """设 0 关闭偏好 → 回到「选最大 build」。"""
        got = self._find_chrome(PW_MCP_PREFERRED_BUILD=0)
        self.assertEqual(build_name(got), "chromium-1300", f"got={got}")

    def test_preferred_absent_build_falls_back(self):
        """偏好 build 本机不存在 → 优雅回落到「选最大」。"""
        got = self._find_chrome(PW_MCP_PREFERRED_BUILD=9999)
        self.assertEqual(build_name(got), "chromium-1300", f"got={got}")

    def test_preferred_invalid_falls_back_to_default(self):
        """非法值 → _int_env 告警并回退默认 1237。"""
        got = self._find_chrome(PW_MCP_PREFERRED_BUILD="abc")
        self.assertEqual(build_name(got), "chromium-1237", f"got={got}")

    def test_chrome_build_resolves_symlink(self):
        """符号链接 chromium-1237 -> chromium-1300 时必须报 1300，不能被目录名骗过。"""
        link_root = tempfile.mkdtemp(prefix="pw-mcp-link-")
        self.addCleanup(shutil.rmtree, link_root, True)
        d = os.path.join(link_root, "chromium-1237", "chrome-linux")
        os.makedirs(d, exist_ok=True)
        real = os.path.join(self.tmp, "chromium-1300", "chrome-linux", "chrome")
        link = os.path.join(d, "chrome")
        os.symlink(real, link)
        mod = load_forwarder()
        self.assertEqual(mod._chrome_build(link), 1300, "应解析真实路径后再取 build")

    def test_non_executable_chrome_is_skipped(self):
        """缓存里的 chrome 没有执行位 → 应被跳过，不选它。"""
        target = os.path.join(self.tmp, "chromium-1237", "chrome-linux", "chrome")
        os.chmod(target, 0o644)
        self.addCleanup(os.chmod, target, 0o755)
        got = self._find_chrome(PW_MCP_PREFERRED_BUILD=None)
        self.assertNotEqual(build_name(got), "chromium-1237", f"不可执行的 1237 不应入选，got={got}")

    def test_bad_build_threshold_detected(self):
        """坏 build（>= KNOWN_BAD_BUILD_MIN）能被 _chrome_build 正确识别。"""
        mod = load_forwarder()
        p = os.path.join(self.tmp, "chromium-1300", "chrome-linux", "chrome")
        self.assertEqual(mod._chrome_build(p), 1300)
        self.assertGreaterEqual(1300, mod.KNOWN_BAD_BUILD_MIN)


class ChromiumHeadlessShellTest(unittest.TestCase):
    """2026-12-06 外审 R1：chromium_headless_shell-<build> 必须能解析出 build。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="pw-mcp-hs-")
        for build in (1237, 1246):
            directory = os.path.join(cls.tmp, f"chromium_headless_shell-{build}",
                                     "chrome-headless-shell-linux64")
            os.makedirs(directory, exist_ok=True)
            fake = os.path.join(directory, "chrome-headless-shell")
            with open(fake, "wb") as fh:
                fh.write(b"\0" * (2 * 1024 * 1024))
            os.chmod(fake, 0o755)
        cls.backup = {k: os.environ.get(k) for k in ENV_KEYS}

    @classmethod
    def tearDownClass(cls):
        for key, value in cls.backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        for key in ENV_KEYS:
            os.environ.pop(key, None)
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = self.tmp

    def _path(self, build: int) -> str:
        return os.path.join(self.tmp, f"chromium_headless_shell-{build}",
                            "chrome-headless-shell-linux64", "chrome-headless-shell")

    def test_build_parsed_1237(self):
        self.assertEqual(load_forwarder()._chrome_build(self._path(1237)), 1237)

    def test_bad_build_gate_detects_1246(self):
        mod = load_forwarder()
        build = mod._chrome_build(self._path(1246))
        self.assertEqual(build, 1246)
        self.assertGreaterEqual(build, mod.KNOWN_BAD_BUILD_MIN)
        self.assertNotEqual(build, mod.KNOWN_GOOD_BUILD)

    def test_env_bin_headless_shell_is_checked(self):
        mod = load_forwarder()
        p = self._path(1246)
        os.environ["PLAYWRIGHT_CHROME_BIN"] = p
        got = mod.find_chrome()
        self.assertEqual(got, p)
        self.assertGreaterEqual(mod._chrome_build(got), mod.KNOWN_BAD_BUILD_MIN)

    def test_nested_chromium_dirs_match_shell_semantics(self):
        """外层 chromium-1237、内层 headless_shell-1246：必须取内层 1246（与 Shell sed 贪婪一致）。"""
        root = tempfile.mkdtemp(prefix="pw-mcp-nested-")
        self.addCleanup(shutil.rmtree, root, True)
        d = os.path.join(root, "chromium-1237", "outer",
                         "chromium_headless_shell-1246", "chrome-headless-shell-linux64")
        os.makedirs(d, exist_ok=True)
        f = os.path.join(d, "chrome-headless-shell")
        with open(f, "wb") as fh:
            fh.write(b"\0" * (2 * 1024 * 1024))
        os.chmod(f, 0o755)
        self.assertEqual(load_forwarder()._chrome_build(f), 1246)

    def test_windows_style_path_normalized(self):
        """Windows 风格反斜杠路径也要能解析（单反斜杠归一化，别退回双反斜杠）。"""
        self.assertEqual(
            load_forwarder()._chrome_build(r"C:\cache\chromium-1237\chrome-linux\chrome"),
            1237,
        )

    def test_symlink_to_headless_shell_resolves_build(self):
        link_root = tempfile.mkdtemp(prefix="pw-mcp-hs-link-")
        self.addCleanup(shutil.rmtree, link_root, True)
        d = os.path.join(link_root, "chromium-1237", "chrome-linux")
        os.makedirs(d, exist_ok=True)
        link = os.path.join(d, "chrome")
        os.symlink(self._path(1246), link)
        self.assertEqual(load_forwarder()._chrome_build(link), 1246)


if __name__ == "__main__":
    unittest.main(verbosity=2)