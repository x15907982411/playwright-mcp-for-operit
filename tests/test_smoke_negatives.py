#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MCP 冒烟脚本的负例回归：用假 CLI 验证各类「语义假绿」都会被拒绝（exit 1）。"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SMOKE = os.path.join(ROOT, "tests", "mcp_smoke.py")
NAMES = [n for n in Path(os.path.join(ROOT, "tests", "tool_names.txt")).read_text(encoding="utf-8").split("\n") if n]

FAKE_CLI = r'''
const fs = require('fs');
const mode = process.env.FAKE_MODE;
const names = process.env.FAKE_NAMES.split('\n').filter(Boolean);
function out(o) { process.stdout.write(JSON.stringify(o) + '\n'); }
process.stdin.resume();
process.stdin.on('data', (d) => {
  for (const line of d.toString().split('\n')) {
    if (!line.trim()) continue;
    let m; try { m = JSON.parse(line); } catch { continue; }
    if (m.method === 'initialize') {
      if (mode === 'noisy') process.stdout.write('this is not json\n');
      if (mode === 'init-error') { out({ jsonrpc: '2.0', id: m.id, error: { code: -32603, message: 'boom' } }); continue; }
      if (mode === 'empty') out({ jsonrpc: '2.0', id: m.id, result: {} });
      else if (mode === 'badproto') out({ jsonrpc: '2.0', id: m.id, result: { protocolVersion: '1999-01-01', capabilities: { tools: {} }, serverInfo: { name: 'x', version: '1' } } });
      else out({ jsonrpc: '2.0', id: m.id, result: { protocolVersion: '2024-11-05', capabilities: { tools: { listChanged: false } }, serverInfo: { name: 'x', version: '1' } } });
    } else if (m.method === 'tools/list') {
      if (mode === 'list-error') { out({ jsonrpc: '2.0', id: m.id, error: { code: -32603, message: 'boom' } }); continue; }
      let ts;
      if (mode === 'dups') { const n = names.slice(); n.push(n[0]); ts = n.map(x => ({ name: x, inputSchema: { type: 'object' } })); }
      else if (mode === 'noschema') { ts = names.map(x => ({ name: x })); }
      else ts = names.map(x => ({ name: x, inputSchema: { type: 'object' } }));
      out({ jsonrpc: '2.0', id: m.id, result: { tools: ts } });
    }
  }
});
'''


class SmokeNegativeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mcp-neg-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cli = os.path.join(self.tmp, "cli.js")
        Path(self.cli).write_text(FAKE_CLI, encoding="utf-8")

    def run_mode(self, mode):
        env = dict(os.environ, PW_MCP_CLI=self.cli, FAKE_MODE=mode, FAKE_NAMES="\n".join(NAMES))
        return subprocess.run([sys.executable, SMOKE], capture_output=True, text=True, env=env, timeout=90)

    def test_baseline_good_fixture_passes(self):
        r = self.run_mode("ok")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_empty_initialize_result_fails(self):
        r = self.run_mode("empty")
        self.assertEqual(r.returncode, 1, r.stdout)

    def test_unsupported_protocol_fails(self):
        r = self.run_mode("badproto")
        self.assertEqual(r.returncode, 1, r.stdout)

    def test_duplicate_tool_names_fail(self):
        r = self.run_mode("dups")
        self.assertEqual(r.returncode, 1, r.stdout)

    def test_missing_input_schema_fails(self):
        r = self.run_mode("noschema")
        self.assertEqual(r.returncode, 1, r.stdout)

    def test_initialize_jsonrpc_error_fails(self):
        r = self.run_mode("init-error")
        self.assertEqual(r.returncode, 1, r.stdout)

    def test_tools_list_jsonrpc_error_fails(self):
        r = self.run_mode("list-error")
        self.assertEqual(r.returncode, 1, r.stdout)

    def test_non_json_stdout_fails(self):
        r = self.run_mode("noisy")
        self.assertEqual(r.returncode, 1, r.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
