"""Portable fundkit engine.

The package is self-contained: it carries no holdings, amounts, ledgers or
caches.  Every private input is resolved at runtime through :mod:`fundkit.paths`
(``FUND_SPACE_HOME`` / ``--home``), so the same code can be vendored into
ai-berkshire's ``tools/fundkit`` or live in fund-space's ``skills/fund/fundkit``.
"""

__version__ = "1.0.0"
