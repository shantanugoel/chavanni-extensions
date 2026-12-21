"""Bundled first-party marketplace catalogue, validation and CLI."""

from __future__ import annotations

import argparse
import json
import os
import stat
import sys
import tomllib
from importlib import metadata, resources
from pathlib import Path
from typing import Any


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def bundled_root() -> Path | None:
    """Directory holding bundled marketplace/extensions inside an installed wheel, if present."""
    try:
        base = resources.files("chavanni_marketplace").joinpath("bundled")
        # Traversable may not be a concrete Path; only use it when it is.
        candidate = Path(str(base))
        if candidate.is_dir():
            return candidate
    except Exception:  # noqa: BLE001
        pass
    return None


def marketplace_root() -> Path:
    return _root()


def _root() -> Path:
    installed = bundled_root()
    if installed is not None and (
        (installed / "chavanni-marketplace.json").is_file()
        or (installed / "marketplace.json").is_file()
    ):
        return installed
    return _repo_root()


def _marketplace_path() -> Path:
    root = _root()
    path = root / "chavanni-marketplace.json"
    if path.is_file():
        return path
    return root / "marketplace.json"


def _safe_plugin_folder(root: Path, rel: str, plugin_id: str) -> tuple[Path | None, list[str]]:
    if not rel or rel.startswith("/") or "\\" in rel or rel.startswith("~"):
        return None, [f"{plugin_id}: path must be relative and inside the marketplace ({rel!r})"]
    parts = Path(rel).parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        return None, [f"{plugin_id}: path must stay inside the marketplace ({rel!r})"]
    current = root
    for part in parts:
        current = current / part
        if current.is_symlink():
            return None, [f"{plugin_id}: path must not contain symbolic links ({rel!r})"]
    try:
        resolved = current.resolve()
        if root.resolve() not in resolved.parents and resolved != root.resolve():
            return None, [f"{plugin_id}: path must be a directory inside the repository ({rel!r})"]
    except OSError as exc:
        return None, [f"{plugin_id}: could not resolve path {rel!r}: {exc}"]
    if not current.is_dir():
        return None, [f"{plugin_id}: path must be a directory inside the repository ({rel!r})"]
    return current, []


def _validate_tree_links(folder: Path, plugin_id: str) -> list[str]:
    errors: list[str] = []
    for base, dirs, files in os.walk(folder, followlinks=False):
        base_path = Path(base)
        for name in [*dirs, *files]:
            path = base_path / name
            rel = path.relative_to(folder).as_posix()
            try:
                info = os.lstat(path)
            except OSError as exc:
                errors.append(f"{plugin_id}: could not inspect {rel}: {exc}")
                continue
            if stat.S_ISLNK(info.st_mode):
                errors.append(f"{plugin_id}: symbolic links are not allowed in plugins ({rel})")
            elif not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                errors.append(f"{plugin_id}: special files are not allowed in plugins ({rel})")
    return errors


def load_marketplace() -> dict[str, Any]:
    path = _marketplace_path()
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != "chavanni-marketplace/1":
        raise ValueError("Unsupported marketplace index (expected schema chavanni-marketplace/1).")
    if not isinstance(data.get("plugins"), list):
        raise ValueError("Marketplace index plugins must be a list.")
    return data


def manifest_text(plugin_id: str) -> str:
    market = load_marketplace()
    for plugin in market.get("plugins", []):
        if plugin.get("id") == plugin_id:
            rel = plugin.get("path")
            if not isinstance(rel, str) or not rel:
                break
            path = _root() / rel / "chavanni-extension.toml"
            if path.is_file():
                return path.read_text(encoding="utf-8")
            break
    raise KeyError(f"Unknown plugin id '{plugin_id}'")


def _marketplace_index_for_validation(root: Path) -> tuple[Path, str | None]:
    for name in ("chavanni-marketplace.json", "marketplace.json"):
        path = root / name
        if path.is_symlink():
            return path, "marketplace index must not be a symbolic link"
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            return path, f"marketplace index is unreadable: {exc}"
        if not stat.S_ISREG(info.st_mode):
            return path, "marketplace index must be a regular file"
        return path, None
    return root / "chavanni-marketplace.json", None


def validate_catalogue(repo_root: Path | None = None) -> list[str]:
    root = repo_root or _root()
    repo = repo_root or _repo_root()
    errors: list[str] = []
    if root.is_symlink():
        return ["marketplace root must not be a symbolic link"]
    try:
        if not root.is_dir():
            return ["marketplace root is not a directory"]
    except OSError as exc:
        return [f"marketplace root is unreadable: {exc}"]
    market_path, index_error = _marketplace_index_for_validation(root)
    if index_error:
        return [index_error]
    try:
        market = json.loads(market_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return [f"marketplace index: {exc}"]
    if not isinstance(market, dict) or market.get("schema") != "chavanni-marketplace/1":
        errors.append("marketplace index: schema must be chavanni-marketplace/1")
    if not isinstance(market, dict):
        return errors
    scripts: set[str] = set()
    pyproject = repo / "pyproject.toml"
    if pyproject.is_file():
        try:
            project = tomllib.loads(pyproject.read_text(encoding="utf-8"))
            if not isinstance(project, dict):
                return [*errors, "pyproject.toml must be a TOML table"]
            scripts = set((project.get("project", {}).get("scripts") or {}).keys())
        except Exception as exc:  # noqa: BLE001
            return [*errors, f"pyproject.toml: {exc}"]
    if not scripts:
        try:
            scripts = {
                ep.name
                for ep in metadata.entry_points(group="console_scripts")
            }
        except Exception:  # noqa: BLE001
            scripts = set()
    seen: set[str] = set()
    plugins = market.get("plugins")
    if not isinstance(plugins, list) or not plugins:
        errors.append("marketplace: plugins must be a non-empty list")
        plugins = []
    for entry in plugins:
        if not isinstance(entry, dict):
            errors.append("marketplace plugin entry must be an object")
            continue
        pid = str(entry.get("id") or "")
        version = str(entry.get("version") or "")
        rel = str(entry.get("path") or "")
        plugin_name = entry.get("name")
        if not isinstance(plugin_name, str) or not plugin_name.strip():
            errors.append(f"{pid or 'plugin'}: marketplace entry needs a non-empty name")
        if not pid or pid in seen:
            errors.append(f"duplicate or empty plugin id '{pid}'")
        seen.add(pid)
        folder, path_errors = _safe_plugin_folder(root, rel, pid)
        if folder is None:
            errors.extend(path_errors)
            continue
        tree_errors = _validate_tree_links(folder, pid)
        if tree_errors:
            errors.extend(tree_errors)
            continue
        manifest_path = folder / "chavanni-extension.toml"
        runner_path = folder / "runner.json"
        if not manifest_path.is_file():
            errors.append(f"{pid}: missing {manifest_path}")
            continue
        if not runner_path.is_file():
            errors.append(f"{pid}: missing {runner_path}")
            continue
        try:
            manifest = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{pid}: invalid manifest TOML: {exc}")
            continue
        if not isinstance(manifest, dict):
            errors.append(f"{pid}: manifest TOML must be a table")
            continue
        if manifest.get("id") != pid:
            errors.append(f"{pid}: manifest id is {manifest.get('id')!r}")
        if manifest.get("version") != version:
            errors.append(f"{pid}: manifest version {manifest.get('version')!r} != marketplace {version!r}")
        if manifest.get("contract") != "chavanni/1":
            errors.append(f"{pid}: contract must be chavanni/1")
        try:
            meta = json.loads(runner_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{pid}: invalid runner.json: {exc}")
            continue
        if not isinstance(meta, dict):
            errors.append(f"{pid}: runner.json must contain an object")
            continue
        if meta.get("schema") != "chavanni-runner-plugin/1":
            errors.append(f"{pid}: runner.json schema must be chavanni-runner-plugin/1")
        mode = meta.get("mode")
        if mode not in ("service", "tool"):
            errors.append(f"{pid}: runner.json mode must be service or tool")
        cmd = meta.get("command")
        if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) and x for x in cmd):
            errors.append(f"{pid}: runner.json command must be a non-empty string list")
        elif cmd[0] in ("python", "python3"):
            if len(cmd) < 2 or cmd[1].startswith(("-", "/")) or ".." in Path(cmd[1]).parts:
                errors.append(f"{pid}: interpreter command needs a relative snapshot script")
            elif not (folder / cmd[1]).is_file():
                errors.append(f"{pid}: interpreted script {cmd[1]!r} is missing from the plugin folder")
        elif scripts and cmd[0] not in scripts:
            errors.append(f"{pid}: command {cmd[0]!r} is not a registered console script")
        if mode == "tool":
            usage = meta.get("usage")
            if not isinstance(usage, str) or not usage.strip():
                errors.append(f"{pid}: tool runner.json needs a non-empty usage string")
        env = meta.get("env")
        if not isinstance(env, list) or not all(isinstance(x, str) and x for x in env):
            errors.append(f"{pid}: runner.json env must be a string list")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="chavanni-extensions",
        description="List or read bundled Chavanni extension manifests.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="List bundled extensions")
    p_manifest = sub.add_parser("manifest", help="Print a bundled extension manifest TOML")
    p_manifest.add_argument("id")
    p_validate = sub.add_parser("validate", help="Validate a marketplace directory or the bundled one")
    p_validate.add_argument("directory", nargs="?", help="Marketplace root (default: bundled/current)")
    args = parser.parse_args(argv)
    if args.command == "validate":
        errors = validate_catalogue(Path(args.directory).expanduser() if args.directory else None)
        for err in errors:
            print(err, file=sys.stderr)
        return 1 if errors else 0
    if args.command == "manifest":
        try:
            print(manifest_text(args.id), end="")
        except KeyError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        return 0
    market = load_marketplace()
    for plugin in market.get("plugins", []):
        print(f"{plugin['id']}\t{plugin['version']}\t{plugin['name']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
