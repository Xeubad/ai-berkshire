#!/usr/bin/env bash
# scripts/ci.sh — ai-berkshire 本地一键 CI（全离线，无需网络）
#
# 依次执行，任一项失败仍继续跑完其余项，最后汇总并非零退出：
#   1. A 仓库测试            tests/ 下的 unittest
#   2. B 离线测试            fund-space 测试（排除需真实联网的 test_entrypoints.py）
#   3. codex 产物一致性      skills/prompts 生成物 --check
#   4. 隐私闸门              跟踪路径 + .gitignore 探针 + 真实代码/金额扫描
#
# 用法：
#   scripts/ci.sh
#
# 可选：装成 pre-commit hook（不强制；提交前全量跑一遍约 5 秒）：
#   printf '#!/bin/sh\nexec "$(git rev-parse --show-toplevel)/scripts/ci.sh"\n' \
#     > .git/hooks/pre-commit && chmod +x .git/hooks/pre-commit
#   卸载：rm .git/hooks/pre-commit

set -u

ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT" || { echo "无法进入仓库根目录：$ROOT" >&2; exit 2; }
PYTHON=${PYTHON:-python3}

failures=()
start_all=$SECONDS

run() {  # run <名称> <命令...>
  local name=$1; shift
  echo
  echo "==> $name"
  local t0=$SECONDS
  if "$@"; then
    echo "[ok] $name（$((SECONDS - t0))s）"
  else
    echo "[FAIL] $name（$((SECONDS - t0))s）"
    failures+=("$name")
  fi
}

step_a_tests() {
  ( cd tests && exec "$PYTHON" -m unittest discover -p 'test_*.py' )
}

step_b_offline() {
  ( cd fund-space/skills/fund/tests || exit 1
    # test_entrypoints.py 模块导入即跑 11 个真实 API 子命令，不属于离线套件
    mods=$(ls test_*.py 2>/dev/null | grep -v '^test_entrypoints\.py$' | sed 's/\.py$//' | tr '\n' ' ')
    if [ -z "$mods" ]; then
      echo "未找到离线测试模块（fund-space/skills/fund/tests）"
      exit 1
    fi
    exec "$PYTHON" -m unittest $mods
  )
}

step_codex() {
  "$PYTHON" scripts/sync-codex-skills.py --check && \
  "$PYTHON" scripts/sync-codex-prompts.py --check
}

step_privacy() {
  "$PYTHON" scripts/ci_privacy.py
}

run "A 仓库测试（tests/）" step_a_tests
run "B 离线测试（fund-space，排除联网 entrypoints）" step_b_offline
run "codex 产物一致性（--check）" step_codex
run "隐私闸门（跟踪路径 + 真实代码/金额扫描）" step_privacy

echo
echo "========================================"
if [ ${#failures[@]} -eq 0 ]; then
  echo "CI 全部通过（共 $((SECONDS - start_all))s）"
  exit 0
fi
echo "CI 失败 ${#failures[@]} 项（共 $((SECONDS - start_all))s）："
for f in "${failures[@]}"; do
  echo "  - $f"
done
exit 1
