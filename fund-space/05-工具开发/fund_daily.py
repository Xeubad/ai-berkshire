#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fund_daily.py — 薄包装（已并入 skills/fund/fundkit/position.py）

2026-11-04 五个 skill 合并、2026-12 fundkit 打包后，持仓日报的唯一真源是：
    skills/fund/fundkit/position.py

保留本文件只为兼容已有调用方（~/.hermes/scripts/fund_daily.py 会
`import fund_daily` 再调 `fund_daily.main()`）。
**不要在这里加逻辑** —— 任何口径修改都必须改进 fundkit/position.py。

等价命令：
    python3 skills/fund/fund.py position
"""

import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORE = os.path.join(ROOT, "skills", "fund", "core")
sys.path.insert(0, CORE)


def main(argv=None):
    """委托给 core/position.py::main()。

    argv 为 None 时沿用当前 sys.argv（保持 CLI 行为）；
    传入列表时临时替换 argv，供 import 方以函数方式调用。
    """
    try:
        import position
    except Exception as e:                       # noqa: BLE001
        sys.stderr.write(f"无法加载唯一真源 {CORE}/position.py：{e}\n")
        return 2
    if argv is None:
        return position.main()
    old = sys.argv
    sys.argv = ["fund_daily"] + list(argv)
    try:
        return position.main()
    finally:
        sys.argv = old


if __name__ == "__main__":
    if len(sys.argv) == 1:
        sys.argv.append("--save")
    sys.exit(main() or 0)
