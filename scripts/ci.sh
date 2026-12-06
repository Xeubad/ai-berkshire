#!/usr/bin/env bash
# scripts/ci.sh — ai-berkshire 本地一键 CI（全离线，无需网络）
#
# 依次执行，任一项失败仍继续跑完其余项，最后汇总并非零退出：
#   0. shell 兼容性          scripts/*.sh 是否有 bash 3.2 下致命的 $VAR+全角写法
#   1. A 仓库测试            tests/ 下的 unittest
#   2. B 离线测试            fund-space 测试（排除需真实联网的 test_entrypoints.py）
#   3. codex 产物一致性      skills/prompts 生成物 --check
#   4. C 索引一致性          reports/index.json、reports/README、根 README 与报告原文同步
#   5. D 报告数据抽检        仅当相对基线有报告变更时，对变更报告跑 report_audit extract
#   6. 隐私闸门              跟踪路径 + .gitignore 探针 + 真实代码/金额扫描
#
# 环境变量：
#   PYTHON=...            指定解释器（默认 python3）
#   BASE_REF=...          第 5 步的对比基线（默认 origin/main，回退 HEAD~1）
#   SKIP_REPORT_AUDIT=1   跳过第 5 步（批量改报告时用，别在正常提交里跳过）
#
# 用法：
#   scripts/ci.sh
#
# 装成 pre-commit hook（提交前全量跑一遍约 9 秒）：
#   scripts/install-precommit.sh
# 卸载：
#   scripts/install-precommit.sh --uninstall
#
# 兼容性说明：macOS 自带 bash 3.2，`${name}（` 这类写法会把全角字符吞进变量名，
# 配合 set -u 直接 "unbound variable" 并中止整套 CI。变量一律写成 ${name}。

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
    echo "[ok] ${name}（$((SECONDS - t0))s）"
  else
    echo "[FAIL] ${name}（$((SECONDS - t0))s）"
    failures+=("$name")
  fi
}

step_a_tests() {
  ( cd tests && exec "$PYTHON" -m unittest discover -p 'test_*.py' )
}

# 守住 bash 3.2 陷阱：$VAR 紧跟全角字符时会被吞成变量名，set -u 直接致命退出。
# 这个 bug 在 ci.sh 本身和 sync-upstream.sh 里都真实出现过，用机器检查代替记性。
step_shell_portability() {
  "$PYTHON" - "$ROOT" <<'PY'
import pathlib, re, sys
root = pathlib.Path(sys.argv[1])
pat = re.compile(r'\$[A-Za-z_][A-Za-z0-9_]*[^\x00-\x7f]')
bad = []
for path in sorted((root / 'scripts').glob('*.sh')):
    for i, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
        if line.lstrip().startswith('#'):
            continue
        if pat.search(line):
            bad.append('%s:%d: %s' % (path.relative_to(root), i, line.strip()))
if bad:
    print('以下写法在 macOS 自带 bash 3.2 下会被判 unbound variable 并中止脚本：')
    for item in bad:
        print('  ' + item)
    print('改法：$VAR → ${VAR}')
    sys.exit(1)
print('scripts/*.sh 无 $VAR 紧邻非 ASCII 字符的写法')
PY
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

step_index() {
  "$PYTHON" tools/reports_index.py --check
}

# 只在报告有变更时抽检，避免每次提交都扫 2659 篇。
# 抽检内容：变更报告能否被 report_audit 的提取器解析（离线，不取数）。
step_report_audit() {
  if [ "${SKIP_REPORT_AUDIT:-0}" = "1" ]; then
    echo "SKIP_REPORT_AUDIT=1，跳过"
    return 0
  fi

  local base=${BASE_REF:-}
  if [ -z "$base" ]; then
    if git rev-parse --verify --quiet origin/main >/dev/null 2>&1; then
      base=origin/main
    elif git rev-parse --verify --quiet 'HEAD~1' >/dev/null 2>&1; then
      base=HEAD~1
    fi
  fi

  # core.quotePath=false 必须显式给：否则中文路径被转义成 "reports/\351..."，
  # 后续 [ -f "$f" ] 判定失败，整步静默跳过（实测踩到）。
  local list=""
  if [ -n "$base" ]; then
    list=$(git -c core.quotePath=false diff --name-only --diff-filter=AM "$base" \
      -- 'reports/*.md' ':(exclude)reports/README.md' ':(exclude)reports/_index/*' 2>/dev/null)
    echo "对比基线：$base"
  else
    echo "无可用对比基线（无 origin/main 且无 HEAD~1），只检查未跟踪的新报告"
  fi
  # 未跟踪 / 刚暂存的新报告也要查：写完还没 commit 的正是最容易漏的一篇
  list="$list
$(git -c core.quotePath=false diff --cached --name-only --diff-filter=AM \
  -- 'reports/*.md' ':(exclude)reports/README.md' ':(exclude)reports/_index/*' 2>/dev/null)
$(git -c core.quotePath=false ls-files --others --exclude-standard \
  -- 'reports/*.md' ':(exclude)reports/README.md' ':(exclude)reports/_index/*' 2>/dev/null)"
  list=$(printf '%s\n' "$list" | sed '/^$/d' | awk '!seen[$0]++' | head -5)

  if [ -z "$list" ]; then
    echo "无报告变更，跳过抽检"
    return 0
  fi

  local bad=0 n=0 f log
  log=$(mktemp -t ci-report-audit.XXXXXX)
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    [ -f "$f" ] || continue
    n=$((n + 1))
    if "$PYTHON" tools/report_audit.py extract --report "$f" --dry-run --ratio 0.05 >"$log" 2>&1; then
      echo "  [ok] ${f}（$(grep -o '总提取数据点：[0-9]*' "$log" | head -1)）"
    else
      echo "  [FAIL] $f"
      tail -5 "$log" | sed 's/^/        /'
      bad=$((bad + 1))
    fi
  done <<EOF
$list
EOF
  rm -f "$log"
  echo "抽检报告 $n 篇，失败 $bad 篇"
  [ "$bad" -eq 0 ]
}

step_privacy() {
  "$PYTHON" scripts/ci_privacy.py
}

run "0 shell 兼容性（bash 3.2 陷阱）" step_shell_portability
run "A 仓库测试（tests/）" step_a_tests
run "B 离线测试（fund-space，排除联网 entrypoints）" step_b_offline
run "codex 产物一致性（--check）" step_codex
run "C 索引一致性（reports_index --check）" step_index
run "D 报告数据抽检（仅变更报告）" step_report_audit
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
