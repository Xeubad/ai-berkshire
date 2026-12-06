#!/usr/bin/env bash
# 安装/卸载本地 pre-commit hook：提交前跑一遍 scripts/ci.sh（约 7 秒）。
#
# 用法：
#   bash scripts/install-precommit.sh            # 安装（幂等，可重复运行）
#   bash scripts/install-precommit.sh --check    # 只检查是否已安装，1=未装
#   bash scripts/install-precommit.sh --uninstall
#
# 说明：
#   - 生成的文件只含一行 exec，永远指向当前 checkout 的 scripts/ci.sh，
#     所以仓库搬家后无需重装。
#   - 若仓库设置了 core.hooksPath，本脚本会提示并写入该目录，而不是 .git/hooks。
#   - hook 内容带 MARKER 标记，卸载时只删自己写的，不动别人的 hook。

set -euo pipefail

MARKER="# ai-berkshire pre-commit (managed by scripts/install-precommit.sh)"

ROOT="$(git rev-parse --show-toplevel 2>/dev/null || true)"
if [ -z "$ROOT" ]; then
  echo "当前目录不在 Git 仓库内" >&2
  exit 2
fi

HOOKS_DIR="${ROOT}/.git/hooks"
CUSTOM_HOOKS="$(git -C "$ROOT" config --get core.hooksPath || true)"
if [ -n "$CUSTOM_HOOKS" ]; then
  case "$CUSTOM_HOOKS" in
    /*) HOOKS_DIR="$CUSTOM_HOOKS" ;;
    *)  HOOKS_DIR="$ROOT/$CUSTOM_HOOKS" ;;
  esac
  echo "检测到 core.hooksPath=${CUSTOM_HOOKS}，写入 $HOOKS_DIR"
fi

HOOK="$HOOKS_DIR/pre-commit"
MODE="${1:-install}"

is_ours() {
  [ -f "$HOOK" ] && grep -qF "$MARKER" "$HOOK"
}

case "$MODE" in
  --check)
    if is_ours; then
      echo "pre-commit 已安装：$HOOK"
      exit 0
    fi
    echo "pre-commit 未安装：$HOOK"
    exit 1
    ;;

  --uninstall)
    if is_ours; then
      rm -f "$HOOK"
      echo "已卸载 pre-commit：$HOOK"
    else
      echo "未发现本仓库安装的 pre-commit hook，未改动：$HOOK"
    fi
    exit 0
    ;;

  install|"")
    mkdir -p "$HOOKS_DIR"
    if [ -f "$HOOK" ] && ! is_ours; then
      echo "已存在非本脚本安装的 pre-commit：$HOOK" >&2
      echo "为避免覆盖你的 hook，请手动把它并入 scripts/ci.sh 调用后再安装。" >&2
      exit 2
    fi
    cat > "$HOOK" <<'HOOK_EOF'
#!/bin/sh
# ai-berkshire pre-commit (managed by scripts/install-precommit.sh)
# 提交前跑全量离线 CI；失败即阻断提交。跳过：git commit --no-verify（不推荐）。
exec "$(git rev-parse --show-toplevel)/scripts/ci.sh"
HOOK_EOF
    chmod +x "$HOOK"
    echo "已安装 pre-commit：$HOOK"
    echo "下一步验证：bash scripts/ci.sh（应约 7 秒全绿）"
    ;;

  *)
    echo "未知参数：${MODE}（支持 --check / --uninstall / 无参数安装）" >&2
    exit 2
    ;;
esac
