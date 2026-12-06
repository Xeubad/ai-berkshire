#!/usr/bin/env bash
# scripts/sync-upstream.sh — 把上游 xbtlin/ai-berkshire 的 main 合并进本地分支
#
# 默认 dry-run：配置 upstream remote（如缺失）、fetch、展示将合入的提交与
# 文件规模，不改动工作区。--apply 才会真正合并。
# 合并前后各跑一次 scripts/ci.sh 门禁：同步前确认本地是绿的，合并后确认
# 合并结果仍是绿的（失败则不提交，保留合并现场供修复或 --abort）。
#
# reports/ 策略（避免数千文件冲突）：
#   上游 reports/ 高频变动，冲突路径默认取本地版本（--ours）；
#   非冲突的上游新增研究照常合入，保留历史与可合并性。
#   --freeze-reports 则整体保留本地版本（上游对 reports/ 的新增也不接收）。
#
# 用法：
#   scripts/sync-upstream.sh                    # dry-run（推荐每月先跑）
#   scripts/sync-upstream.sh --apply            # 真正同步
#   scripts/sync-upstream.sh --apply --freeze-reports
#   scripts/sync-upstream.sh --no-fetch         # 离线：用已有 upstream/main 引用
#
# 退出码：0 成功/无需合并；2 参数或状态问题；3 fetch 或同步前门禁失败；
#         4 合并冲突需要人工处理；5 合并后门禁或提交失败。
# 本脚本不会 push；推送由你确认后手动执行。

set -u

ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT" || exit 2

UPSTREAM_URL=${UPSTREAM_URL:-https://github.com/xbtlin/ai-berkshire.git}
UPSTREAM_REMOTE=${UPSTREAM_REMOTE:-upstream}
BRANCH=product
APPLY=0
FREEZE=0
FETCH=1

usage() {
  cat <<'EOF'
用法：scripts/sync-upstream.sh [选项]

  --apply            真正执行合并（默认只 dry-run）
  --dry-run          显式 dry-run（默认行为）
  --branch <名>      要同步的本地分支（默认 product）
  --freeze-reports   reports/ 整体保留本地版本（默认仅冲突取本地）
  --no-fetch         跳过 fetch，使用已有 upstream/main 引用
  -h, --help         显示本帮助

环境变量：UPSTREAM_URL、UPSTREAM_REMOTE（默认 xbtlin/ai-berkshire、upstream）
EOF
}

die() { local code=$1; shift; echo "[FAIL] $*" >&2; exit "$code"; }

while [ $# -gt 0 ]; do
  case "$1" in
    --apply) APPLY=1 ;;
    --dry-run) APPLY=0 ;;
    --branch) shift; [ -n "${1:-}" ] || die 2 "--branch 需要参数"; BRANCH=$1 ;;
    --freeze-reports) FREEZE=1 ;;
    --no-fetch) FETCH=0 ;;
    -h|--help) usage; exit 0 ;;
    *) die 2 "未知参数：$1（--help 查看用法）" ;;
  esac
  shift
done

# ---------------------------------------------------------------- remote / fetch
if ! git remote get-url "$UPSTREAM_REMOTE" >/dev/null 2>&1; then
  echo "[info] 未配置 $UPSTREAM_REMOTE remote，自动添加：$UPSTREAM_URL"
  git remote add "$UPSTREAM_REMOTE" "$UPSTREAM_URL" || die 2 "添加 remote 失败"
fi

if [ "$FETCH" = 1 ]; then
  echo "[info] 拉取 $UPSTREAM_REMOTE ...（首次/大仓可能较慢；需要代理先 proxy_on）"
  git fetch "$UPSTREAM_REMOTE" --prune || die 3 "fetch 失败（检查网络/代理后重试）"
else
  echo "[info] --no-fetch：使用已有 $UPSTREAM_REMOTE/main 引用"
fi

UPSTREAM_REF="refs/remotes/$UPSTREAM_REMOTE/main"
git rev-parse -q --verify "$UPSTREAM_REF" >/dev/null \
  || die 2 "$UPSTREAM_REMOTE/main 不存在，先去掉 --no-fetch 拉取一次"

# ---------------------------------------------------------------- 预演信息
behind=$(git rev-list --count "HEAD..$UPSTREAM_REMOTE/main")
ahead=$(git rev-list --count "$UPSTREAM_REMOTE/main..HEAD")
echo "本地 $BRANCH 领先上游 $ahead 个提交，落后 $behind 个提交"
if [ "$behind" -eq 0 ]; then
  echo "已与 $UPSTREAM_REMOTE/main 同步，无需合并"
  exit 0
fi

echo
echo "将合入的上游提交（最多 20 条）："
git log --oneline "HEAD..$UPSTREAM_REMOTE/main" | head -20
echo
git diff --shortstat "HEAD...$UPSTREAM_REMOTE/main"
report_files=$(git diff --name-only "HEAD...$UPSTREAM_REMOTE/main" -- reports/ | wc -l | tr -d ' ')
echo "其中 reports/ 下改动 $report_files 个文件（冲突时默认保留本地版本）"

if [ "$APPLY" = 0 ]; then
  echo
  echo "dry-run 结束：工作区未改动。确认后运行：scripts/sync-upstream.sh --apply"
  exit 0
fi

# ---------------------------------------------------------------- apply 前置检查
current=$(git rev-parse --abbrev-ref HEAD)
[ "$current" = "$BRANCH" ] || die 2 "当前分支是 ${current}，不是 ${BRANCH}（--branch 可指定）"
if [ -n "$(git status --porcelain)" ]; then
  die 2 "工作区不干净：先提交或 stash，保证合并可回滚"
fi
if git rev-parse -q --verify MERGE_HEAD >/dev/null; then
  die 2 "检测到进行中的合并：先解决冲突并提交，或 git merge --abort"
fi

echo
echo "== 同步前门禁 =="
scripts/ci.sh || die 3 "同步前门禁失败：先修复本地问题，再同步上游"

# ---------------------------------------------------------------- merge
echo
echo "== 合并 $UPSTREAM_REMOTE/main =="
if ! git merge --no-commit --no-ff "$UPSTREAM_REMOTE/main"; then
  conflicts=$(git diff --name-only --diff-filter=U)
  [ -n "$conflicts" ] || die 4 "merge 失败但没有冲突列表，检查 git status"
  outside=$(printf '%s\n' "$conflicts" | grep -v '^reports/' || true)
  if [ -n "$outside" ]; then
    echo "以下冲突不在 reports/ 内，需要手工解决：" >&2
    printf '%s\n' "$outside" | sed 's/^/  /' >&2
    die 4 "已保留合并现场：解决后 git add -A && git commit；放弃用 git merge --abort"
  fi
  n=$(printf '%s\n' "$conflicts" | grep -c '^reports/')
  echo "[info] reports/ 内 $n 个冲突，按策略取本地版本（--ours）"
  printf '%s\n' "$conflicts" | while IFS= read -r f; do
    git checkout --ours -- "$f" || exit 4
  done
  git add -A -- reports/ || die 4 "reports/ 冲突落盘失败"
fi

if git rev-parse -q --verify MERGE_HEAD >/dev/null; then
  unresolved=$(git diff --name-only --diff-filter=U)
  [ -z "$unresolved" ] || die 4 "仍有未解决冲突：$(printf '%s' "$unresolved" | head -3 | tr '\n' ' ')"
fi

if [ "$FREEZE" = 1 ]; then
  echo "[info] --freeze-reports：reports/ 整体改为本地版本（此时 HEAD 仍是合并前提交）"
  git checkout HEAD -- reports/ || die 5 "reports/ 回退失败"
  git diff --cached --name-only -z --diff-filter=A -- reports/ \
    | while IFS= read -r -d '' f; do git rm -q -f -- "$f" || exit 5; done
  git diff --cached --name-only -- reports/ | grep -q . \
    && echo "[warn] reports/ 仍有暂存改动，请 git status 复核"
fi

# ---------------------------------------------------------------- 提交前门禁
echo
echo "== 合并后门禁（提交前）=="
if ! scripts/ci.sh; then
  die 5 "合并内容未通过门禁，尚未提交。修复后 git commit；放弃用 git merge --abort"
fi

up_short=$(git rev-parse --short "$UPSTREAM_REMOTE/main")
git commit -m "merge: sync $UPSTREAM_REMOTE/main @${up_short}（合入 $behind 个上游提交）" \
  || die 5 "提交失败"

echo
echo "同步完成：合入 $behind 个上游提交（$UPSTREAM_REMOTE/main @${up_short}）"
echo "reports/ 策略：$([ "$FREEZE" = 1 ] && echo '整体保留本地版本' || echo '冲突取本地，其余随上游')"
echo "尚未推送。确认无误后：git push origin $BRANCH"
