"""Path resolution for the portable fundkit engine.

The engine is deliberately independent from where it is vendored.  All private
inputs live under ``FUND_SPACE_HOME``; the code can sit in ai-berkshire's
``tools/fundkit`` or in fund-space's ``skills/fund/fundkit`` without carrying a
single holding or amount with it.

Resolution order:
1. ``set_home()`` called by the CLI after parsing ``--home``;
2. ``FUND_SPACE_HOME`` environment variable;
3. the fund-space workspace inferred from ``skills/fund/fundkit``;
4. ``~/fund-space`` as a safe explicit fallback.
"""
from __future__ import annotations

import os
from pathlib import Path

_HOME = None


def set_home(value):
    """Set the private workspace root for this process.

    Keeping this explicit makes the public A repository unable to read or write
    private data unless the caller points at it.
    """
    global _HOME
    if value is None or str(value).strip() == "":
        return home()
    p = Path(value).expanduser().resolve()
    if not p.is_dir():
        raise FileNotFoundError(f"FUND_SPACE_HOME 不存在或不是目录: {p}")
    _HOME = p
    os.environ["FUND_SPACE_HOME"] = str(p)
    return p


def home():
    global _HOME
    if _HOME is not None:
        return _HOME

    env = os.environ.get("FUND_SPACE_HOME")
    if env:
        return Path(env).expanduser().resolve()

    here = Path(__file__).resolve()
    # .../skills/fund/fundkit/paths.py -> fund-space root
    if (here.parent.name == "fundkit"
            and here.parents[1].name == "fund"
            and here.parents[2].name == "skills"):
        return here.parents[3]

    # Vendored copy in another repo (for example tools/fundkit).  Do not infer
    # that repository as the data home; require an explicit private workspace.
    return (Path.home() / "fund-space").resolve()


def resolve(value):
    """Resolve a strategy-relative path against the private workspace."""
    p = Path(value).expanduser()
    return p if p.is_absolute() else home() / p


def strategy_path():
    return home() / "01-投资规划" / "策略.json"


def ledger_path():
    return home() / "03-分析与复盘" / "thesis-ledger.json"


def holdings_path():
    return home() / "02-持仓数据" / "基金持仓记录本.xlsx"


def auto_output_dir():
    return home() / "03-分析与复盘" / "auto"


def cache_dir():
    return home() / ".cache" / "market"
