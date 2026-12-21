from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_vendored_plugin_sdk_and_converters_match_canonical_sources() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "sync_vendor.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    assert "up to date" in result.stdout
