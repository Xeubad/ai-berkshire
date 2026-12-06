"""Portable launcher for the fundkit package.

Usage (works from anywhere the package is vendored):

    python3 run.py brief --json --home /path/to/fund-space
    FUND_SPACE_HOME=/path/to/fund-space python3 run.py brief --json

The launcher only puts the package's parent directory on ``sys.path`` and
delegates to :func:`fundkit.cli.main`; all private inputs stay outside the
package.
"""
from __future__ import annotations

import os
import sys


def main():
    package_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if package_parent not in sys.path:
        sys.path.insert(0, package_parent)
    from fundkit.cli import main as cli_main
    return cli_main()


if __name__ == "__main__":
    sys.exit(main())
