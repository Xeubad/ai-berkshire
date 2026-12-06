#!/usr/bin/env python3
"""Generate Codex skills from AI Berkshire Claude command files."""

from __future__ import annotations

import re
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CLAUDE_SKILLS = ROOT / "skills"
CODEX_SKILLS = ROOT / "codex-skills"


def split_frontmatter(text: str) -> tuple[str | None, str]:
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


def filter_frontmatter(existing: str, keep: tuple[str, ...] = ("name", "description")) -> str:
    """只保留 Codex SKILL.md 会消费的键。

    `skills/*.md` 同时是 Claude Code 斜杠命令的源，会带 `argument-hint`、
    `allowed-tools` 这类 Claude 专有键；Codex 的 SKILL.md 只认 name/description，
    把未知键搬过去只会让解析层报警或被静默忽略。所以按 key 逐行过滤，
    续行（缩进行）跟随所属 key 一起保留或丢弃——当前所有值都是单行，够用。
    """
    lines = existing.splitlines()
    kept: list[str] = []
    current_kept = True
    for line in lines:
        key_match = re.match(r"^([A-Za-z0-9_-]+):", line)
        if key_match:
            current_kept = key_match.group(1) in keep
        elif line[:1] in (" ", "\t") or not line.strip():
            pass  # 续行或空行，沿用上一个 key 的决定
        else:
            current_kept = True
        if current_kept:
            kept.append(line)
    return "\n".join(kept).strip("\n")


def metadata_for(name: str, source_name: str, source_text: str) -> str:
    existing, body = split_frontmatter(source_text)
    if existing:
        existing = filter_frontmatter(existing)
        has_name = re.search(r"(?m)^name:\s*", existing) is not None
        has_description = re.search(r"(?m)^description:\s*", existing) is not None
        lines = []
        if not has_name:
            lines.append(f"name: {name}")
        if not has_description:
            title = first_heading(body, name)
            lines.append(
                "description: "
                + yaml_quote(f"AI Berkshire skill: {title}. Source: skills/{source_name}.")
            )
        if existing:
            lines.append(existing.rstrip())
        return "---\n" + "\n".join(lines) + "\n---\n\n"

    title = first_heading(source_text, name)
    description = f"AI Berkshire skill: {title}. Source: skills/{source_name}."
    return (
        "---\n"
        f"name: {name}\n"
        f"description: {yaml_quote(description)}\n"
        "---\n\n"
    )


def codex_body(name: str, source_name: str, source_text: str) -> str:
    _, body = split_frontmatter(source_text)
    note = (
        "## Codex adapter note\n\n"
        f"This skill is generated from `skills/{source_name}` so Claude Code "
        "and Codex users share one canonical workflow.\n\n"
        "- Treat `$ARGUMENTS` as the user's request in the current Codex thread.\n"
        "- When the source mentions Claude-only surfaces such as Task, Agent, "
        "WebSearch, Bash, Read, or Write, use the closest Codex capability "
        "available in this session: subagents when available, web search when "
        "needed, shell commands for local tools, and normal file edits for "
        "workspace files.\n"
        "- Use shared project tools from `tools/` in this repository. Prefer "
        "running commands from the repository root with paths like "
        "`python3 tools/financial_rigor.py ...`; if the current thread starts "
        "outside the repo, locate the actual checkout path first instead of "
        "assuming a fixed home-directory path.\n"
        "- Before starting research, run the `date` command to confirm "
        "today's date; treat it as the baseline for \"latest\" data and state "
        "the data cutoff date in the report header. Never assume the current "
        "date from training data.\n"
        "- Preserve the research quality rules from `AGENTS.md`: cross-check "
        "financial data, use exact arithmetic tools for valuation/math, and "
        "clearly label uncertainty and source gaps.\n\n"
    )
    return note + body.rstrip() + "\n"


def parse_args(argv: list[str]) -> tuple[bool, list[str]]:
    check = False
    only: list[str] = []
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
    return check, only


def main() -> None:
    check, only = parse_args(sys.argv[1:])

    if not check:
        CODEX_SKILLS.mkdir(exist_ok=True)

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
        name = source.stem
        source_text = source.read_text(encoding="utf-8")
        target_dir = CODEX_SKILLS / name
        target = target_dir / "SKILL.md"
        content = metadata_for(name, source.name, source_text) + codex_body(
            name, source.name, source_text
        )
        if check:
            if not target.exists() or target.read_text(encoding="utf-8") != content:
                stale.append(str(target.relative_to(ROOT)))
        else:
            target_dir.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        count += 1

    if check:
        if stale:
            print("Codex skills are out of date:")
            for path in stale:
                print(f"  {path}")
            raise SystemExit(1)
        print(f"Checked {count} Codex skills in {CODEX_SKILLS.relative_to(ROOT)}")
        return

    print(f"Generated {count} Codex skills in {CODEX_SKILLS.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
