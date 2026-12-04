"""Compatibility shim — the engine now lives in ``fundkit.news_source``.

Kept so historical commands (``python3 core/news_source.py ...``) and plain
``import news_source`` imports keep working after the 2026-12 fundkit packaging.
"""
from __future__ import annotations

import os
import runpy
import sys

_PKG_PARENT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PKG_PARENT not in sys.path:
    sys.path.insert(0, _PKG_PARENT)

if __name__ == "__main__":
    runpy.run_module("fundkit.news_source", run_name="__main__", alter_sys=True)
else:
    from fundkit.news_source import *  # noqa: F401,F403,E402
