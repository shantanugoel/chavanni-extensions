"""Private local state/secret storage for chavanni-runner."""

from __future__ import annotations

import contextlib
import errno
import fcntl
import json
import os
import re
import secrets
from pathlib import Path
from typing import Any, Iterator

STATE_SCHEMA = "chavanni-runner-state/1"
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


class RunnerError(RuntimeError):
    """A user-facing runner error; the message is safe to show in CLI/UI."""


def utc_now() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat()


def clean_id(text: str, *, prefix: str = "item") -> str:
    cleaned = re.sub(r"[^a-z0-9._-]+", "-", str(text or "").strip().lower()).strip("-._")
    return cleaned[:48] or f"{prefix}-{secrets.token_hex(4)}"


def _ensure_private_dir(path: Path) -> None:
    if path.is_symlink():
        raise RunnerError(f"Refusing to use symbolic link as runner directory: {path}")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)


def _atomic_write(path: Path, text: str) -> None:
    if path.is_symlink():
        raise RunnerError(f"Refusing to write through symbolic link: {path}")
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        os.chmod(path, 0o600)
        dir_fd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


class RunnerStore:
    """One runner home. Private dirs/files, JSON state, per-instance secret env files."""

    def __init__(self, home: str | Path | None = None) -> None:
        env = os.environ.get("CHAVANNI_RUNNER_HOME", "").strip()
        raw = home or env or (Path.home() / ".config" / "chavanni-runner")
        self.home = Path(raw).expanduser()
        if self.home.is_symlink():
            raise RunnerError("Runner home must not be a symbolic link.")
        _ensure_private_dir(self.home)
        for name in ("marketplaces", "plugins", "instances", "logs"):
            _ensure_private_dir(self.home / name)
        self.state_path = self.home / "state.json"
        self._lock_path = self.home / "store.lock"
        if self.state_path.is_symlink():
            raise RunnerError("Runner state file must not be a symbolic link.")

    @contextlib.contextmanager
    def _file_lock(self) -> Iterator[None]:
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(
                str(self._lock_path), os.O_CREAT | os.O_RDWR | nofollow, 0o600
            )
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise RunnerError("Runner lock file must not be a symbolic link.") from exc
            raise RunnerError(f"Could not open runner lock file: {exc}") from exc
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def _default_state(self) -> dict[str, Any]:
        return {
            "schema": STATE_SCHEMA,
            "marketplaces": [],
            "plugins": [],
            "instances": [],
        }

    def load(self) -> dict[str, Any]:
        with self._file_lock():
            return self._load_locked()

    def _load_locked(self) -> dict[str, Any]:
        if self.state_path.is_symlink():
            raise RunnerError("Runner state file must not be a symbolic link.")
        if not self.state_path.exists():
            return self._default_state()
        if not self.state_path.is_file():
            raise RunnerError("Runner state path is not a regular file.")
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeError) as exc:
            raise RunnerError(f"Runner state is unreadable: {exc}") from exc
        if not isinstance(data, dict) or data.get("schema") != STATE_SCHEMA:
            raise RunnerError("Runner state file has an unsupported format.")
        state = self._default_state()
        for key in ("marketplaces", "plugins", "instances"):
            value = data.get(key, [])
            if not isinstance(value, list) or not all(isinstance(x, dict) for x in value):
                raise RunnerError(f"Runner state {key} must be a list of objects.")
            state[key] = value
        for rec in state["marketplaces"]:
            if not isinstance(rec.get("name"), str) or not isinstance(rec.get("source"), str):
                raise RunnerError("Runner state has a malformed marketplace record.")
        for rec in state["plugins"]:
            for field in ("id", "version", "digest", "path", "marketplace", "mode"):
                if not isinstance(rec.get(field), str) or not rec.get(field):
                    raise RunnerError("Runner state has a malformed installed plugin record.")
        for rec in state["instances"]:
            if not isinstance(rec.get("id"), str) or not isinstance(rec.get("plugin_id"), str):
                raise RunnerError("Runner state has a malformed instance record.")
        return state

    def save(self, state: dict[str, Any]) -> None:
        with self._file_lock():
            self._save_locked(state)

    def _save_locked(self, state: dict[str, Any]) -> None:
        state = {**self._default_state(), **state, "schema": STATE_SCHEMA}
        _atomic_write(self.state_path, json.dumps(state, indent=2, sort_keys=True) + "\n")

    @contextlib.contextmanager
    def transaction(self) -> Iterator[dict[str, Any]]:
        with self._file_lock():
            state = self._load_locked()
            yield state
            self._save_locked(state)

    def read_api_token(self) -> str:
        path = self.home / "api_token"
        if path.is_symlink():
            raise RunnerError("Runner API token file must not be a symbolic link.")
        if not path.is_file():
            raise RunnerError("Runner has not been started yet (no API token). Start `chavanni-runner serve`.")
        try:
            token = path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError) as exc:
            raise RunnerError(f"Could not read runner API token: {exc}") from exc
        if len(token) < 20:
            raise RunnerError("Runner API token file is malformed.")
        return token

    def get_or_create_api_token(self) -> str:
        with self._file_lock():
            path = self.home / "api_token"
            if path.is_symlink():
                raise RunnerError("Runner API token file must not be a symbolic link.")
            if path.exists():
                if not path.is_file():
                    raise RunnerError("Runner API token path is not a regular file.")
                token = self.read_api_token()
                os.chmod(path, 0o600)
                return token
            token = secrets.token_urlsafe(32)
            _atomic_write(path, token + "\n")
            return token

    def instance_env_path(self, instance_id: str) -> Path:
        if not _ID_RE.match(instance_id):
            raise RunnerError("Invalid instance id.")
        return self.home / "instances" / f"{instance_id}.env.json"

    def read_instance_env(self, instance_id: str) -> dict[str, str]:
        path = self.instance_env_path(instance_id)
        if not path.exists():
            return {}
        if path.is_symlink():
            raise RunnerError("Instance secret file must not be a symbolic link.")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RunnerError(f"Could not read instance secrets: {exc}") from exc
        if not isinstance(data, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in data.items()
        ):
            raise RunnerError("Instance secret file must be a JSON object of strings.")
        return dict(data)

    def write_instance_env(self, instance_id: str, values: dict[str, str]) -> None:
        path = self.instance_env_path(instance_id)
        if path.is_symlink():
            raise RunnerError("Instance secret file must not be a symbolic link.")
        _atomic_write(path, json.dumps(dict(sorted(values.items())), indent=2) + "\n")

    def delete_instance_env(self, instance_id: str) -> None:
        path = self.instance_env_path(instance_id)
        if path.is_symlink():
            path.unlink(missing_ok=True)
            return
        path.unlink(missing_ok=True)

    def log_path(self, instance_id: str) -> Path:
        if not _ID_RE.match(instance_id):
            raise RunnerError("Invalid instance id.")
        return self.home / "logs" / f"{instance_id}.log"

    def plugin_dir(self, plugin_id: str, version: str, digest: str) -> Path:
        safe_version = clean_id(version, prefix="v")
        return self.home / "plugins" / plugin_id / f"{safe_version}-{digest[:12]}"

    def marketplace_cache(self, name: str) -> Path:
        if not _ID_RE.match(str(name or "")):
            raise RunnerError("Invalid marketplace name.")
        return self.home / "marketplaces" / name / "snapshot"
