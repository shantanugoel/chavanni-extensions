#!/usr/bin/env python3
"""Copy canonical SDK/package sources into self-contained extension snapshots."""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Snapshot folders are copied verbatim by the runner, so every dependency they import at
# runtime must live inside the plugin folder. Keep canonical sources here and commit the copies.
VENDORED: dict[str, tuple[str, ...]] = {
    "src/chavanni_ext": (
        "extensions/mail-fetcher/vendor/chavanni_ext",
        "extensions/corp-action-proposer/vendor/chavanni_ext",
        "extensions/push-cli/vendor/chavanni_ext",
    ),
    "extensions/converters/src/chavanni_ext_converters": (
        "extensions/push-cli/vendor/chavanni_ext_converters",
    ),
}


def _python_files(base: Path) -> dict[str, bytes]:
    if not base.is_dir():
        return {}
    return {
        path.relative_to(base).as_posix(): path.read_bytes()
        for path in sorted(base.rglob("*.py"))
        if "__pycache__" not in path.parts
    }


def check(root: Path = ROOT) -> list[str]:
    errors: list[str] = []
    for source_rel, destinations in VENDORED.items():
        expected = _python_files(root / source_rel)
        for dest_rel in destinations:
            dest = root / dest_rel
            actual = _python_files(dest)
            for name in sorted(expected.keys() - actual.keys()):
                errors.append(f"{dest_rel}/{name}: missing (run scripts/sync_vendor.py)")
            for name in sorted(actual.keys() - expected.keys()):
                errors.append(f"{dest_rel}/{name}: unexpected stale file")
            for name in sorted(expected.keys() & actual.keys()):
                if actual[name] != expected[name]:
                    errors.append(f"{dest_rel}/{name}: stale (run scripts/sync_vendor.py)")
    return errors


def sync(root: Path = ROOT) -> int:
    changed = 0
    for source_rel, destinations in VENDORED.items():
        expected = _python_files(root / source_rel)
        for dest_rel in destinations:
            dest = root / dest_rel
            dest.mkdir(parents=True, exist_ok=True)
            for existing in sorted(dest.rglob("*.py")):
                rel = existing.relative_to(dest).as_posix()
                if rel not in expected:
                    existing.unlink()
                    changed += 1
            for name, content in expected.items():
                target = dest / name
                if target.is_file() and target.read_bytes() == content:
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
                changed += 1
            cache = dest / "__pycache__"
            if cache.exists():
                shutil.rmtree(cache, ignore_errors=True)
    return changed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Only verify vendored copies")
    args = parser.parse_args(argv)
    if args.check:
        errors = check()
        for error in errors:
            print(error, file=sys.stderr)
        if errors:
            return 1
        print("Vendored extension sources are up to date.")
        return 0
    changed = sync()
    print(f"Synced vendored extension sources ({changed} file(s) updated).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
