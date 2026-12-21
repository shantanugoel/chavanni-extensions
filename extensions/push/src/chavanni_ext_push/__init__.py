"""Push CLI and folder watcher extension (`chavanni-push`)."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from chavanni_ext.client import ChavanniClient, ChavanniError, file_retry_key

IGNORED_NAMES = {".DS_Store", "Thumbs.db"}
SKIP_DIRS = {"done", "failed"}


def _client(args: argparse.Namespace) -> ChavanniClient:
    url = args.url or os.environ.get("CHAVANNI_URL", "")
    token = args.token or os.environ.get("CHAVANNI_TOKEN", "")
    if not url or not token:
        raise SystemExit(
            "Set CHAVANNI_URL and CHAVANNI_TOKEN (or pass --url and --token). "
            "The owner creates the token in Settings → Connections."
        )
    return ChavanniClient(
        url,
        token,
        extension_id=args.extension_id
        or os.environ.get("CHAVANNI_EXTENSION_ID", "push-cli"),
        version=args.version or os.environ.get("CHAVANNI_EXTENSION_VERSION", "0.1.0"),
    )


def submit_one(
    client: ChavanniClient,
    path: Path,
    *,
    convert: str | None = None,
) -> dict[str, Any]:
    """Upload one file (or its converted standard statement) and return the receipt.

    With `convert` set, spreadsheets/CSVs are converted and submitted as standard statements;
    other file types (for example PDFs in the same watched folder) are submitted as files.
    """
    raw = path.read_bytes()
    convertible = path.suffix.lower() in (".csv", ".xlsx", ".xls")
    if convert and convertible:
        from chavanni_ext_converters import convert_file

        statement = convert_file(convert, path)
        return client.submit_statement(
            statement,
            retry_key=file_retry_key(raw, prefix=f"convert-{convert}"),
        )
    return client.submit_file(path.name, content=raw, retry_key=file_retry_key(raw))


def _print_receipt(receipt: dict[str, Any], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
        return
    status = receipt.get("status", "?")
    detail = receipt.get("detail") or ""
    error = receipt.get("error")
    line = f"{receipt.get('id', '?')}: {status}"
    if detail:
        line += f" — {detail}"
    if error:
        line += f" ({error})"
    print(line)


def _move_with_receipt(src: Path, folder: Path, receipt: dict[str, Any]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / src.name
    if dest.exists():
        stamp = time.strftime("%Y%m%d-%H%M%S")
        dest = folder / f"{src.stem}-{stamp}{src.suffix}"
    shutil.move(str(src), str(dest))
    sidecar = dest.with_name(dest.name + ".receipt.json")
    sidecar.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")


def _file_signature(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return (int(stat.st_size), int(stat.st_mtime_ns))


def _process_watch_file(
    client: ChavanniClient,
    path: Path,
    folder: Path,
    *,
    convert: str | None,
    expected_signature: tuple[int, int] | None = None,
) -> dict[str, Any] | None:
    try:
        receipt = submit_one(client, path, convert=convert)
    except ChavanniError as exc:
        if exc.status == 0 or exc.status >= 500:
            print(f"{path.name}: Chavanni unreachable, will retry ({exc})", file=sys.stderr)
            return None
        receipt = {
            "id": None,
            "status": "failed",
            "detail": "Could not deliver this file.",
            "error": str(exc),
        }
    except Exception as exc:  # noqa: BLE001 - keep watching other files
        receipt = {
            "id": None,
            "status": "failed",
            "detail": "Could not convert or read this file.",
            "error": str(exc),
        }
    if expected_signature is not None and _file_signature(path) != expected_signature:
        print(f"{path.name}: still changing, will retry", file=sys.stderr)
        return None
    status = str(receipt.get("status") or "")
    target = folder / ("failed" if status in ("failed", "rejected", "expired") else "done")
    _move_with_receipt(path, target, receipt)
    _print_receipt(receipt, as_json=False)
    return receipt


def watch_folder(
    client: ChavanniClient,
    folder: Path,
    *,
    interval: float = 5.0,
    convert: str | None = None,
    iterations: int | None = None,
) -> int:
    """Watch one folder, delivering new files once and moving them to done/ or failed/."""
    folder.mkdir(parents=True, exist_ok=True)
    delivered = 0
    loops = 0
    signatures: dict[Path, tuple[int, int]] = {}
    while iterations is None or loops < iterations:
        loops += 1
        for path in sorted(folder.iterdir()):
            if not path.is_file() or path.name in IGNORED_NAMES:
                continue
            if path.name.endswith(".receipt.json") or path.name.endswith(".tmp"):
                continue
            if path.suffix.lower() in (".part", ".crdownload"):
                continue
            signature = _file_signature(path)
            if signature is None:
                continue
            if signatures.get(path) != signature:
                # Wait for one unchanged poll so a file still being written is never submitted.
                signatures[path] = signature
                continue
            signatures.pop(path, None)
            receipt = _process_watch_file(
                client,
                path,
                folder,
                convert=convert,
                expected_signature=signature,
            )
            if receipt is not None:
                delivered += 1
        if iterations is not None and loops >= iterations:
            break
        time.sleep(interval)
    return delivered


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chavanni-push",
        description="Push statements to Chavanni, or watch a folder and deliver new files once.",
    )
    parser.add_argument("paths", nargs="+", help="Files to push, or one folder with --watch")
    parser.add_argument("--url", help="Chavanni URL (or CHAVANNI_URL)")
    parser.add_argument("--token", help="Extension token (or CHAVANNI_TOKEN)")
    parser.add_argument("--extension-id", default=None)
    parser.add_argument("--version", default=None)
    parser.add_argument("--json", action="store_true", help="Print receipts as JSON")
    parser.add_argument("--watch", action="store_true", help="Watch a folder for new files")
    parser.add_argument("--interval", type=float, default=5.0, help="Folder poll seconds")
    parser.add_argument(
        "--convert",
        choices=("zerodha", "groww"),
        help="Convert matching files to standard statements before submitting",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    client = _client(args)
    exit_code = 0
    try:
        if args.watch:
            folder = Path(args.paths[0])
            if len(args.paths) > 1:
                print("Only one folder can be watched at a time.", file=sys.stderr)
                return 2
            try:
                watch_folder(
                    client,
                    folder,
                    interval=float(args.interval),
                    convert=args.convert,
                )
            except KeyboardInterrupt:
                pass
            return 0
        for raw_path in args.paths:
            path = Path(raw_path)
            if not path.is_file():
                print(f"Not a file: {path}", file=sys.stderr)
                exit_code = 1
                continue
            try:
                receipt = submit_one(client, path, convert=args.convert)
                _print_receipt(receipt, as_json=args.json)
                if receipt.get("status") in ("failed", "rejected", "expired"):
                    exit_code = 1
            except (ChavanniError, OSError, ValueError) as exc:
                print(f"{path}: {exc}", file=sys.stderr)
                exit_code = 1
        return exit_code
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
