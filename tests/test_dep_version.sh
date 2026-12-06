#!/usr/bin/env bash
# read_dep_version() 的健壮性测试：路径含单引号 / 空格、文件缺失、非法 JSON、缺少 version。
# 背景：2026-12-06 外审 R1 —— 旧实现把路径拼进 require('...') 的 JS 字面量，
# 路径含单引号时探测失败，--keep-deps 会退化成整目录部署并删掉原有 node_modules。
set -u

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." && pwd)"
INSTALLER="$REPO_ROOT/install.sh"
[ -f "$INSTALLER" ] || { echo "找不到 install.sh"; exit 1; }
command -v node >/dev/null 2>&1 || { echo "SKIP: 本机没有 node"; exit 0; }

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
sed -n '/^read_dep_version() {$/,/^}$/p' "$INSTALLER" > "$WORK/fn.sh"
[ -s "$WORK/fn.sh" ] || { echo "未能提取 read_dep_version"; exit 1; }
# shellcheck disable=SC1091
source "$WORK/fn.sh"

PASS=0
FAILN=0
check() {
  if [ "$2" = "$3" ]; then
    echo "  ✓ $1"
    PASS=$((PASS + 1))
  else
    echo "  ✗ $1（期望 [$3]，实际 [$2]）"
    FAILN=$((FAILN + 1))
  fi
}

mkpkg() {
  mkdir -p "$1"
  printf '{"name":"x","version":"%s"}\n' "$2" > "$1/package.json"
  printf '%s' "$1/package.json"
}

P1="$(mkpkg "$WORK/normal" 0.0.86)"
check "普通路径" "$(read_dep_version "$P1")" "0.0.86"

P2="$(mkpkg "$WORK/a'b'c" 0.0.86)"
check "路径含单引号" "$(read_dep_version "$P2")" "0.0.86"

P3="$(mkpkg "$WORK/a b c" 1.2.3)"
check "路径含空格" "$(read_dep_version "$P3")" "1.2.3"

check "文件不存在 → 空" "$(read_dep_version "$WORK/nope/package.json")" ""

mkdir -p "$WORK/bad"
echo 'not json' > "$WORK/bad/package.json"
check "非法 JSON → 空" "$(read_dep_version "$WORK/bad/package.json")" ""

mkdir -p "$WORK/nover"
echo '{"name":"x"}' > "$WORK/nover/package.json"
check "缺 version 字段 → 空" "$(read_dep_version "$WORK/nover/package.json")" ""

# 关键回归：路径含单引号时，必须读出真实版本（而不是空串 → 误判依赖缺失）
mkdir -p "$WORK/y'z/node_modules/@playwright/mcp"
printf '{"version":"0.0.86"}\n' > "$WORK/y'z/node_modules/@playwright/mcp/package.json"
check "keep-deps 场景（单引号目录）" "$(read_dep_version "$WORK/y'z/node_modules/@playwright/mcp/package.json")" "0.0.86"

echo "依赖版本探测测试: PASS=$PASS FAIL=$FAILN"
[ "$FAILN" = 0 ]
