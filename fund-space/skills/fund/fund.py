#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fund.py — fund-space 唯一入口（兼容入口）

真正实现在 ``fundkit/cli.py``（可移植包）。本文件只做两件事：
把 ``skills/fund`` 放进 ``sys.path``，然后委托 ``fundkit.cli.main()``。

等价命令：
    python3 skills/fund/fundkit/run.py brief --json
    python3 skills/fund/fund.py brief --json
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from fundkit.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
