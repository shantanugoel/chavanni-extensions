"""Instance management (connections to Chavanni + local secrets) for chavanni-runner."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from chavanni_runner import marketplace as mkt
from chavanni_runner.store import RunnerError, RunnerStore, clean_id, utc_now

INSTANCE_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}$")
EXTENSION_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}$")
RESERVED_INSTANCE_ENV = frozenset(
    {
        "CHAVANNI_URL",
        "CHAVANNI_TOKEN",
        "CHAVANNI_EXTENSION_ID",
        "CHAVANNI_EXTENSION_VERSION",
    }
)


def _clean_name(name: object) -> str:
    text = " ".join(str(name or "").split())[:200]
    if not text:
        raise RunnerError("Instance name cannot be empty.")
    return text


def _clean_url(url: object) -> str:
    text = str(url or "").strip()
    if not text or any(ch in text for ch in ("\r", "\n", "\x00")) or len(text) > 2000:
        raise RunnerError("Chavanni URL is required (http:// or https://).")
    try:
        parts = urlsplit(text)
    except ValueError as exc:
        raise RunnerError(f"Invalid Chavanni URL: {exc}") from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise RunnerError("Chavanni URL must start with http:// or https:// and include a host.")
    if parts.username is not None or parts.password is not None:
        raise RunnerError("Do not put credentials in the Chavanni URL.")
    return text.rstrip("/")


def _clean_extension_id(value: object) -> str:
    text = str(value or "").strip()
    if not EXTENSION_ID_RE.match(text):
        raise RunnerError(
            "Extension ID must be letters, digits, dots, underscores or dashes (max 80)."
        )
    return text


def _clean_token(value: object, *, required: bool) -> str | None:
    if value is None or value == "":
        if required:
            raise RunnerError("A Chavanni extension token is required.")
        return None
    if not isinstance(value, str):
        raise RunnerError("Token must be text.")
    text = value.strip()
    if not text or len(text) > 4096 or any(ch in text for ch in ("\r", "\n", "\x00")):
        raise RunnerError("Token must be a non-empty single-line string.")
    return text


UNSET = object()


def _clean_workdir(value: object) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise RunnerError("Working folder must be a directory path.")
    text = value.strip()
    if not text or any(ch in text for ch in ("\x00", "\r", "\n")) or len(text) > 2000:
        raise RunnerError("Working folder must be a single-line directory path.")
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise RunnerError("Working folder must be an absolute path (or start with ~).")
    try:
        path = path.resolve(strict=True)
    except OSError as exc:
        raise RunnerError(f"Working folder does not exist: {path}") from exc
    if not path.is_dir():
        raise RunnerError(f"Working folder is not a directory: {path}")
    return str(path)


def _installed_record(store: RunnerStore, state: dict[str, Any], plugin_id: str) -> dict[str, Any]:
    rec = next(
        (
            p
            for p in state.get("plugins", [])
            if isinstance(p, dict) and p.get("id") == plugin_id
        ),
        None,
    )
    if rec is None:
        raise RunnerError(f"Plugin '{plugin_id}' is not installed. Install it first.")
    return rec


def _declared_env(plugin_record: Mapping[str, Any]) -> list[str]:
    env = plugin_record.get("env") or []
    if not isinstance(env, list) or not all(isinstance(x, str) for x in env):
        raise RunnerError("Installed plugin has malformed env metadata.")
    return list(env)


def _clean_env(
    env: object,
    declared: list[str],
    *,
    existing: Mapping[str, str] | None = None,
) -> dict[str, str]:
    result = dict(existing or {})
    if env is None:
        return result
    if not isinstance(env, dict):
        raise RunnerError("env must be an object mapping declared variable names to text values.")
    allowed = set(declared)
    for key, value in env.items():
        key_s = str(key)
        if key_s in RESERVED_INSTANCE_ENV:
            raise RunnerError(f"{key_s} is managed by the runner and cannot be set as env.")
        if key_s not in allowed:
            raise RunnerError(f"'{key_s}' is not declared in this plugin's runner.json env list.")
        if value is None:
            result.pop(key_s, None)
            continue
        if not isinstance(value, str):
            raise RunnerError(f"Environment value for '{key_s}' must be text.")
        if any(ch in value for ch in ("\x00", "\r", "\n")) or len(value) > 16_000:
            raise RunnerError(f"Environment value for '{key_s}' is invalid or too long.")
        result[key_s] = value
    return result


def plugin_manifest_toml(store: RunnerStore, plugin_record: Mapping[str, Any]) -> str:
    snapshot = mkt.plugin_directory(store, dict(plugin_record))
    manifest_name = str(plugin_record.get("manifest_path") or "chavanni-extension.toml")
    path = snapshot / manifest_name
    if path.is_symlink() or not path.is_file():
        raise RunnerError("Installed plugin manifest is missing.")
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise RunnerError(f"Could not read installed plugin manifest: {exc}") from exc


def public_instance(
    store: RunnerStore, state: dict[str, Any], rec: dict[str, Any]
) -> dict[str, Any]:
    plugin = _installed_record(store, state, str(rec.get("plugin_id") or ""))
    declared = _declared_env(plugin)
    try:
        secrets = store.read_instance_env(str(rec["id"]))
    except RunnerError:
        secrets = {}
    env_set = {key: bool(secrets.get(key)) for key in declared}
    return {
        "id": str(rec["id"]),
        "name": str(rec.get("name") or rec["id"]),
        "plugin_id": str(plugin["id"]),
        "plugin_name": str(plugin.get("name") or plugin["id"]),
        "plugin_version": str(plugin.get("version") or ""),
        "plugin_mode": str(plugin.get("mode") or ""),
        "plugin_usage": plugin.get("usage"),
        "plugin_command": list(plugin.get("command") or []),
        "manifest_toml": plugin_manifest_toml(store, plugin),
        "chavanni_url": str(rec.get("chavanni_url") or ""),
        "extension_id": str(rec.get("extension_id") or ""),
        "declared_env": declared,
        "workdir": rec.get("workdir"),
        "env_set": env_set,
        "has_token": bool(secrets.get("CHAVANNI_TOKEN")),
        "desired_state": str(rec.get("desired_state") or "stopped"),
        "created_at": rec.get("created_at"),
        "updated_at": rec.get("updated_at"),
    }


def list_instances(store: RunnerStore) -> list[dict[str, Any]]:
    with store._file_lock():
        state = store._load_locked()
        return [public_instance(store, state, rec) for rec in state.get("instances", [])]


def get_instance(store: RunnerStore, instance_id: str) -> dict[str, Any]:
    with store._file_lock():
        state = store._load_locked()
        rec = _find_instance(state, instance_id)
        return public_instance(store, state, rec)


def _find_instance(state: dict[str, Any], instance_id: str) -> dict[str, Any]:
    for rec in state.get("instances", []):
        if isinstance(rec, dict) and str(rec.get("id")) == instance_id:
            return rec
    raise RunnerError(f"Instance '{instance_id}' was not found.")


def _unique_instance_id(state: dict[str, Any], name: str) -> str:
    base = clean_id(name, prefix="instance")
    existing = {str(r.get("id")) for r in state.get("instances", []) if isinstance(r, dict)}
    if base not in existing:
        return base
    n = 2
    while f"{base}-{n}" in existing:
        n += 1
    return f"{base}-{n}"


def add_instance(
    store: RunnerStore,
    *,
    name: str,
    plugin_id: str,
    chavanni_url: str,
    extension_id: str,
    token: str,
    env: Mapping[str, object] | None = None,
    workdir: object = None,
) -> dict[str, Any]:
    clean_name = _clean_name(name)
    clean_plugin = str(plugin_id or "").strip()
    if not clean_plugin:
        raise RunnerError("Choose an installed plugin.")
    url = _clean_url(chavanni_url)
    ext_id = _clean_extension_id(extension_id)
    clean_token = _clean_token(token, required=True)
    assert clean_token is not None
    clean_dir = _clean_workdir(workdir)
    with store._file_lock():
        state = store._load_locked()
        plugin = _installed_record(store, state, clean_plugin)
        declared = _declared_env(plugin)
        secrets = _clean_env(env, declared)
        secrets["CHAVANNI_TOKEN"] = clean_token
        instance_id = _unique_instance_id(state, clean_name)
        now = utc_now()
        rec = {
            "id": instance_id,
            "name": clean_name,
            "plugin_id": clean_plugin,
            "chavanni_url": url,
            "extension_id": ext_id,
            "desired_state": "stopped",
            "created_at": now,
            "updated_at": now,
        }
        if clean_dir is not None:
            rec["workdir"] = clean_dir
        store.write_instance_env(instance_id, secrets)
        state.setdefault("instances", []).append(rec)
        try:
            store._save_locked(state)
        except BaseException:
            store.delete_instance_env(instance_id)
            raise
        return public_instance(store, state, rec)


def update_instance(
    store: RunnerStore,
    instance_id: str,
    *,
    name: object = None,
    chavanni_url: object = None,
    extension_id: object = None,
    token: object = None,
    env: object = None,
    workdir: object = UNSET,
) -> dict[str, Any]:
    with store._file_lock():
        state = store._load_locked()
        rec = _find_instance(state, instance_id)
        plugin = _installed_record(store, state, str(rec.get("plugin_id") or ""))
        declared = _declared_env(plugin)
        old_secrets = store.read_instance_env(instance_id)
        new_secrets = _clean_env(env, declared, existing=old_secrets)
        if token is not None:
            clean_token = _clean_token(token, required=False)
            if clean_token is not None:
                new_secrets["CHAVANNI_TOKEN"] = clean_token
        if not new_secrets.get("CHAVANNI_TOKEN"):
            raise RunnerError("Instance has no Chavanni token; provide a token.")
        if name is not None:
            clean_name = _clean_name(name)
            if clean_name != rec.get("name"):
                rec["name"] = clean_name
        if chavanni_url is not None:
            url = _clean_url(chavanni_url)
            if url != rec.get("chavanni_url"):
                rec["chavanni_url"] = url
        if extension_id is not None:
            ext_id = _clean_extension_id(extension_id)
            if ext_id != rec.get("extension_id"):
                rec["extension_id"] = ext_id
        clean_dir = UNSET
        if workdir is not UNSET:
            clean_dir = _clean_workdir(workdir)
        secrets_changed = new_secrets != old_secrets
        if secrets_changed:
            store.write_instance_env(instance_id, new_secrets)
        if workdir is not UNSET:
            if clean_dir is None:
                rec.pop("workdir", None)
            else:
                rec["workdir"] = clean_dir
        rec["updated_at"] = utc_now()
        try:
            store._save_locked(state)
        except BaseException:
            if secrets_changed:
                store.write_instance_env(instance_id, old_secrets)
            raise
        return public_instance(store, state, rec)


def remove_instance(store: RunnerStore, instance_id: str) -> None:
    with store._file_lock():
        state = store._load_locked()
        rec = _find_instance(state, instance_id)
        log_base = store.log_path(instance_id)
        logs = (log_base, log_base.with_name(log_base.name + ".1"))
        for log in logs:
            if log.is_symlink():
                raise RunnerError("Refusing to remove symbolic linked log file.")
        state["instances"] = [
            r for r in state.get("instances", []) if r is not rec
        ]
        store._save_locked(state)
        store.delete_instance_env(instance_id)
        for log in logs:
            try:
                if log.is_file() and not log.is_symlink():
                    log.unlink()
            except OSError:
                pass


def instance_secrets(store: RunnerStore, instance_id: str) -> dict[str, str]:
    with store._file_lock():
        state = store._load_locked()
        rec = _find_instance(state, instance_id)
        plugin = _installed_record(store, state, str(rec.get("plugin_id") or ""))
        declared = _declared_env(plugin)
        secrets = store.read_instance_env(instance_id)
        return {
            "token": secrets.get("CHAVANNI_TOKEN", ""),
            "env": {k: secrets.get(k, "") for k in declared if k in secrets},
            "record": dict(rec),
            "plugin": dict(plugin),
        }


def set_desired_state(store: RunnerStore, instance_id: str, desired: str) -> dict[str, Any]:
    if desired not in ("running", "stopped"):
        raise RunnerError("desired_state must be running or stopped.")
    with store._file_lock():
        state = store._load_locked()
        rec = _find_instance(state, instance_id)
        if rec.get("desired_state") != desired:
            rec["desired_state"] = desired
            rec["updated_at"] = utc_now()
            store._save_locked(state)
        return dict(rec)
