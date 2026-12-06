#!/usr/bin/env bash
# 本地兜底备份：把当前分支的全部分支与提交打成 git bundle，存到 local/backups/。
#
# 用法：
#   bash scripts/backup-bundle.sh              # 备份 --all，保留最近 14 个 bundle
#   bash scripts/backup-bundle.sh --keep 30    # 改保留数量
#   bash scripts/backup-bundle.sh --verify     # 只校验已有 bundle 是否可用
#
# 为什么需要它：product 分支没有远端（origin 上只有 main），13 个提交包含
# fund-space 合并、fundkit 引擎、隐私闸门、CI、launchd 自动化，只有一份磁盘副本。
# bundle 是单个文件的自包含仓库，拷到移动硬盘/U盘就能还原：
#   git clone product-YYYY-MM-DD.bundle restored-repo
#
# local/ 已被 .gitignore 排除，bundle 不会进入版本库，也不会进 gh-pages。

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST="$ROOT/local/backups"
KEEP=14
MODE="backup"

while [ $# -gt 0 ]; do
  case "$1" in
    --keep)
      [ $# -ge 2 ] || { echo "--keep 需要一个数字" >&2; exit 2; }
      KEEP="$2"; shift 2 ;;
    --verify) MODE="verify"; shift ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    *) echo "未知参数：$1（支持 --keep N / --verify）" >&2; exit 2 ;;
  esac
done

mkdir -p "$DEST"

if [ "$MODE" = "verify" ]; then
  found=0
  for b in "$DEST"/*.bundle; do
    [ -f "$b" ] || continue
    found=$((found + 1))
    if git -C "$ROOT" bundle verify "$b" >/dev/null 2>&1; then
      echo "[ok] $(basename "$b")（$(du -h "$b" | cut -f1)）"
    else
      echo "[FAIL] $(basename "$b") 校验失败"
    fi
  done
  [ "$found" -eq 0 ] && { echo "还没有任何 bundle：$DEST"; exit 1; }
  exit 0
fi

BRANCH="$(git -C "$ROOT" rev-parse --abbrev-ref HEAD)"
STAMP="$(date +%F)"
OUT="$DEST/$(echo "$BRANCH" | tr '/' '-')-$STAMP.bundle"

git -C "$ROOT" bundle create "$OUT" --all
git -C "$ROOT" bundle verify "$OUT" >/dev/null
echo "已生成：${OUT}（$(du -h "$OUT" | cut -f1)，分支 $BRANCH @ $(git -C "$ROOT" rev-parse --short HEAD)）"

# 只保留最近 $KEEP 个
ls -1t "$DEST"/*.bundle 2>/dev/null | tail -n +$((KEEP + 1)) | while IFS= read -r old; do
  rm -f "$old"
  echo "已清理旧 bundle：$(basename "$old")"
done

echo "还原方式：git clone \"$OUT\" restored-repo"
