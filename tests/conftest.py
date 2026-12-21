from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _src in (
    ROOT / "src",
    ROOT / "extensions" / "push-cli" / "src",
    ROOT / "extensions" / "mail-fetcher" / "src",
    ROOT / "extensions" / "converters" / "src",
    ROOT / "extensions" / "corp-action-proposer" / "src",
):
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))
FIXTURES = ROOT / "extensions" / "converters" / "tests" / "fixtures"
