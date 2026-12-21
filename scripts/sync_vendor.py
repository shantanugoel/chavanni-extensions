#!/usr/bin/env python3
"""Copy canonical SDK/package sources into self-contained extension snapshots."""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Canonical sources for packages that snapshots may need to vendor. Snapshot folders are copied
# verbatim by the runner, so every dependency they import at runtime must live inside the folder.
CANONICAL: dict[str, str] = {
    "chavanni_ext": "src/chavanni_ext",
    "chavanni_ext_converters": "extensions/converters/src/chavanni_ext_converters",
}


def _python_files(base: Path) -> dict[str, bytes]:
    if not base.is_dir():
        return {}
    return {
        path.relative_to(base).as_posix(): path.read_bytes()
        for path in sorted(base.rglob("*.py"))
        if "__pycache__" not in path.parts
    }


def _plugin_dirs(root: Path) -> list[Path]:
    base = root / "extensions"
    if not base.is_dir():
        return []
    return sorted(
        path
        for path in base.iterdir()
        if path.is_dir() and not path.name.startswith(".")
    )


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _plugin_imports(plugin: Path, package: str, source: Path) -> bool:
    candidates = [plugin / "run.py"]
    src_dir = plugin / "src"
    if src_dir.is_dir():
        candidates.extend(src_dir.rglob("*.py"))
    for path in candidates:
        if not path.is_file() or path.is_symlink() or _inside(path, source):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("import "):
                modules = [
                    part.strip().split(" as ", 1)[0].strip()
                    for part in stripped[7:].split(",")
                ]
                if any(
                    module == package or module.startswith(package + ".")
                    for module in modules
                ):
                    return True
            elif stripped.startswith("from "):
                module = stripped[5:].split(" import ", 1)[0].strip()
                if module == package or module.startswith(package + "."):
                    return True
    return False


def _targets(root: Path) -> list[tuple[Path, Path]]:
    """Return (canonical source, destination vendor package) pairs for this checkout."""
    targets: dict[Path, Path] = {}
    for plugin in _plugin_dirs(root):
        for package, source_rel in CANONICAL.items():
            source = root / source_rel
            if not source.is_dir() or _inside(source, plugin):
                continue
            destination = plugin / "vendor" / package
            if destination.is_dir() or _plugin_imports(plugin, package, source):
                targets[destination] = source
    return [(source, destination) for destination, source in sorted(targets.items())]


def check(root: Path = ROOT) -> list[str]:
    errors: list[str] = []
    for source, destination in _targets(root):
        dest_rel = destination.relative_to(root).as_posix()
        expected = _python_files(source)
        actual = _python_files(destination)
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
    for source, destination in _targets(root):
        expected = _python_files(source)
        destination.mkdir(parents=True, exist_ok=True)
        for existing in sorted(destination.rglob("*.py")):
            rel = existing.relative_to(destination).as_posix()
            if rel not in expected:
                existing.unlink()
                changed += 1
        for name, content in expected.items():
            target = destination / name
            if target.is_file() and target.read_bytes() == content:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            changed += 1
        cache = destination / "__pycache__"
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
