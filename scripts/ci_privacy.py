#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fund-space 隐私闸门：确认私密数据没有进入 git（只读，不修改任何文件）。

检查四件事
----------
1. 跟踪文件黑名单：`git ls-files` 中不允许出现私密路径（策略/账本/自动报告）、
   Excel 工作簿、token/env 等密钥文件；
2. .gitignore 覆盖探针：代表性的强私密路径必须仍被忽略（防止规则被误删后静默放行）；
3. 工作区状态：`git status` 不允许出现私密路径（未被忽略的新私密文件会在此暴露）；
4. 真实数据泄露扫描：从本机私密账本推导真实基金代码与真实金额，
    在全部跟踪文本文件里做边界匹配搜索（等价于「git grep 真实金额/基金代码」，
    只是模式在运行时从账本推导，不把真实数据写进脚本）。

金额为什么只扫「≥1000 且带角分」的金额
--------------------------------------
整元金额（如 20000）与研报里的财务表格、估值测算大量撞车（实测 10+ 处误报，
如 SEK 1,013 M），无法作为门禁信号；带角分的金额格式（如 12,345.67 / 12345.67）
才是账本口径的签名。整元金额若泄露，通常意味着账本/策略文件本身被跟踪，
由第 1/3 条路径检查兜底。

用法：
    python3 scripts/ci_privacy.py          # 由 scripts/ci.sh 调用，也可单独跑
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEDGER = ROOT / "fund-space/02-持仓数据/基金持仓记录本.xlsx"
TEXT_SUFFIXES = (".py", ".md", ".json", ".html", ".sh", ".bat", ".txt",
                 ".yml", ".yaml", ".toml", ".cfg", ".ini", ".js", ".ts",
                 ".tsx", ".jsx", ".css", ".csv")
MAX_SCAN_BYTES = 2_000_000

# (正则, 说明)：跟踪文件 / 工作区状态共用
PRIVATE_RULES = [
    (r"^fund-space/01-投资规划/", "投资规划与策略（私密）"),
    (r"^fund-space/02-持仓数据/", "持仓账本（私密）"),
    (r"^fund-space/03-分析与复盘/auto/", "自动报告（私密）"),
    (r"^fund-space/03-分析与复盘/[^/]+\.json$", "判断台账（私密）"),
    (r"^fund-space/03-分析与复盘/20[0-9][0-9]-[^/]+\.(md|html)$", "年度复盘（私密）"),
    (r"^fund-space/04-研究参考/(指数映射补丁|主题基金池)\.json$", "基金池补丁（私密）"),
    (r"^fund-space/05-工具开发/(\.work/|\.build-ref/|自动化方案-Hermes集成\.md)", "工具私密文件"),
    (r"^fund-space/(AGENTS\.md|\.cache/|\.workbuddy/|\.pi/)", "基金工作区私密文件"),
    (r"^local/", "本地资料区"),
    (r"(^|/)\.env(\.|$)", "环境变量文件"),
    (r"(_token\.txt|\.token)$", "token 文件"),
    (r"\.(xlsx|xls|xlsm)$", "Excel 工作簿"),
    (r"^reports/portfolio-latest\.md$", "组合报告（本地）"),
    (r"^reports/懂车帝/", "懂车帝研究（本地）"),
    (r"(^|/)__pycache__/", "Python 缓存"),
    (r"\.pyc$", "Python 字节码"),
]
_COMPILED = [(re.compile(rx), label) for rx, label in PRIVATE_RULES]

# 代表性私密路径：.gitignore 一旦被误改，这些探针会立刻发现
IGNORE_PROBES = [
    "fund-space/01-投资规划/策略.json",
    "fund-space/02-持仓数据/基金持仓记录本.xlsx",
    "fund-space/03-分析与复盘/auto/daily-2099-01-01.json",
    "fund-space/03-分析与复盘/2099-01-01.md",
    "fund-space/04-研究参考/主题基金池.json",
    "fund-space/AGENTS.md",
    "local/finmind_token.txt",
    "site/index.html",
    ".env",
]


def run_git(*args: str, input_bytes: bytes | None = None, check: bool = True) -> bytes:
    return subprocess.run(["git", *args], cwd=ROOT, check=check,
                          input=input_bytes, capture_output=True).stdout


def ls_files() -> list[str]:
    return [p for p in run_git("ls-files", "-z").decode("utf-8", "replace").split("\0") if p]


def match_private(path: str):
    for rx, label in _COMPILED:
        if rx.search(path):
            return label
    return None


def check_tracked(paths: list[str]) -> list[str]:
    problems = []
    for p in paths:
        label = match_private(p)
        if label:
            problems.append(f"{p}（{label}）")
    if problems:
        print(f"[FAIL] 跟踪文件中出现 {len(problems)} 个私密路径：")
        for p in problems[:20]:
            print(f"    {p}")
    else:
        print(f"[ok] 跟踪文件不含私密路径 / 账本 / 密钥（检查 {len(paths)} 个文件）")
    return problems


def check_ignore() -> list[str]:
    # --stdin 模式可传不存在的探针路径；rc=1 表示有路径未被忽略，不算执行错误
    out = run_git("-c", "core.quotePath=false", "check-ignore", "--stdin",
                  input_bytes="\n".join(IGNORE_PROBES).encode("utf-8"), check=False)
    ignored = {p for p in out.decode("utf-8", "replace").splitlines() if p}
    missing = [p for p in IGNORE_PROBES if p not in ignored]
    if missing:
        print(f"[FAIL] {len(missing)} 个私密路径未被 .gitignore 覆盖（规则可能被误删）：")
        for p in missing:
            print(f"    {p}")
    else:
        print(f"[ok] .gitignore 覆盖 {len(IGNORE_PROBES)} 个代表性私密路径")
    return missing


def check_status() -> list[str]:
    out = run_git("status", "--porcelain=v1", "-z").decode("utf-8", "replace")
    problems = []
    for rec in out.split("\0"):
        if not rec:
            continue
        # 普通条目 "XY path"；重命名在 -z 下多带一条旧路径裸记录
        path = rec[3:] if len(rec) > 3 and rec[2] == " " else rec
        label = match_private(path)
        if label:
            problems.append(f"{path}（{label}）")
    if problems:
        print(f"[FAIL] 工作区出现 {len(problems)} 个未被忽略的私密路径：")
        for p in problems[:20]:
            print(f"    {p}")
    else:
        print("[ok] 工作区无未忽略的私密路径")
    return problems


def load_ledger_data():
    """从私密账本推导真实基金代码与真实金额；账本不存在时返回 None（跳过）。"""
    if not LEDGER.exists():
        return None
    sys.path.insert(0, str(ROOT / "fund-space/skills/fund"))
    from fundkit import position as ps
    ledger = ps.read_ledger(str(LEDGER))
    codes = sorted({r["code"] for rows in ledger.values() for r in rows if r.get("code")})
    amounts = {round(float(r["mv"]), 2) for rows in ledger.values()
               for r in rows if r.get("mv")}
    return codes, amounts


def check_content(paths: list[str], codes: list[str], amounts: set[float]) -> list[str]:
    # 只取「≥1000 且带角分」的金额，两种常见写法：12,345.67 / 12345.67
    forms = set()
    for mv in amounts:
        if mv >= 1000 and round(mv * 100) % 100 != 0:
            forms.add(f"{mv:,.2f}")
            forms.add(f"{mv:.2f}")
    forms = sorted(forms)
    code_re = (re.compile(r"(?<![\d.,-])(?:" + "|".join(map(re.escape, codes)) + r")(?!\d)")
               if codes else None)
    amt_re = (re.compile(r"(?<![\d,.])(" + "|".join(map(re.escape, forms)) + r")(?![\d])")
              if forms else None)

    hits: list[tuple[str, int, str, str]] = []
    scanned = 0
    for rel in paths:
        if not rel.endswith(TEXT_SUFFIXES):
            continue
        fp = ROOT / rel
        try:
            if not fp.is_file() or fp.stat().st_size > MAX_SCAN_BYTES:
                continue
            text = fp.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        scanned += 1
        for rx, tag in ((code_re, "代码"), (amt_re, "金额")):
            if rx is None:
                continue
            for m in rx.finditer(text):
                line_no = text.count("\n", 0, m.start()) + 1
                snippet = text.splitlines()[line_no - 1].strip()[:100]
                hits.append((rel, line_no, f"{tag} {m.group(0)}", snippet))

    if hits:
        print(f"[FAIL] 跟踪文本中出现真实数据 {len(hits)} 处：")
        for rel, line_no, what, snippet in hits[:30]:
            print(f"    {rel}:{line_no}  {what}  | {snippet}")
        if len(hits) > 30:
            print(f"    …（共 {len(hits)} 处，仅列前 30）")
    else:
        print(f"[ok] 真实数据扫描：{len(codes)} 个基金代码 + {len(forms)} 种金额写法"
              f" × {scanned} 个跟踪文本，0 命中")
    return [h[0] for h in hits]


def main() -> int:
    print("== 隐私闸门（fund-space）==")
    failures = 0
    tracked = ls_files()
    failures += 1 if check_tracked(tracked) else 0
    failures += 1 if check_ignore() else 0
    failures += 1 if check_status() else 0

    try:
        data = load_ledger_data()
    except Exception as e:  # 账本存在却解析不了：宁可失败也不静默跳过
        print(f"[FAIL] 私密账本存在但无法解析，真实数据扫描被跳过：{e}")
        failures += 1
        data = None
    if data is None and not LEDGER.exists():
        print(f"[skip] 本机无私密账本（{LEDGER.relative_to(ROOT)}），"
              f"跳过真实代码/金额扫描（仅做路径检查）")
    elif data is not None:
        codes, amounts = data
        failures += 1 if check_content(tracked, codes, amounts) else 0

    print()
    if failures:
        print(f"隐私闸门：FAIL（{failures} 项失败）")
        return 1
    print("隐私闸门：PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
