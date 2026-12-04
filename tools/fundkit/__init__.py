"""fundkit 薄封装 —— 单一事实源在 ``fund-space/skills/fund/fundkit``。

本目录只保留两个文件：``__init__.py``（本加载器）与 ``run.py``（命令行启动器）。
包内其余模块不再复制到这里，而是通过扩展 ``__path__`` 指到仓库内的
fund-space 子目录，避免两份实现随时间漂移。

私有数据仍由 :mod:`fundkit.paths` 在运行时解析：``--home`` /
``FUND_SPACE_HOME`` / 仓库内 fund-space/ / ``~/fund-space``，本文件不携带
任何持仓或金额。
"""
from __future__ import annotations

import re
from pathlib import Path

_REAL = (Path(__file__).resolve().parents[2]
         / "fund-space" / "skills" / "fund" / "fundkit")
if not (_REAL / "__init__.py").is_file():
    raise ImportError(
        f"fundkit 单一事实源缺失：{_REAL}；"
        "请确认仓库包含 fund-space/ 子目录，或改用完整安装的 fundkit 包。"
    )

# 让 fundkit.cli / fundkit.paths 等子模块从真实目录加载。
__path__ = [str(_REAL)]

_m = re.search(r'^__version__\s*=\s*[\'"]([^\'"]+)[\'"]',
               (_REAL / "__init__.py").read_text(encoding="utf-8"),
               re.MULTILINE)
__version__ = _m.group(1) if _m else "0+unknown"
