"""Marketplace snapshots and plugin installation for chavanni-runner."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from chavanni_ext import catalogue
from chavanni_runner.store import RunnerError, RunnerStore, clean_id, utc_now

MARKETPLACE_SCHEMA = "chavanni-marketplace/1"
PLUGIN_META_SCHEMA = "chavanni-runner-plugin/1"
BUNDLED_NAME = "bundled"
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_ENV_RE = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")
_RESERVED_ENV = frozenset(
    {
        "CHAVANNI_URL",
        "CHAVANNI_TOKEN",
        "CHAVANNI_EXTENSION_ID",
        "CHAVANNI_EXTENSION_VERSION",
        "PATH",
        "HOME",
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "DYLD_INSERT_LIBRARIES",
        "DYLD_LIBRARY_PATH",
        "PYTHONPATH",
        "PYTHONHOME",
        "PYTHONSTARTUP",
        "NODE_OPTIONS",
        "PERL5LIB",
        "RUBYLIB",
    }
)
_SKIP_COPY_NAMES = frozenset({".git", "__pycache__", ".pytest_cache"})
_DENIED_ENV_PREFIXES = (
    "LD_",
    "DYLD_",
    "PYTHON",
    "GIT_",
    "PERL",
    "RUBY",
    "NODE_",
    "BASH_",
    "SSH_",
)
_DENIED_ENV_NAMES = frozenset(
    {
        "GCONV_PATH",
        "GLIBC_TUNABLES",
        "ENV",
        "LOCPATH",
        "NLSPATH",
        "HOSTALIASES",
        "MALLOC_TRACE",
        "RESOURCE_NAME",
        "SHELL",
        "IFS",
        "CDPATH",
        "PROMPT_COMMAND",
    }
)


def _utc() -> str:
    return utc_now()


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    offset = 0
    while offset < len(view):
        written = os.write(fd, view[offset:])
        if written <= 0:
            raise OSError("short write while copying extension file")
        offset += written


def _copy_tree_fd(src_fd: int, dest_fd: int) -> None:
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | nofollow
    for name in sorted(os.listdir(src_fd)):
        if name in _SKIP_COPY_NAMES or name.endswith(".pyc") or name in (".", ".."):
            continue
        try:
            info = os.stat(name, dir_fd=src_fd, follow_symlinks=False)
        except OSError as exc:
            raise RunnerError(f"Could not stat extension source entry {name}: {exc}") from exc
        mode = stat.S_IMODE(info.st_mode)
        if stat.S_ISLNK(info.st_mode):
            raise RunnerError(f"Refusing symbolic link in extension source: {name}")
        if stat.S_ISDIR(info.st_mode):
            try:
                os.mkdir(name, 0o700, dir_fd=dest_fd)
                src_child = os.open(name, dir_flags, dir_fd=src_fd)
                try:
                    dest_child = os.open(name, dir_flags, dir_fd=dest_fd)
                    try:
                        _copy_tree_fd(src_child, dest_child)
                    finally:
                        os.close(dest_child)
                finally:
                    os.close(src_child)
            except RunnerError:
                raise
            except OSError as exc:
                raise RunnerError(f"Could not copy extension directory {name}: {exc}") from exc
        elif stat.S_ISREG(info.st_mode):
            src_file = None
            dest_file = None
            try:
                src_file = os.open(name, os.O_RDONLY | nofollow, dir_fd=src_fd)
                opened = os.fstat(src_file)
                if not stat.S_ISREG(opened.st_mode):
                    raise RunnerError(f"Refusing non-regular extension file: {name}")
                dest_mode = 0o600 | (stat.S_IMODE(opened.st_mode) & 0o100)
                dest_file = os.open(
                    name,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow,
                    dest_mode,
                    dir_fd=dest_fd,
                )
                while True:
                    chunk = os.read(src_file, 65536)
                    if not chunk:
                        break
                    _write_all(dest_file, chunk)
                os.fsync(dest_file)
            except RunnerError:
                raise
            except OSError as exc:
                raise RunnerError(f"Could not copy extension file {name}: {exc}") from exc
            finally:
                if dest_file is not None:
                    os.close(dest_file)
                if src_file is not None:
                    os.close(src_file)
        else:
            raise RunnerError(f"Refusing non-regular file in extension source: {name}")


def _safe_copy_tree(src: Path, dest: Path) -> None:
    """Copy a directory tree using descriptor-relative IO; reject links/special files."""
    if src.is_symlink() or not src.is_dir():
        raise RunnerError(f"Plugin/marketplace source is not a real directory: {src}")
    if dest.is_symlink():
        raise RunnerError("Refusing to write through a symbolic link.")
    dest.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(dest, 0o700)
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | nofollow
    try:
        src_fd = os.open(src, dir_flags)
    except OSError as exc:
        raise RunnerError(f"Could not open extension source {src}: {exc}") from exc
    try:
        dest_fd = os.open(dest, dir_flags)
    except OSError as exc:
        os.close(src_fd)
        raise RunnerError(f"Could not open install destination {dest}: {exc}") from exc
    try:
        _copy_tree_fd(src_fd, dest_fd)
    finally:
        os.close(dest_fd)
        os.close(src_fd)


def _validate_tree_no_links(root: Path) -> None:
    """Reject symlinks/special files anywhere in a fetched marketplace snapshot."""
    if root.is_symlink() or not root.is_dir():
        raise RunnerError(f"Marketplace snapshot is not a real directory: {root}")
    for base, dirs, files in os.walk(root, followlinks=False, onerror=lambda err: (_ for _ in ()).throw(RunnerError(str(err)))):
        base_path = Path(base)
        for name in [*dirs, *files]:
            path = base_path / name
            try:
                info = os.lstat(path)
            except OSError as exc:
                raise RunnerError(f"Could not inspect marketplace entry {name}: {exc}") from exc
            if stat.S_ISLNK(info.st_mode):
                raise RunnerError(f"Symbolic link is not allowed in marketplace: {name}")
            if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                raise RunnerError(f"Special file is not allowed in marketplace: {name}")
        # Do not descend into git metadata (already removed for git snapshots).
        dirs[:] = [d for d in dirs if d not in _SKIP_COPY_NAMES]


def _redact_source(source: str) -> str:
    text = re.sub(r"(https?://)[^/@\s]+@", r"\1***@", str(source))
    return re.sub(r"(?i)(token|password|secret)=([^&\s]+)", r"\1=***", text)



def _rel_inside(root: Path, rel: object) -> Path:
    if not isinstance(rel, str) or not rel.strip():
        raise RunnerError("Path must be a non-empty relative path.")
    if "\x00" in rel:
        raise RunnerError("Path contains a NUL byte.")
    if rel.startswith("/") or "\\" in rel or rel.startswith("~"):
        raise RunnerError(f"Path must be relative and inside the marketplace: {rel!r}")
    parts = Path(rel).parts
    if any(part in ("..", "") for part in parts):
        raise RunnerError(f"Path escapes the marketplace: {rel!r}")
    current = root
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise RunnerError(f"Symbolic links are not allowed in marketplace paths: {rel!r}")
    try:
        resolved = current.resolve()
        root_resolved = root.resolve()
    except OSError as exc:
        raise RunnerError(f"Could not resolve path {rel!r}: {exc}") from exc
    if resolved != root_resolved and root_resolved not in resolved.parents:
        raise RunnerError(f"Path escapes the marketplace: {rel!r}")
    return current


def _validate_env_name(name: object) -> str:
    text = str(name or "")
    if (
        not _ENV_RE.match(text)
        or text in _RESERVED_ENV
        or text in _DENIED_ENV_NAMES
        or text.startswith(_DENIED_ENV_PREFIXES)
    ):
        raise RunnerError(
            f"Unsupported/unsafe environment variable name in runner.json: {text!r}"
        )
    return text


def _plugin_digest(folder: Path) -> str:
    """Digest plugin tree using the same skip/exec normalization as safe copying."""
    h = hashlib.sha256()
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | nofollow
    try:
        root_fd = os.open(folder, dir_flags)
    except OSError as exc:
        raise RunnerError(f"Could not open plugin folder {folder}: {exc}") from exc

    def walk(fd: int, rel: str) -> None:
        for name in sorted(os.listdir(fd)):
            if name in _SKIP_COPY_NAMES or name.endswith(".pyc") or name in (".", ".."):
                continue
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            child_rel = f"{rel}/{name}" if rel else name
            if stat.S_ISLNK(info.st_mode):
                raise RunnerError(f"Symbolic link in plugin folder: {child_rel}")
            if stat.S_ISDIR(info.st_mode):
                h.update(
                    b"D"
                    + len(child_rel).to_bytes(8, "big")
                    + child_rel.encode("utf-8", "surrogateescape")
                )
                child_fd = os.open(name, dir_flags, dir_fd=fd)
                try:
                    walk(child_fd, child_rel)
                finally:
                    os.close(child_fd)
            elif stat.S_ISREG(info.st_mode):
                h.update(
                    b"F"
                    + len(child_rel).to_bytes(8, "big")
                    + child_rel.encode("utf-8", "surrogateescape")
                    + (b"x" if stat.S_IMODE(info.st_mode) & 0o100 else b"-")
                )
                file_fd = os.open(name, os.O_RDONLY | nofollow, dir_fd=fd)
                try:
                    opened = os.fstat(file_fd)
                    if not stat.S_ISREG(opened.st_mode):
                        raise RunnerError(f"Non-regular plugin file: {child_rel}")
                    h.update(int(opened.st_size).to_bytes(8, "big"))
                    remaining = opened.st_size
                    while remaining > 0:
                        chunk = os.read(file_fd, min(65536, remaining))
                        if not chunk:
                            raise RunnerError(f"Short read while hashing plugin file: {child_rel}")
                        h.update(chunk)
                        remaining -= len(chunk)
                finally:
                    os.close(file_fd)
            else:
                raise RunnerError(f"Special file in plugin folder: {child_rel}")

    try:
        walk(root_fd, "")
    except OSError as exc:
        raise RunnerError(f"Could not read plugin folder {folder}: {exc}") from exc
    finally:
        os.close(root_fd)
    return h.hexdigest()


def _validate_plugin_folder(root: Path, entry: dict[str, Any]) -> dict[str, Any]:
    pid = str(entry.get("id") or "")
    name = entry.get("name")
    version = str(entry.get("version") or "")
    description = entry.get("description", "")
    if not pid or not name or not isinstance(name, str) or len(name) > 200:
        raise RunnerError(f"Plugin entry {pid!r} needs id and name.")
    if not version or len(version) > 40:
        raise RunnerError(f"Plugin {pid!r} needs a version.")
    if not isinstance(description, str) or len(description) > 1000:
        raise RunnerError(f"Plugin {pid!r} description must be text.")
    rel = entry.get("path")
    folder = _rel_inside(root, rel)
    if not folder.is_dir():
        raise RunnerError(f"Plugin {pid!r} path is not a directory: {rel!r}")
    manifest_path = folder / "chavanni-extension.toml"
    runner_path = folder / "runner.json"
    for path in (manifest_path, runner_path):
        if path.is_symlink() or not path.is_file():
            raise RunnerError(f"Plugin {pid!r} is missing {path.name}.")
    try:
        manifest = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise RunnerError(f"Plugin {pid!r} manifest is invalid: {exc}") from exc
    if not isinstance(manifest, dict):
        raise RunnerError(f"Plugin {pid!r} manifest must be a TOML table.")
    if manifest.get("id") != pid:
        raise RunnerError(f"Plugin {pid!r} manifest id is {manifest.get('id')!r}.")
    if str(manifest.get("version") or "") != version:
        raise RunnerError(f"Plugin {pid!r} manifest version does not match marketplace.")
    if manifest.get("contract") != "chavanni/1":
        raise RunnerError(f"Plugin {pid!r} manifest contract must be chavanni/1.")
    try:
        meta = json.loads(runner_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise RunnerError(f"Plugin {pid!r} runner.json is invalid: {exc}") from exc
    if not isinstance(meta, dict) or meta.get("schema") != PLUGIN_META_SCHEMA:
        raise RunnerError(f"Plugin {pid!r} runner.json schema must be {PLUGIN_META_SCHEMA}.")
    mode = meta.get("mode")
    if mode not in ("service", "tool"):
        raise RunnerError(f"Plugin {pid!r} runner.json mode must be service or tool.")
    cmd = meta.get("command")
    if (
        not isinstance(cmd, list)
        or not cmd
        or not all(isinstance(x, str) and x.strip() for x in cmd)
    ):
        raise RunnerError(f"Plugin {pid!r} command must be a non-empty string list.")
    first = cmd[0]
    if first.startswith("/") or "\\" in first or ".." in Path(first).parts:
        raise RunnerError(f"Plugin {pid!r} command must not use an absolute/escaping path.")
    if "/" in first:
        executable = _rel_inside(folder, first)
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise RunnerError(f"Plugin {pid!r} relative command is not executable: {first}")
    env_raw = meta.get("env", [])
    if not isinstance(env_raw, list) or not all(isinstance(x, str) for x in env_raw):
        raise RunnerError(f"Plugin {pid!r} env must be a list of variable names.")
    env = [_validate_env_name(x) for x in env_raw]
    usage = meta.get("usage")
    if mode == "tool" and (not isinstance(usage, str) or not usage.strip()):
        raise RunnerError(f"Tool plugin {pid!r} needs a non-empty usage string.")
    if usage is not None and not isinstance(usage, str):
        raise RunnerError(f"Plugin {pid!r} usage must be text.")
    return {
        "id": pid,
        "name": str(name),
        "version": version,
        "description": description,
        "path": folder,
        "manifest_path": manifest_path,
        "manifest_toml": manifest_path.read_text(encoding="utf-8"),
        "runner_path": runner_path,
        "mode": mode,
        "command": list(cmd),
        "env": env,
        "usage": usage,
        "digest": _plugin_digest(folder),
    }


def _validate_marketplace_root(
    root: Path, *, require_canonical_name: bool = True
) -> dict[str, Any]:
    if root.is_symlink() or not root.is_dir():
        raise RunnerError(f"Marketplace source is not a real directory: {root}")
    index_path = root / "chavanni-marketplace.json"
    if not index_path.is_file() and not require_canonical_name:
        index_path = root / "marketplace.json"
    if index_path.is_symlink() or not index_path.is_file():
        raise RunnerError("Marketplace is missing chavanni-marketplace.json.")
    try:
        raw = index_path.read_text(encoding="utf-8")
        if len(raw) > 2_000_000:
            raise RunnerError("Marketplace index is too large.")
        index = json.loads(raw)
    except RunnerError:
        raise
    except (OSError, ValueError) as exc:
        raise RunnerError(f"Marketplace index is invalid: {exc}") from exc
    if not isinstance(index, dict) or index.get("schema") != MARKETPLACE_SCHEMA:
        raise RunnerError(f"Marketplace index schema must be {MARKETPLACE_SCHEMA}.")
    marketplace_name = index.get("name")
    if not isinstance(marketplace_name, str) or not marketplace_name.strip():
        raise RunnerError("Marketplace index needs a name.")
    entries = index.get("plugins")
    if not isinstance(entries, list) or not entries:
        raise RunnerError("Marketplace index plugins must be a non-empty list.")
    plugins: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise RunnerError("Marketplace plugin entries must be objects.")
        pid = str(entry.get("id") or "")
        if not pid or not _NAME_RE.match(pid) or pid in seen:
            raise RunnerError(f"Invalid or duplicate plugin id in marketplace: {pid!r}.")
        seen.add(pid)
        plugin = _validate_plugin_folder(root, entry)
        plugin["marketplace_index"] = index
        plugins.append(plugin)
    return {"root": root, "index": index, "plugins": plugins}


def _bundled_marketplace() -> dict[str, Any]:
    root = catalogue.marketplace_root()
    data = _validate_marketplace_root(root, require_canonical_name=False)
    return {
        "name": BUNDLED_NAME,
        "title": str(data["index"].get("name") or "Bundled"),
        "description": str(data["index"].get("description") or ""),
        "source": "bundled",
        "kind": "bundled",
        "updated_at": None,
        "spec": data,
    }


def _custom_marketplace_spec(store: RunnerStore, rec: dict[str, Any]) -> dict[str, Any]:
    name = str(rec.get("name") or "")
    cache = _safe_path_under(
        store.home / "marketplaces", [name, "snapshot"], label="Marketplace snapshot"
    )
    if cache.is_symlink() or not cache.is_dir():
        raise RunnerError(f"Marketplace '{name}' snapshot is missing.")
    return _validate_marketplace_root(cache, require_canonical_name=True)


def _all_marketplaces_locked(store: RunnerStore, state: dict[str, Any]) -> list[dict[str, Any]]:
    result = [_bundled_marketplace()]
    for rec in state.get("marketplaces", []):
        if not isinstance(rec, dict):
            continue
        spec = _custom_marketplace_spec(store, rec)
        result.append(
            {
                "name": str(rec["name"]),
                "title": str(spec["index"].get("name") or rec["name"]),
                "description": str(spec["index"].get("description") or ""),
                "source": str(rec.get("source") or ""),
                "kind": str(rec.get("kind") or "path"),
                "updated_at": rec.get("updated_at"),
                "spec": spec,
            }
        )
    return result


def list_marketplaces(store: RunnerStore) -> list[dict[str, Any]]:
    with store._file_lock():
        state = store._load_locked()
        out = []
        for entry in _all_marketplaces_locked(store, state):
            item = {k: v for k, v in entry.items() if k != "spec"}
            item["plugin_count"] = len(entry["spec"]["plugins"])
            out.append(item)
        return out


def _all_plugins_locked(store: RunnerStore, state: dict[str, Any]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    seen: dict[str, str] = {}
    installed = {
        str(p["id"]): p for p in state.get("plugins", []) if isinstance(p, dict)
    }
    for market in _all_marketplaces_locked(store, state):
        mname = market["name"]
        for plugin in market["spec"]["plugins"]:
            pid = plugin["id"]
            if pid in seen:
                raise RunnerError(
                    f"Plugin id '{pid}' is provided by both '{seen[pid]}' and '{mname}'. "
                    "Remove the conflicting marketplace or plugin."
                )
            seen[pid] = mname
            inst = installed.get(pid)
            item = {
                "id": pid,
                "name": plugin["name"],
                "version": plugin["version"],
                "description": plugin["description"],
                "marketplace": mname,
                "marketplace_title": market["title"],
                "mode": plugin["mode"],
                "command": plugin["command"],
                "env": plugin["env"],
                "usage": plugin["usage"],
                "manifest_toml": plugin["manifest_toml"],
                "digest": plugin["digest"],
                "bundled": mname == BUNDLED_NAME,
                "installed": bool(
                    inst
                    and inst.get("marketplace") == mname
                    and str(inst.get("version")) == plugin["version"]
                    and str(inst.get("digest")) == plugin["digest"]
                ),
                "installed_version": inst.get("version") if inst else None,
                "upgrade_available": bool(
                    inst
                    and (
                        str(inst.get("version")) != plugin["version"]
                        or str(inst.get("digest")) != plugin["digest"]
                    )
                ),
            }
            entries.append(item)
    return entries


def list_plugins(store: RunnerStore) -> list[dict[str, Any]]:
    with store._file_lock():
        state = store._load_locked()
        return _all_plugins_locked(store, state)


def installed_plugins(store: RunnerStore) -> list[dict[str, Any]]:
    with store._file_lock():
        state = store._load_locked()
        out = []
        for rec in state.get("plugins", []):
            if isinstance(rec, dict):
                item = dict(rec)
                item["absolute_path"] = str(_plugin_record_path(store, rec))
                out.append(item)
        return out


def _safe_path_under(base: Path, parts: list[str], *, label: str) -> Path:
    current = base
    if base.is_symlink():
        raise RunnerError(f"{label} base must not be a symbolic link.")
    for part in parts:
        if part in ("", ".", "..") or "/" in part or "\\" in part:
            raise RunnerError(f"{label} path contains an unsafe component.")
        current = current / part
        if current.is_symlink():
            raise RunnerError(f"{label} path must not contain symbolic links.")
    return current


def _plugin_record_path(store: RunnerStore, record: dict[str, Any]) -> Path:
    rel = str(record.get("path") or "")
    if not rel or rel.startswith("/"):
        raise RunnerError("Installed plugin path is invalid.")
    parts = Path(rel).parts
    expected_parent = store.plugin_dir(
        str(record.get("id") or ""),
        str(record.get("version") or ""),
        str(record.get("digest") or ""),
    )
    try:
        expected_rel = expected_parent.relative_to(store.home)
    except ValueError as exc:
        raise RunnerError("Installed plugin path is invalid.") from exc
    if parts != expected_rel.parts:
        raise RunnerError("Installed plugin path does not match its recorded identity.")
    plugins_root = store.home / "plugins"
    path = _safe_path_under(plugins_root, list(parts[1:]), label="Plugin snapshot")
    if not path.is_dir():
        raise RunnerError("Installed plugin snapshot is missing.")
    return path


def _safe_remove_plugin_snapshot(store: RunnerStore, record: dict[str, Any]) -> None:
    path = _plugin_record_path(store, record)
    if path.is_symlink():
        raise RunnerError("Refusing to remove a symbolic linked plugin snapshot.")
    shutil.rmtree(path)
    parent = path.parent
    if (
        parent != store.home / "plugins"
        and parent.name == str(record.get("id"))
        and parent.is_dir()
        and not parent.is_symlink()
    ):
        try:
            parent.rmdir()
        except OSError:
            pass


def plugin_directory(store: RunnerStore, record: dict[str, Any]) -> Path:
    return _plugin_record_path(store, record)


def _detect_source(source: str) -> str:
    text = source.strip()
    if not text:
        raise RunnerError("Marketplace source is required (local path or git URL).")
    if text.startswith("https://") or text.startswith("ssh://") or text.startswith("git@"):
        return "git"
    path = Path(text).expanduser()
    if path.is_absolute() or path.exists() or meaning_looks_like_path(text):
        return "path"
    raise RunnerError(
        "Marketplace source must be an existing local directory or an https/ssh git URL."
    )


def meaning_looks_like_path(text: str) -> bool:
    return text.startswith(".") or "/" in text or os.sep in text


def _stage_marketplace_source(store: RunnerStore, source: str, kind: str, staging: Path) -> None:
    if kind == "path":
        path = Path(source).expanduser()
        if path.is_symlink():
            raise RunnerError("Marketplace source path must not be a symbolic link.")
        if not path.is_dir():
            raise RunnerError(f"Marketplace source directory was not found: {path}")
        _safe_copy_tree(path, staging)
        _validate_tree_no_links(staging)
        return
    # git clone into a clean temporary directory; no shell, no submodules, no prompt.
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    if "://" in source:
        scheme = source.split("://", 1)[0].lower()
        authority = source.split("://", 1)[1].split("/", 1)[0]
        if scheme in ("http", "https") and "@" in authority:
            raise RunnerError(
                "Do not put credentials in a marketplace URL; use a credential helper instead."
            )
    env = {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "true",
        "SSH_ASKPASS": "true",
        "SSH_ASKPASS_REQUIRE": "force",
        "GIT_SSH_COMMAND": "ssh -o BatchMode=yes",
    }
    raw = staging.with_name(staging.name + ".clone")
    if raw.exists():
        shutil.rmtree(raw, ignore_errors=True)
    if not staging.parent.exists():
        staging.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(staging.parent, 0o700)
    try:
        proc = subprocess.run(
            [
                "git",
                "clone",
                "--depth",
                "1",
                "--no-recurse-submodules",
                "--",
                source,
                str(raw),
            ],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError) as exc:
        detail = _redact_source(str(exc))[:500]
        raise RunnerError(f"Could not fetch marketplace: {detail}") from exc
    try:
        if proc.returncode != 0:
            detail = _redact_source(
                (proc.stderr or proc.stdout or "git clone failed").strip()[-500:]
            )
            detail = detail.replace(source, _redact_source(source))
            raise RunnerError(f"Could not fetch marketplace: {detail}")
        git_dir = raw / ".git"
        if git_dir.is_symlink():
            raise RunnerError("Refusing symbolic link .git directory in marketplace clone.")
        if git_dir.is_dir():
            shutil.rmtree(git_dir)
        _validate_tree_no_links(raw)
        _safe_copy_tree(raw, staging)
        _validate_tree_no_links(staging)
    finally:
        if raw.exists():
            shutil.rmtree(raw, ignore_errors=True)


def _validate_new_marketplace_against_state(
    store: RunnerStore,
    state: dict[str, Any],
    name: str,
    spec: dict[str, Any],
    *,
    replace_existing: bool = False,
) -> None:
    existing_specs: list[tuple[str, set[str]]] = [
        (BUNDLED_NAME, {p["id"] for p in _bundled_marketplace()["spec"]["plugins"]})
    ]
    for rec in state.get("marketplaces", []):
        if not isinstance(rec, dict):
            continue
        rec_name = str(rec["name"])
        if rec_name == name and not replace_existing:
            raise RunnerError(f"A marketplace named '{name}' already exists.")
        if rec_name == name and replace_existing:
            continue
        other = _custom_marketplace_spec(store, rec)
        existing_specs.append((rec_name, {p["id"] for p in other["plugins"]}))
    new_ids = {p["id"] for p in spec["plugins"]}
    for other_name, other_ids in existing_specs:
        conflict = sorted(new_ids & other_ids)
        if conflict:
            raise RunnerError(
                f"Plugin id(s) already provided by '{other_name}': {', '.join(conflict)}."
            )
    for plugin in state.get("plugins", []):
        if not isinstance(plugin, dict):
            continue
        pid = str(plugin.get("id") or "")
        source_market = str(plugin.get("marketplace") or "")
        if pid in new_ids and source_market != name:
            raise RunnerError(
                f"Plugin id '{pid}' is installed from '{source_market}' and cannot be "
                f"claimed by marketplace '{name}'."
            )


def add_marketplace(
    store: RunnerStore, name: str, source: str
) -> dict[str, Any]:
    clean = str(name or "").strip().lower()
    if not _NAME_RE.match(clean) or clean == BUNDLED_NAME:
        raise RunnerError(
            "Marketplace name must be lowercase letters, numbers, ._- (bundled is reserved)."
        )
    kind = _detect_source(source)
    if kind == "path":
        raw_path = Path(source).expanduser()
        if raw_path.is_symlink():
            raise RunnerError("Marketplace source path must not be a symbolic link.")
        if not raw_path.is_dir():
            raise RunnerError(f"Marketplace source directory was not found: {raw_path}")
        source = str(raw_path.resolve())
    # Copy/clone and validate outside the state lock so other runner operations stay responsive.
    staging = store.home / "marketplaces" / f".staging-{clean}-{secrets.token_hex(4)}"
    try:
        _stage_marketplace_source(store, source, kind, staging)
        spec = _validate_marketplace_root(staging, require_canonical_name=True)
        with store._file_lock():
            state = store._load_locked()
            if any(
                isinstance(r, dict) and str(r.get("name")) == clean
                for r in state.get("marketplaces", [])
            ):
                raise RunnerError(f"A marketplace named '{clean}' already exists.")
            _validate_new_marketplace_against_state(store, state, clean, spec)
            final = store.marketplace_cache(clean)
            if final.parent.is_symlink() or (store.home / "marketplaces").is_symlink():
                raise RunnerError("Refusing to use a symbolic link in the marketplaces folder.")
            final.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(final.parent, 0o700)
            if final.is_symlink():
                raise RunnerError("Refusing to replace a symbolic linked marketplace snapshot.")
            if final.exists():
                shutil.rmtree(final)
            os.replace(staging, final)
            now = _utc()
            rec = {
                "name": clean,
                "source": source.strip(),
                "kind": kind,
                "added_at": now,
                "updated_at": now,
            }
            state.setdefault("marketplaces", []).append(rec)
            try:
                store._save_locked(state)
            except BaseException:
                if final.is_dir() and not final.is_symlink():
                    shutil.rmtree(final, ignore_errors=True)
                raise
            return rec
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def update_marketplace(store: RunnerStore, name: str) -> dict[str, Any]:
    clean = str(name or "").strip().lower()
    snapshot_state = store.load()
    existing = next(
        (
            r
            for r in snapshot_state.get("marketplaces", [])
            if isinstance(r, dict) and str(r.get("name")) == clean
        ),
        None,
    )
    if existing is None:
        raise RunnerError(f"Marketplace '{clean}' was not found.")
    kind = str(existing.get("kind") or "path")
    source = str(existing.get("source") or "")
    if kind == "path":
        raw_path = Path(source).expanduser()
        if raw_path.is_symlink():
            raise RunnerError("Marketplace source path must not be a symbolic link.")
        if not raw_path.is_dir():
            raise RunnerError(f"Marketplace source directory was not found: {raw_path}")
        source = str(raw_path.resolve())
    staging = store.home / "marketplaces" / f".update-{clean}-{secrets.token_hex(4)}"
    try:
        _stage_marketplace_source(store, source, kind, staging)
        spec = _validate_marketplace_root(staging, require_canonical_name=True)
        with store._file_lock():
            state = store._load_locked()
            rec = next(
                (
                    r
                    for r in state.get("marketplaces", [])
                    if isinstance(r, dict) and str(r.get("name")) == clean
                ),
                None,
            )
            if rec is None:
                raise RunnerError(f"Marketplace '{clean}' was not found.")
            if str(rec.get("kind") or "path") != kind or str(rec.get("source") or "") != str(
                existing.get("source") or ""
            ):
                raise RunnerError("Marketplace changed while updating; try again.")
            _validate_new_marketplace_against_state(
                store, state, clean, spec, replace_existing=True
            )
            final = store.marketplace_cache(clean)
            if final.parent.is_symlink() or (store.home / "marketplaces").is_symlink():
                raise RunnerError("Refusing to use a symbolic link in the marketplaces folder.")
            final.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(final.parent, 0o700)
            old = final.with_name(f".old-{secrets.token_hex(4)}")
            had_old = final.exists() and not final.is_symlink()
            if final.is_symlink():
                raise RunnerError("Refusing to replace a symbolic linked marketplace snapshot.")
            if had_old:
                os.replace(final, old)
            try:
                os.replace(staging, final)
            except BaseException:
                if old.exists():
                    os.replace(old, final)
                raise
            rec["updated_at"] = _utc()
            rec["source"] = source
            try:
                store._save_locked(state)
            except BaseException:
                if final.exists():
                    os.replace(final, staging)
                if old.exists():
                    os.replace(old, final)
                raise
            if old.exists():
                shutil.rmtree(old, ignore_errors=True)
            return rec
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def remove_marketplace(store: RunnerStore, name: str) -> None:
    clean = str(name or "").strip().lower()
    if clean == BUNDLED_NAME:
        raise RunnerError("The bundled marketplace cannot be removed.")
    with store._file_lock():
        state = store._load_locked()
        rec = next(
            (
                r
                for r in state.get("marketplaces", [])
                if isinstance(r, dict) and str(r.get("name")) == clean
            ),
            None,
        )
        if rec is None:
            raise RunnerError(f"Marketplace '{clean}' was not found.")
        installed = [
            p for p in state.get("plugins", []) if isinstance(p, dict) and p.get("marketplace") == clean
        ]
        if installed:
            ids = ", ".join(str(p.get("id")) for p in installed)
            raise RunnerError(
                f"Uninstall plugins from '{clean}' before removing it: {ids}."
            )
        state["marketplaces"] = [
            r for r in state.get("marketplaces", []) if r is not rec
        ]
        store._save_locked(state)
        target = _safe_path_under(
            store.home / "marketplaces", [clean], label="Marketplace cache"
        )
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target, ignore_errors=True)


def _find_plugin_source(
    store: RunnerStore, state: dict[str, Any], plugin_id: str, marketplace: str | None
) -> dict[str, Any]:
    matches = []
    for market in _all_marketplaces_locked(store, state):
        if marketplace and market["name"] != marketplace.strip().lower():
            continue
        for plugin in market["spec"]["plugins"]:
            if plugin["id"] == plugin_id:
                matches.append((market, plugin))
    if not matches:
        raise RunnerError(f"Plugin '{plugin_id}' was not found in the configured marketplaces.")
    if len(matches) > 1:
        names = ", ".join(m["name"] for m, _ in matches)
        raise RunnerError(
            f"Plugin '{plugin_id}' is available from several marketplaces ({names}); pass --marketplace."
        )
    market, plugin = matches[0]
    plugin = dict(plugin)
    plugin["marketplace"] = market["name"]
    plugin["bundled"] = market["name"] == BUNDLED_NAME
    return plugin


def install_plugin(
    store: RunnerStore,
    plugin_id: str,
    *,
    marketplace: str | None = None,
    trust_external: bool = False,
    upgrade: bool = False,
) -> dict[str, Any]:
    with store._file_lock():
        state = store._load_locked()
        plugin = _find_plugin_source(store, state, plugin_id, marketplace)
        if not plugin["bundled"] and not trust_external:
            raise RunnerError(
                f"Plugin '{plugin_id}' comes from external marketplace '{plugin['marketplace']}' "
                "and executes third-party code. Confirm trust (--trust / UI confirmation) to install."
            )
        existing = next(
            (
                p
                for p in state.get("plugins", [])
                if isinstance(p, dict) and p.get("id") == plugin_id
            ),
            None,
        )
        installed_matches = bool(
            existing
            and str(existing.get("version")) == plugin["version"]
            and str(existing.get("digest")) == plugin["digest"]
            and existing.get("marketplace") == plugin["marketplace"]
        )
        if existing and installed_matches:
            return existing
        if existing and not upgrade:
            raise RunnerError(
                f"Plugin '{plugin_id}' is already installed at version {existing.get('version')}; "
                "use upgrade/reinstall to change the installed snapshot."
            )
        plugins_root = store.home / "plugins"
        plugin_parent = plugins_root / plugin_id
        if plugin_parent.is_symlink():
            raise RunnerError("Refusing to use a symbolic link in the plugins folder.")
        plugin_parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        staging = plugin_parent / f".staging-{secrets.token_hex(4)}"
        try:
            _safe_copy_tree(plugin["path"], staging)
            copied = _validate_plugin_folder(
                staging.parent,
                {
                    "id": plugin_id,
                    "name": plugin["name"],
                    "version": plugin["version"],
                    "description": plugin["description"],
                    "path": staging.name,
                },
            )
            if copied["digest"] != plugin["digest"]:
                raise RunnerError("Plugin snapshot changed while installing; marketplace may need update.")
            final = store.plugin_dir(plugin_id, plugin["version"], copied["digest"])
            if final.parent.is_symlink():
                raise RunnerError("Refusing to use a symbolic link in the plugins folder.")
            final.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            final_existed = final.exists()
            if final_existed:
                if final.is_symlink():
                    raise RunnerError("Refusing to replace a symbolic linked plugin snapshot.")
                shutil.rmtree(final)
            os.replace(staging, final)
            rel = final.relative_to(store.home).as_posix()
            record = {
                "id": plugin_id,
                "name": plugin["name"],
                "version": plugin["version"],
                "description": plugin["description"],
                "marketplace": plugin["marketplace"],
                "digest": copied["digest"],
                "path": rel,
                "mode": plugin["mode"],
                "command": plugin["command"],
                "env": plugin["env"],
                "usage": plugin["usage"],
                "manifest_path": "chavanni-extension.toml",
                "installed_at": _utc(),
                "bundled": plugin["bundled"],
            }
            if existing:
                state["plugins"] = [
                    p for p in state.get("plugins", []) if p is not existing
                ]
            state.setdefault("plugins", []).append(record)
            try:
                store._save_locked(state)
            except BaseException:
                # State still points at the old snapshot; remove the new orphan.
                if final.is_dir() and not final.is_symlink():
                    shutil.rmtree(final, ignore_errors=True)
                if not final_existed:
                    try:
                        final.parent.rmdir()
                    except OSError:
                        pass
                raise
            # Only delete the old snapshot after the new state is durably saved.
            if existing and str(existing.get("path") or "") != rel:
                try:
                    _safe_remove_plugin_snapshot(store, existing)
                except RunnerError:
                    pass
            return record
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)


def uninstall_plugin(store: RunnerStore, plugin_id: str) -> None:
    with store._file_lock():
        state = store._load_locked()
        rec = next(
            (
                p
                for p in state.get("plugins", [])
                if isinstance(p, dict) and p.get("id") == plugin_id
            ),
            None,
        )
        if rec is None:
            raise RunnerError(f"Plugin '{plugin_id}' is not installed.")
        users = [
            i
            for i in state.get("instances", [])
            if isinstance(i, dict) and i.get("plugin_id") == plugin_id
        ]
        if users:
            names = ", ".join(str(i.get("name") or i.get("id")) for i in users)
            raise RunnerError(
                f"Plugin '{plugin_id}' is used by instance(s): {names}. Remove those instances first."
            )
        # Validate and save state first so a failed write never loses the snapshot.
        _plugin_record_path(store, rec)
        state["plugins"] = [
            p for p in state.get("plugins", []) if p is not rec
        ]
        store._save_locked(state)
        try:
            _safe_remove_plugin_snapshot(store, rec)
        except (OSError, RunnerError) as exc:
            raise RunnerError(
                f"Plugin '{plugin_id}' was uninstalled but its snapshot could not be removed: {exc}"
            ) from exc
