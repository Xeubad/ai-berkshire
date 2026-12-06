#!/usr/bin/env bash
# 把 skills/*.md 安装为 Claude Code 斜杠命令（~/.claude/commands/）。
#
# 用法：
#   bash scripts/install-claude-commands.sh
#   CLAUDE_COMMANDS_DIR=/path/to/commands bash scripts/install-claude-commands.sh
#   bash scripts/install-claude-commands.sh --check   # 只校验源文件，不写盘
#
# 为什么需要这道校验：
#   Claude Code 用 frontmatter 的 description / argument-hint 生成斜杠命令列表；
#   缺 description 的命令在 /help 里只剩文件名，用户看不出它是干什么的。
#   历史上有 22/23 个 skill 缺 frontmatter，所以这里安装前先检查，缺了就报错退出，
#   而不是把"看不见说明的命令"静默装进去。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST="${CLAUDE_COMMANDS_DIR:-$HOME/.claude/commands}"
MODE="${1:-install}"

python3 - "$ROOT" <<'PY'
import pathlib
import re
import sys

root = pathlib.Path(sys.argv[1])
missing = []
total = 0
for path in sorted((root / "skills").glob("*.md")):
    total += 1
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        missing.append((path.name, "无 frontmatter"))
        continue
    end = text.find("\n---\n", 4)
    front = text[4:end] if end != -1 else ""
    if not re.search(r"(?m)^description:\s*\S", front):
        missing.append((path.name, "缺 description"))
    elif not re.search(r"(?m)^argument-hint:\s*\S", front):
        missing.append((path.name, "缺 argument-hint"))

if missing:
    print("以下 skill 的斜杠命令元数据不完整，安装后会有命令在 /help 里没有说明：")
    for name, why in missing:
        print(f"  {name}: {why}")
    print("修法：在 skills/<name>.md 顶部补 description / argument-hint 两行。")
    sys.exit(1)

print(f"frontmatter 校验通过：{total} 个 skill 均有 description 与 argument-hint")
PY

if [ "$MODE" = "--check" ]; then
  echo "只校验，未写盘（目标目录会是 ${DEST}）"
  exit 0
fi

if [ "$MODE" != "install" ] && [ "$MODE" != "" ]; then
  echo "未知参数：${MODE}（支持 --check 或不带参数安装）" >&2
  exit 2
fi

mkdir -p "$DEST"
cp "$ROOT"/skills/*.md "$DEST"/
chmod +x "$ROOT"/tools/*.py "$ROOT"/tools/*.sh 2>/dev/null || true

count=$(ls -1 "$DEST"/*.md 2>/dev/null | wc -l | tr -d ' ')
echo "已安装 $count 个斜杠命令到 $DEST"
echo "验证：在 Claude Code 里执行 /help 或输入 / 查看列表；命令说明来自 skills/*.md 的 description。"
