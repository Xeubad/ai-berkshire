#!/usr/bin/env python3
"""Generate Codex custom prompts from AI Berkshire skills.

Codex custom prompts are deprecated in favor of skills, but they provide the
slash-command style entry point that Claude Code users expect.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CLAUDE_SKILLS = ROOT / "skills"
CODEX_PROMPTS = ROOT / "codex-prompts"


def split_frontmatter(text: str):
    if not text.startswith("---\n"):
        return None, text
    end = text.find("\n---\n", 4)
    if end == -1:
        return None, text
    return text[4:end], text[end + 5 :].lstrip("\n")


def first_heading(text: str, fallback: str) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return fallback


def yaml_quote(value: str) -> str:
    value = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{value}"'


def source_description(source_text: str) -> str | None:
    """取 `skills/*.md` frontmatter 里手写的 description，没有就返回 None。

    Claude 斜杠命令和 Codex prompt 都展示同一句说明，用户在两套入口看到的
    提示词才不会漂移；缺省时退回按标题生成的通用描述。
    """
    existing, _ = split_frontmatter(source_text)
    if not existing:
        return None
    match = re.search(r"(?m)^description:\s*(.+)$", existing)
    if not match:
        return None
    value = match.group(1).strip()
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        value = value[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    elif len(value) >= 2 and value[0] == "'" and value[-1] == "'":
        value = value[1:-1]
    return value or None


def prompt_for(source: Path) -> str:
    name = source.stem
    source_text = source.read_text(encoding="utf-8")
    _, body = split_frontmatter(source_text)
    title = first_heading(body, name)
    description = source_description(source_text) or f"AI Berkshire slash entry for {title}."
    return (
        "---\n"
        f"description: {yaml_quote(description)}\n"
        "argument-hint: $ARGUMENTS\n"
        "---\n\n"
        f"Use the installed AI Berkshire Codex skill `{name}` for this request.\n\n"
        f"If the skill is not already loaded, locate this repository's checkout "
        f"and read `codex-skills/{name}/SKILL.md` before answering.\n\n"
        "User arguments:\n"
        "$ARGUMENTS\n"
    )


def main() -> None:
    check = False
    only: list[str] = []
    argv = sys.argv[1:]
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--check":
            check = True
            i += 1
        elif arg == "--only":
            if i + 1 >= len(argv):
                raise SystemExit("--only 需要一个或多个技能名（逗号分隔）")
            only.extend(part.strip() for part in argv[i + 1].split(",") if part.strip())
            i += 2
        elif arg.startswith("--only="):
            only.extend(part.strip() for part in arg[len("--only="):].split(",") if part.strip())
            i += 1
        else:
            raise SystemExit(f"Unknown argument(s): {arg}")

    if not check:
        CODEX_PROMPTS.mkdir(exist_ok=True)

    sources = sorted(CLAUDE_SKILLS.glob("*.md"))
    if only:
        known = {source.stem for source in sources}
        missing = sorted(set(only) - known)
        if missing:
            raise SystemExit(f"Unknown skill(s): {', '.join(missing)}")
        selected = set(only)
        sources = [source for source in sources if source.stem in selected]

    count = 0
    stale: list[str] = []
    for source in sources:
        target = CODEX_PROMPTS / source.name
        content = prompt_for(source)
        if check:
            if not target.exists() or target.read_text(encoding="utf-8") != content:
                stale.append(str(target.relative_to(ROOT)))
        else:
            target.write_text(content, encoding="utf-8")
        count += 1

    if check:
        if stale:
            print("Codex prompts are out of date:")
            for path in stale:
                print(f"  {path}")
            raise SystemExit(1)
        print(f"Checked {count} Codex prompts in {CODEX_PROMPTS.relative_to(ROOT)}")
        return

    print(f"Generated {count} Codex prompts in {CODEX_PROMPTS.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
