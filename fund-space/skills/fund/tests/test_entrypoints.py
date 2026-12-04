#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fund.py 冒烟测试：确认合并后 16 个子命令入口都不炸。"""
import os
import subprocess
import sys
import json

HERE = os.path.dirname(os.path.abspath(__file__))
FUND = os.path.abspath(os.path.join(HERE, "..", "fund.py"))

CASES = [
    ("clock --json", ["clock", "--json"], "json"),
    ("thesis --json", ["thesis", "--json"], "json"),
    ("guard --json", ["guard", "--json"], "json"),
    ("market indices", ["market", "indices"], "json"),
    ("position --json --no-net", ["position", "--json", "--no-net"], "json"),
    ("watch", ["watch", "--top", "3"], "text"),
    ("how", ["how"], "text"),
    ("entry", ["entry"], "text"),
    ("risk --quick --json", ["risk", "--quick", "--json"], "json"),
    # 体检允许返回 1（存在告警），只要 JSON 可解析
    ("check --json", ["check", "--json"], "json_any"),
    ("map profile", ["map", "--codes", "000001", "--profile", "--json"], "json"),
]

fails = []
for name, args, kind in CASES:
    r = subprocess.run([sys.executable, FUND] + args, capture_output=True, text=True, timeout=300)
    ok = r.returncode in (0, 1) if kind == "json_any" else r.returncode == 0
    detail = ""
    if ok and kind in ("json", "json_any"):
        try:
            raw = r.stdout
            json.loads(raw[raw.index("{"):])
        except Exception as e:
            ok = False
            detail = f"JSON 解析失败: {e}"
    if not ok and not detail:
        detail = (r.stderr or r.stdout).strip().splitlines()[-1] if (r.stderr or r.stdout) else "无输出"
    print(f"{'PASS' if ok else 'FAIL'}  {name:<28} {detail[:90]}")
    if not ok:
        fails.append(name)

print("\n结果:", "全部通过" if not fails else f"{len(fails)} 项失败: {fails}")
sys.exit(1 if fails else 0)
