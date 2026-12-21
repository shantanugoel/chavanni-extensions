"""Runner CLI (full command set is added in Step 4)."""

from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    print("chavanni-runner is not available in this build yet.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
