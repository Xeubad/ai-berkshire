#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
基金筛选（兼容入口）—— 实现已迁移到 skill 层

唯一真源：skills/fund/fundkit/fund_screen.py
本文件保留仅为兼容既有文档与命令引用，实际逻辑全部转调 skill 层。

用法不变：
    python3 05-工具开发/基金筛选.py --type 债券 --top 20
    python3 05-工具开发/基金筛选.py --compare 123401,123402
    或：python3 skills/fund/fund.py pick --type 债券 --top 20
"""

import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNNER = os.path.join(ROOT, "skills", "fund", "fundkit", "run.py")

if __name__ == "__main__":
    args = sys.argv[1:] or ["--type", "债券", "--top", "15"]
    sys.exit(subprocess.call([sys.executable, RUNNER, "screen"] + args))
