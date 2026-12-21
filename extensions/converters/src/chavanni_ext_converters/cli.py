"""`chavanni-convert` command: print a standard Chavanni statement for a broker export."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from chavanni_ext_converters import CONVERTERS, convert_file


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="chavanni-convert",
        description="Convert a broker export to the Chavanni standard statement JSON.",
    )
    parser.add_argument("source", choices=sorted(CONVERTERS))
    parser.add_argument("file")
    parser.add_argument("-o", "--output", help="Write JSON to this file instead of stdout")
    parser.add_argument(
        "--account-id",
        default=None,
        help="Broker client/account id (Groww; or set CHAVANNI_GROWW_ACCOUNT_ID)",
    )
    args = parser.parse_args(argv)
    try:
        statement = convert_file(
            args.source, Path(args.file), account_id=args.account_id
        )
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    text = json.dumps(statement, indent=2, ensure_ascii=False)
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
        print(f"Wrote standard statement to {args.output} ({len(statement['events'])} events).")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
