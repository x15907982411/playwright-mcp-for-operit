#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MCP stdio 冒烟：initialize + tools/list，对照 tests/tool_names.txt。不启动浏览器。

超时用「读取线程 + Queue」实现（stdout.readline 是阻塞的，循环里看 time.time() 无效）。
找不到 cli.js 时默认 FAIL（CI fail-closed）；本地调试可设 ALLOW_SKIP=1。
"""
import json
import os
import queue
import subprocess
import sys
import threading
import time

SUPPORTED_PROTOCOLS = {"2024-11-05", "2025-06-18"}
NONJSON = []

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
cli = os.environ.get("PW_MCP_CLI") or os.path.join(ROOT, "node_modules", "@playwright", "mcp", "cli.js")
names_file = os.path.join(ROOT, "tests", "tool_names.txt")
expect = [ln.strip() for ln in open(names_file, encoding="utf-8") if ln.strip()]

if not os.path.isfile(cli):
    msg = f"未找到 cli.js（{cli}）；先 npm i @playwright/mcp@0.0.86"
    if os.environ.get("ALLOW_SKIP") == "1":
        print("SKIP: " + msg)
        sys.exit(0)
    print("FAIL: " + msg)
    sys.exit(1)

proc = subprocess.Popen(["node", cli, "--headless"], stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
lines = queue.Queue()


def pump_stdout():
    for line in proc.stdout:
        lines.put(line)


def pump_stderr():
    try:
        for line in proc.stderr:
            sys.stderr.write("[mcp] " + line)
    except Exception:
        pass


t_stdout = threading.Thread(target=pump_stdout, daemon=True)
t_stderr = threading.Thread(target=pump_stderr, daemon=True)
t_stdout.start()
t_stderr.start()


def send(obj):
    proc.stdin.write(json.dumps(obj) + "\n")
    proc.stdin.flush()


def wait(req_id, timeout=60):
    deadline = time.time() + timeout
    while True:
        remain = deadline - time.time()
        if remain <= 0:
            return None
        try:
            line = lines.get(timeout=remain)
        except queue.Empty:
            return None
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            NONJSON.append(line)
            continue
        if msg.get("id") == req_id:
            return msg


def cleanup():
    try:
        proc.kill()
    except Exception:
        pass
    try:
        proc.wait(timeout=10)
    except Exception:
        pass
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        try:
            stream.close()
        except Exception:
            pass


try:
    send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
          "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                     "clientInfo": {"name": "ci-smoke", "version": "1"}}})
    resp1 = wait(1, 60)
    if not resp1:
        print("FAIL: initialize 无响应（60s）")
        sys.exit(1)
    if resp1.get("jsonrpc") != "2.0":
        print("FAIL: initialize 响应缺少 jsonrpc=2.0")
        sys.exit(1)
    if ("result" in resp1) == ("error" in resp1):
        print("FAIL: initialize 响应必须恰好包含 result 或 error 之一")
        sys.exit(1)
    if "error" in resp1:
        print("FAIL: initialize 返回 JSON-RPC error:", json.dumps(resp1["error"], ensure_ascii=False))
        sys.exit(1)
    result1 = resp1.get("result")
    if not isinstance(result1, dict):
        print("FAIL: initialize result 结构异常")
        sys.exit(1)
    if result1.get("protocolVersion") not in SUPPORTED_PROTOCOLS:
        print(f"FAIL: 服务端 protocolVersion={result1.get('protocolVersion')!r} 不在客户端支持列表 {sorted(SUPPORTED_PROTOCOLS)}")
        sys.exit(1)
    if not isinstance(result1.get("capabilities"), dict):
        print("FAIL: initialize 缺少 capabilities 对象")
        sys.exit(1)
    if not isinstance(result1["capabilities"].get("tools"), dict):
        print("FAIL: initialize 未声明 capabilities.tools")
        sys.exit(1)
    server_info = result1.get("serverInfo")
    if not (isinstance(server_info, dict)
            and isinstance(server_info.get("name"), str) and server_info["name"]
            and isinstance(server_info.get("version"), str) and server_info["version"]):
        print("FAIL: initialize 缺少有效 serverInfo.name/version")
        sys.exit(1)
    send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    resp = wait(2, 30)
    if not resp:
        print("FAIL: tools/list 无响应（30s）")
        sys.exit(1)
    if resp.get("jsonrpc") != "2.0":
        print("FAIL: tools/list 响应缺少 jsonrpc=2.0")
        sys.exit(1)
    if ("result" in resp) == ("error" in resp):
        print("FAIL: tools/list 响应必须恰好包含 result 或 error 之一")
        sys.exit(1)
    if "error" in resp:
        print("FAIL: tools/list 返回 JSON-RPC error:", json.dumps(resp["error"], ensure_ascii=False))
        sys.exit(1)
    result = resp.get("result")
    if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
        print("FAIL: tools/list result 结构异常")
        sys.exit(1)
    tools = result["tools"]
    def _schema_ok(t):
        if not isinstance(t, dict) or not isinstance(t.get("name"), str) or not t["name"]:
            return False
        schema = t.get("inputSchema")
        return isinstance(schema, dict) and schema.get("type") == "object"

    bad = [t.get("name") if isinstance(t, dict) else repr(t) for t in tools if not _schema_ok(t)]
    if bad:
        print("FAIL: tools 条目结构异常（缺 inputSchema/name 或 Schema 非 object）:", bad[:5])
        sys.exit(1)
    got = sorted(t["name"] for t in tools)
    print(f"tools: {len(got)}")
    if not got:
        print("FAIL: tools/list 为空")
        sys.exit(1)
    if len(got) != len(set(got)):
        dup = sorted({n for n in got if got.count(n) > 1})
        print("FAIL: tools/list 含重复工具名:", dup)
        sys.exit(1)
    missing = [n for n in expect if n not in got]
    extra = [n for n in got if n not in expect]
    if missing or extra:
        print("FAIL: 工具名与快照不一致")
        if missing:
            print("  missing:", ", ".join(missing))
        if extra:
            print("  extra:", ", ".join(extra))
        sys.exit(1)
    if NONJSON:
        print("FAIL: stdout 混入非 JSON 行（MCP stdio 通道必须保持纯净）:", NONJSON[:3])
        sys.exit(1)
    print(f"OK: 工具名与快照一致（{len(expect)}）")
finally:
    cleanup()
