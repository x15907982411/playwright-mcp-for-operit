#!/usr/bin/env bash
# 2026-12-06 外审 R2/R3：同一路径在 Python 转发器与 install.sh 的 sed 下必须得到同一个 build 号。
# 覆盖：普通 / headless shell / 带后缀 / 嵌套（取最内层）/ 符号链接（Shell 侧先 realpath）。
# 另断言 install.sh 两处 sed 表达式一致（find_chrome 候选选择、CHROME_BUILD 汇报）。
set -u

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." && pwd)"
INSTALLER="$REPO_ROOT/install.sh"
FORWARDER="$REPO_ROOT/scripts/playwrightmcp.py"
[ -f "$INSTALLER" ] || { echo "找不到 install.sh"; exit 1; }
[ -f "$FORWARDER" ] || { echo "找不到 playwrightmcp.py"; exit 1; }
command -v python3 >/dev/null 2>&1 || { echo "SKIP: 本机没有 python3"; exit 0; }

# CHROME_BUILD 行的提取表达式
EXPR="$(grep -F 'CHROME_BUILD=' "$INSTALLER" | sed -n "s/.*sed -n '\([^']*\)'.*/\1/p" | head -1)"
[ -n "$EXPR" ] || { echo "未能从 install.sh 提取 sed 表达式"; exit 1; }

PASS=0
FAILN=0
check() {
  if [ "$2" = "$3" ]; then
    echo "  ✓ $1（$3）"
    PASS=$((PASS + 1))
  else
    echo "  ✗ $1（期望 [$3]，实际 [$2]）"
    FAILN=$((FAILN + 1))
  fi
}

py_build() {
  python3 - "$FORWARDER" "$1" <<'PY'
import importlib.util, sys
spec = importlib.util.spec_from_file_location('fwd', sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
print(mod._chrome_build(sys.argv[2]))
PY
}

sh_build() { printf '%s' "$1" | sed -n "$EXPR" | head -1; }
sh_build_realpath() {
  local r
  r="$(realpath "$1" 2>/dev/null || printf '%s' "$1")"
  printf '%s' "$r" | sed -n "$EXPR" | head -1
}
run_case() { check "$1" "$(sh_build "$2")" "$(py_build "$2")"; }

run_case "普通 chromium-1237" "/cache/chromium-1237/chrome-linux/chrome"
run_case "headless shell 1237" "/cache/chromium_headless_shell-1237/chrome-linux/chrome"
run_case "headless shell 1246" "/cache/chromium_headless_shell-1246/chrome-linux/chrome"
run_case "带后缀目录" "/cache/chromium-1237-extra/chrome-linux/chrome"

NEST="/tmp/chromium-1237/outer/chromium_headless_shell-1246/chrome-headless-shell-linux64/chrome-headless-shell"
S="$(sh_build "$NEST")"
P="$(py_build "$NEST")"
check "嵌套路径 Python ⇄ Shell 一致" "$S" "$P"
check "嵌套路径取内层 1246（Shell）" "$S" "1246"
check "嵌套路径取内层 1246（Python）" "$P" "1246"

# ---- 符号链接：链接路径暗示 1237，真实目标是 headless_shell-1246 ----
TGT_ROOT="$(mktemp -d)"
LNK_ROOT="$(mktemp -d)"
trap 'rm -rf "$TGT_ROOT" "$LNK_ROOT"' EXIT
TGT_DIR="$TGT_ROOT/chromium_headless_shell-1246/chrome-headless-shell-linux64"
mkdir -p "$TGT_DIR"
FAKE="$TGT_DIR/chrome-headless-shell"
head -c 2097152 /dev/zero > "$FAKE"
chmod 755 "$FAKE"
mkdir -p "$LNK_ROOT/chromium-1237/chrome-linux"
LINK="$LNK_ROOT/chromium-1237/chrome-linux/chrome"
ln -s "$FAKE" "$LINK"
S_LINK="$(sh_build_realpath "$LINK")"
P_LINK="$(py_build "$LINK")"
check "符号链接 Python ⇄ Shell（realpath）一致" "$S_LINK" "$P_LINK"
check "符号链接取真实目标 1246（Shell）" "$S_LINK" "1246"
check "符号链接取真实目标 1246（Python）" "$P_LINK" "1246"

# ---- 两处 sed 表达式必须相同 ----
UNIQ="$(grep "sed -n 's|.*chromium" "$INSTALLER" | sed -n "s/.*sed -n '\([^']*\)'.*/\1/p" | sort -u | wc -l | tr -d ' ')"
check "install.sh 两处 sed 表达式一致（唯一值数）" "$UNIQ" "1"

echo "构建号解析一致性测试: PASS=$PASS FAIL=$FAILN"
[ "$FAILN" = 0 ]
