"""Compatibility shim — the engine now lives in ``fundkit.session_clock``.

Kept so historical commands (``python3 core/session_clock.py ...``) and plain
``import session_clock`` imports keep working after the 2026-12 fundkit packaging.
"""
from __future__ import annotations

import os
import runpy
import sys

_PKG_PARENT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PKG_PARENT not in sys.path:
    sys.path.insert(0, _PKG_PARENT)

if __name__ == "__main__":
    runpy.run_module("fundkit.session_clock", run_name="__main__", alter_sys=True)
else:
    from fundkit.session_clock import *  # noqa: F401,F403,E402
