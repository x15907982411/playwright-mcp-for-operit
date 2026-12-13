#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""A-01 受控下载链的离线单测：HTTP Range/短响应、file://、ZIP 穿越、坏 ZIP、权限恢复。

不依赖公网；CI 可直接跑（unittest discover 会自动发现）。
"""
from __future__ import annotations

import hashlib
import http.server
import importlib.util
import io
import os
import shutil
import socket
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FORWARDER = os.path.join(REPO_ROOT, "scripts", "playwrightmcp.py")

PAYLOAD = bytes(range(256)) * 64  # 16 KiB


def load_forwarder(env: dict):
    for key in ("PLAYWRIGHT_BROWSERS_PATH", "PW_MCP_BROWSER_URL", "PW_MCP_BROWSER_SHA256",
                "PW_MCP_BROWSER_BUILD"):
        os.environ.pop(key, None)
    os.environ.update(env)
    spec = importlib.util.spec_from_file_location("fwd_dl_under_test", FORWARDER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class _Handler(http.server.BaseHTTPRequestHandler):
    mode = "full"  # full | range | early206 | short

    def log_message(self, *args):
        pass

    def do_GET(self):
        rng = self.headers.get("Range")
        if self.mode == "early206" and not rng:
            self.send_response(206)
            self.send_header("Content-Range", f"bytes 0-{len(PAYLOAD) - 1}/{len(PAYLOAD)}")
            self.send_header("Content-Length", str(len(PAYLOAD)))
            self.end_headers()
            self.wfile.write(PAYLOAD)
            return
        if self.mode == "h416":
            if rng:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(PAYLOAD)}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(PAYLOAD)))
            self.end_headers()
            self.wfile.write(PAYLOAD)
            return
        if self.mode == "star":
            # 总长度未知（*），且响应体故意不足
            start = int(rng.split("=")[1].split("-")[0]) if rng else 0
            body = PAYLOAD[start:]
            body = body[: max(0, len(body) // 2)]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(PAYLOAD) - 1}/*")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.mode == "short":
            # 无论有没有 Range 都少发一半，模拟服务器/代理截断
            start = int(rng.split("=")[1].split("-")[0]) if rng else 0
            body = PAYLOAD[start:]
            body = body[: max(0, len(body) // 2)]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(PAYLOAD) - 1}/{len(PAYLOAD)}")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.mode == "ignore_range":
            # 完全忽略 Range，始终返回 200 全量
            self.send_response(200)
            self.send_header("Content-Length", str(len(PAYLOAD)))
            self.end_headers()
            self.wfile.write(PAYLOAD)
            return
        if rng and self.mode == "range":
            start = int(rng.split("=")[1].split("-")[0])
            body = PAYLOAD[start:]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(PAYLOAD) - 1}/{len(PAYLOAD)}")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(PAYLOAD)))
        self.end_headers()
        self.wfile.write(PAYLOAD)


class DownloaderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pw-dl-test-")
        _Handler.mode = "full"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_full_download(self):
        _Handler.mode = "full"
        url = f"http://127.0.0.1:{self.port}/chromium-linux-arm64.zip"
        dst = os.path.join(self.tmp, "a.part.zip")
        mod = load_forwarder({})
        self.assertTrue(mod._download_file(url, dst))
        self.assertEqual(Path(dst).read_bytes(), PAYLOAD)

    def test_resume_range_ok(self):
        _Handler.mode = "range"
        url = f"http://127.0.0.1:{self.port}/x.zip"
        dst = os.path.join(self.tmp, "r.part.zip")
        Path(dst).write_bytes(PAYLOAD[:5000])
        mod = load_forwarder({})
        self.assertTrue(mod._download_file(url, dst))
        self.assertEqual(Path(dst).read_bytes(), PAYLOAD)

    def test_short_response_rejected(self):
        _Handler.mode = "short"
        url = f"http://127.0.0.1:{self.port}/x.zip"
        dst = os.path.join(self.tmp, "s.part.zip")
        Path(dst).write_bytes(PAYLOAD[:5000])
        mod = load_forwarder({})
        with mock.patch.object(mod.time, "sleep", lambda *_: None):
            self.assertFalse(mod._download_file(url, dst))

    def test_unexpected_initial_206_rejected(self):
        _Handler.mode = "early206"
        url = f"http://127.0.0.1:{self.port}/x.zip"
        dst = os.path.join(self.tmp, "e.part.zip")
        mod = load_forwarder({})
        with mock.patch.object(mod.time, "sleep", lambda *_: None):
            self.assertFalse(mod._download_file(url, dst))

    def test_416_complete_local_returns_true(self):
        _Handler.mode = "h416"
        url = f"http://127.0.0.1:{self.port}/x.zip"
        dst = os.path.join(self.tmp, "c416.part.zip")
        Path(dst).write_bytes(PAYLOAD)
        mod = load_forwarder({})
        self.assertTrue(mod._download_file(url, dst))
        self.assertEqual(Path(dst).read_bytes(), PAYLOAD)

    def test_416_partial_local_redownloads(self):
        _Handler.mode = "h416"
        url = f"http://127.0.0.1:{self.port}/x.zip"
        dst = os.path.join(self.tmp, "p416.part.zip")
        Path(dst).write_bytes(PAYLOAD[:5000])
        mod = load_forwarder({})
        self.assertTrue(mod._download_file(url, dst))
        self.assertEqual(Path(dst).read_bytes(), PAYLOAD)

    def test_total_star_rejected(self):
        _Handler.mode = "star"
        url = f"http://127.0.0.1:{self.port}/x.zip"
        dst = os.path.join(self.tmp, "star.part.zip")
        Path(dst).write_bytes(PAYLOAD[:5000])
        mod = load_forwarder({})
        with mock.patch.object(mod.time, "sleep", lambda *_: None):
            self.assertFalse(mod._download_file(url, dst))

    def test_server_ignores_range(self):
        _Handler.mode = "ignore_range"
        url = f"http://127.0.0.1:{self.port}/x.zip"
        dst = os.path.join(self.tmp, "ign.part.zip")
        Path(dst).write_bytes(PAYLOAD[:5000])
        mod = load_forwarder({})
        self.assertTrue(mod._download_file(url, dst))
        self.assertEqual(Path(dst).read_bytes(), PAYLOAD)

    def test_file_url_download(self):
        src = os.path.join(self.tmp, "src.bin")
        Path(src).write_bytes(PAYLOAD)
        dst = os.path.join(self.tmp, "f.part.zip")
        mod = load_forwarder({})
        self.assertTrue(mod._download_file("file://" + src, dst))
        self.assertEqual(Path(dst).read_bytes(), PAYLOAD)

    def _make_browser_zip(self, path: str, modes=None):
        modes = modes or {}
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, data in (
                ("chrome-linux/chrome", b"\0" * (2 * 1024 * 1024)),
                ("chrome-linux/chrome_crashpad_handler", b"\0" * 2048),
                ("chrome-linux/libEGL.so", b"\0" * 2048),
            ):
                zi = zipfile.ZipInfo(name)
                zi.external_attr = (modes.get(name, 0o755) << 16)
                zf.writestr(zi, data)

    def test_extract_restores_modes(self):
        zpath = os.path.join(self.tmp, "b.zip")
        self._make_browser_zip(zpath, {"chrome-linux/chrome_crashpad_handler": 0o750})
        base = os.path.join(self.tmp, "cache")
        os.makedirs(base)
        mod = load_forwarder({})
        exe = mod._extract_browser_zip(zpath, base, 1237)
        self.assertTrue(exe and os.access(exe, os.X_OK))
        helper = os.path.join(base, "chromium-1237", "chrome-linux", "chrome_crashpad_handler")
        self.assertEqual(os.stat(helper).st_mode & 0o777, 0o750)
        self.assertTrue(os.access(helper, os.X_OK))

    def test_zip_slip_rejected(self):
        zpath = os.path.join(self.tmp, "evil.zip")
        with zipfile.ZipFile(zpath, "w") as zf:
            zf.writestr("../escape.txt", b"x")
        base = os.path.join(self.tmp, "cache2")
        os.makedirs(base)
        mod = load_forwarder({})
        self.assertIsNone(mod._extract_browser_zip(zpath, base, 1237))

    def test_bad_zip_cleans_part(self):
        zpath = os.path.join(self.tmp, "bad.zip")
        Path(zpath).write_bytes(os.urandom(4096))
        base = os.path.join(self.tmp, "cache3")
        os.makedirs(base)
        mod = load_forwarder({})
        self.assertIsNone(mod._extract_browser_zip(zpath, base, 1237))
        self.assertFalse(os.path.exists(zpath))

    def test_custom_url_requires_sha(self):
        src = os.path.join(self.tmp, "src.zip")
        self._make_browser_zip(src)
        base = os.path.join(self.tmp, "cache4")
        mod = load_forwarder({"PLAYWRIGHT_BROWSERS_PATH": base,
                              "PW_MCP_BROWSER_URL": "file://" + src})
        self.assertIsNone(mod.download_browser_controlled(1237))

    def test_corrupt_lock_cache_not_reused(self):
        """锁内复查不能把 9 字节的可执行残文件当完成品复用（R5-01）。"""
        base = os.path.join(self.tmp, "cache6")
        os.makedirs(os.path.join(base, "chromium-1237", "chrome-linux"))
        bad = os.path.join(base, "chromium-1237", "chrome-linux", "chrome")
        Path(bad).write_bytes(b"x" * 9)
        os.chmod(bad, 0o755)
        src = os.path.join(self.tmp, "src6.zip")
        self._make_browser_zip(src)
        mod = load_forwarder({"PLAYWRIGHT_BROWSERS_PATH": base,
                              "PW_MCP_BROWSER_URL": "file://" + src,
                              "PW_MCP_BROWSER_SHA256": sha(Path(src).read_bytes())})
        exe = mod.download_browser_controlled(1237)
        self.assertTrue(exe and os.access(exe, os.X_OK))
        self.assertGreater(os.path.getsize(exe), 1024 * 1024)
        self.assertEqual(exe, bad)  # 部署到同一位置，但内容已替换

    def test_valid_cache_reused(self):
        """已达标的缓存应被锁内复查直接复用（不重复下载）。"""
        base = os.path.join(self.tmp, "cache7")
        src = os.path.join(self.tmp, "src7.zip")
        self._make_browser_zip(src)
        mod = load_forwarder({"PLAYWRIGHT_BROWSERS_PATH": base,
                              "PW_MCP_BROWSER_URL": "file://" + src,
                              "PW_MCP_BROWSER_SHA256": sha(Path(src).read_bytes())})
        first = mod.download_browser_controlled(1237)
        self.assertTrue(first)
        # 第二次：URL 指向不存在的源也应成功（走锁内复用）
        mod2 = load_forwarder({"PLAYWRIGHT_BROWSERS_PATH": base,
                               "PW_MCP_BROWSER_URL": "file:///nonexistent.zip",
                               "PW_MCP_BROWSER_SHA256": "0" * 64})
        self.assertEqual(mod2.download_browser_controlled(1237), first)

    def test_zip_uncompressed_size(self):
        src = os.path.join(self.tmp, "size.zip")
        self._make_browser_zip(src)
        mod = load_forwarder({})
        self.assertEqual(mod._zip_uncompressed_size(src), 2 * 1024 * 1024 + 2048 + 2048)

    def test_target_path_is_regular_file(self):
        """base/chromium-1237 是普通文件时也要能恢复（R6-02）。"""
        base = os.path.join(self.tmp, "cache8")
        os.makedirs(base)
        Path(os.path.join(base, "chromium-1237")).write_bytes(b"not a dir")
        src = os.path.join(self.tmp, "src8.zip")
        self._make_browser_zip(src)
        mod = load_forwarder({"PLAYWRIGHT_BROWSERS_PATH": base,
                              "PW_MCP_BROWSER_URL": "file://" + src,
                              "PW_MCP_BROWSER_SHA256": sha(Path(src).read_bytes())})
        exe = mod.download_browser_controlled(1237)
        self.assertTrue(exe and os.access(exe, os.X_OK))
        self.assertTrue(os.path.isdir(os.path.join(base, "chromium-1237")))

    def test_symlink_target_replaced_no_old_residue(self):
        """目标为符号链接：只替换链接本身，外部目标不动，且不留 .old 残留（R7-02）。"""
        base = os.path.join(self.tmp, "cache9")
        external = os.path.join(self.tmp, "external-chromium")
        os.makedirs(os.path.join(external, "chrome-linux"))
        Path(os.path.join(external, "keep.txt")).write_text("keep", encoding="utf-8")
        os.makedirs(base)
        os.symlink(external, os.path.join(base, "chromium-1237"))
        src = os.path.join(self.tmp, "src9.zip")
        self._make_browser_zip(src)
        mod = load_forwarder({"PLAYWRIGHT_BROWSERS_PATH": base,
                              "PW_MCP_BROWSER_URL": "file://" + src,
                              "PW_MCP_BROWSER_SHA256": sha(Path(src).read_bytes())})
        exe = mod.download_browser_controlled(1237)
        self.assertTrue(exe and os.access(exe, os.X_OK))
        self.assertTrue(Path(os.path.join(external, "keep.txt")).exists())
        self.assertEqual([n for n in os.listdir(base) if n.startswith("chromium-1237.old")], [])

    def test_custom_url_with_sha_deploys(self):
        src = os.path.join(self.tmp, "src.zip")
        self._make_browser_zip(src)
        base = os.path.join(self.tmp, "cache5")
        mod = load_forwarder({"PLAYWRIGHT_BROWSERS_PATH": base,
                              "PW_MCP_BROWSER_URL": "file://" + src,
                              "PW_MCP_BROWSER_SHA256": sha(Path(src).read_bytes())})
        exe = mod.download_browser_controlled(1237)
        self.assertTrue(exe and os.access(exe, os.X_OK))


if __name__ == "__main__":
    unittest.main(verbosity=2)
