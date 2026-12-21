#!/usr/bin/env python3
"""Snapshot-local launcher for runner-installed plugins."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
for entry in (ROOT / "src", ROOT / "vendor"):
    if entry.is_dir():
        value = str(entry)
        if value not in sys.path:
            sys.path.insert(0, value)

if __name__ == "__main__":
    from chavanni_ext_converters.cli import main

    raise SystemExit(main())
