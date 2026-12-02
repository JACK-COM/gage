#!/usr/bin/env python3
"""Entry point. Puts its own directory on the path so `gagelib` imports the same way from
a checkout, a Homebrew libexec install or a pip install."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gagelib.cli import main  # noqa: E402


if __name__ == "__main__":
    sys.exit(main())
