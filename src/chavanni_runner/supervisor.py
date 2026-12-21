"""Process supervision and redacted local logs for chavanni-runner instances."""

from __future__ import annotations

import os
import shlex
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from chavanni_runner import instances, marketplace as mkt
from chavanni_runner.store import RunnerError, RunnerStore

LOG_MAX_BYTES = 512 * 1024
BASE_ENV_ALLOWLIST = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TZ",
    "TMPDIR",
    "TEMP",
    "TMP",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
)


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


class _StreamRedactor:
    def __init__(self, secrets: list[str]) -> None:
        self.secrets = [
            s.encode("utf-8")
            for s in sorted({x for x in secrets if x}, key=len, reverse=True)
        ]
        self.max_len = max((len(s) for s in self.secrets), default=0)
        self.buf = bytearray()

    def _redact_bytes(self, data: bytes) -> bytes:
        if not self.secrets:
            return data
        out = bytearray()
        i = 0
        n = len(data)
        while i < n:
            matched = False
            for secret in self.secrets:
                if data.startswith(secret, i):
                    out.extend(b"[redacted]")
                    i += len(secret)
                    matched = True
                    break
            if not matched:
                out.append(data[i])
                i += 1
        return bytes(out)

    def feed(self, chunk: bytes) -> bytes:
        if not chunk:
            return b""
        self.buf.extend(chunk)
        keep = max(0, self.max_len - 1)
        cut = max(0, len(self.buf) - keep)
        # Secrets cannot contain newlines, so completed lines are safe to emit promptly
        # while keeping raw tail bytes so a longer overlapping secret can still match.
        newline = self.buf.rfind(b"\n")
        if newline >= 0:
            cut = max(cut, newline + 1)
        if cut <= 0:
            return b""
        prefix = bytes(self.buf[:cut])
        del self.buf[:cut]
        return self._redact_bytes(prefix)

    def flush(self) -> bytes:
        out = self._redact_bytes(bytes(self.buf))
        self.buf.clear()
        return out


@dataclass
class _Active:
    proc: subprocess.Popen[bytes]
    reader: threading.Thread
    started_mono: float
    started_at: str
    secrets: list[str]
    pgid: int | None = None


class Supervisor:
    """Runs installed plugin commands for instances, with logs and safe restarts."""

    def __init__(
        self,
        store: RunnerStore,
        *,
        start_thread: bool = True,
        restart_base: float = 1.0,
        restart_max: float = 30.0,
        crash_window: float = 300.0,
        max_restarts: int = 5,
        stop_grace: float = 3.0,
        log_max_bytes: int = LOG_MAX_BYTES,
    ) -> None:
        self.store = store
        self.restart_base = float(restart_base)
        self.restart_max = float(restart_max)
        self.crash_window = float(crash_window)
        self.max_restarts = int(max_restarts)
        self.stop_grace = float(stop_grace)
        self.log_max_bytes = int(log_max_bytes)
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._active: dict[str, _Active] = {}
        self._observed: dict[str, dict[str, Any]] = {}
        self._desired: dict[str, str] = {}
        self._log_locks: dict[str, threading.Lock] = {}
        self._thread: threading.Thread | None = None
        if start_thread:
            self._thread = threading.Thread(
                target=self._background, name="chavanni-runner-supervisor", daemon=True
            )
            self._thread.start()

    # ---- public API -------------------------------------------------------------
    def sync(self) -> None:
        with self._lock:
            state = self.store.load()
            desired: dict[str, str] = {}
            for rec in state.get("instances", []):
                if isinstance(rec, dict):
                    desired[str(rec["id"])] = str(rec.get("desired_state") or "stopped")
            for iid in list(self._active):
                if iid not in desired:
                    self._stop_active_locked(iid)
            for iid in list(self._observed):
                if iid not in desired:
                    self._observed.pop(iid, None)
            self._desired = desired
            for iid, want in desired.items():
                if iid in self._active:
                    continue
                obs = self._observed.setdefault(iid, self._new_observed())
                if want == "running" and obs["status"] in ("stopped", "exited", "failed"):
                    try:
                        self._launch_locked(iid)
                    except Exception as exc:  # noqa: BLE001
                        self._record_launch_failure_locked(iid, str(exc))

    def start(
        self,
        instance_id: str,
        *,
        background: bool = False,
        arguments: object = None,
    ) -> dict[str, Any]:
        with self._lock:
            data = instances.instance_secrets(self.store, instance_id)
            rec = data["record"]
            plugin = data["plugin"]
            if instance_id in self._active:
                if str(plugin.get("mode")) == "tool":
                    raise RunnerError("Tool instance is already running; wait for it to finish.")
                return self.status(instance_id)
            if str(plugin.get("mode")) == "service":
                instances.set_desired_state(self.store, instance_id, "running")
                self._desired[instance_id] = "running"
            else:
                self._desired[instance_id] = "stopped"
            obs = self._observed.setdefault(instance_id, self._new_observed())
            obs["restart_times"] = [] if not background else obs.get("restart_times", [])
            obs["next_restart"] = None
            obs["error"] = None
            try:
                self._launch_locked(instance_id, data=data, arguments=arguments)
            except Exception as exc:  # noqa: BLE001
                obs["status"] = "failed"
                obs["error"] = str(exc)
                if str(plugin.get("mode")) == "service":
                    instances.set_desired_state(self.store, instance_id, "stopped")
                    self._desired[instance_id] = "stopped"
                if background:
                    self._record_launch_failure_locked(instance_id, str(exc), schedule=False)
                    return self._status_locked(instance_id)
                raise RunnerError(f"Could not start instance: {exc}") from exc
            return self._status_locked(instance_id)

    def stop(self, instance_id: str, *, persist: bool = True) -> dict[str, Any]:
        with self._lock:
            if persist:
                data = instances.instance_secrets(self.store, instance_id)
                mode = str(data["plugin"].get("mode") or "service")
                if mode == "service":
                    instances.set_desired_state(self.store, instance_id, "stopped")
                    self._desired[instance_id] = "stopped"
                else:
                    self._desired[instance_id] = "stopped"
            obs = self._observed.setdefault(instance_id, self._new_observed())
            self._stop_active_locked(instance_id)
            obs["status"] = "stopped"
            obs["pid"] = None
            obs["next_restart"] = None
            obs["exited_at"] = _utc_now()
            return self._status_locked(instance_id)

    def restart(self, instance_id: str) -> dict[str, Any]:
        data = instances.instance_secrets(self.store, instance_id)
        mode = str(data["plugin"].get("mode") or "service")
        with self._lock:
            self._stop_active_locked(instance_id)
            obs = self._observed.setdefault(instance_id, self._new_observed())
            obs["restart_times"] = []
            obs["next_restart"] = None
            obs["error"] = None
            if mode == "service":
                instances.set_desired_state(self.store, instance_id, "running")
                self._desired[instance_id] = "running"
            else:
                self._desired[instance_id] = "stopped"
            try:
                self._launch_locked(instance_id, data=data)
            except Exception as exc:  # noqa: BLE001
                obs["error"] = str(exc)
                if mode == "service":
                    obs["status"] = "failed"
                    self._schedule_restart_locked(instance_id, obs, uptime=0.0)
                else:
                    obs["status"] = "failed"
                raise RunnerError(f"Could not restart instance: {exc}") from exc
            return self._status_locked(instance_id)

    def status(self, instance_id: str) -> dict[str, Any]:
        with self._lock:
            self._reap_locked()
            return self._status_locked(instance_id)

    def status_all(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            self._reap_locked()
            return {iid: self._status_locked(iid) for iid in self._desired}

    def logs(self, instance_id: str, *, lines: int = 200) -> str:
        lines = max(1, min(int(lines), 500))
        with self._lock:
            data = instances.instance_secrets(self.store, instance_id)  # validates exists
            secrets = [data["token"], *[v for v in data["env"].values() if v]]
            log = self.store.log_path(instance_id)
            lock = self._log_locks.setdefault(instance_id, threading.Lock())
        chunks: list[bytes] = []
        with lock:
            for path in (log.with_name(log.name + ".1"), log):
                if path.is_symlink():
                    raise RunnerError("Refusing to read a symbolic linked log file.")
                if path.is_file():
                    try:
                        chunks.append(path.read_bytes())
                    except OSError:
                        pass
        text = b"".join(chunks).decode("utf-8", errors="replace")
        redactor = _StreamRedactor(secrets)
        safe = (redactor.feed(text.encode("utf-8", errors="replace")) + redactor.flush()).decode(
            "utf-8", errors="replace"
        )
        return "\n".join(safe.splitlines()[-lines:])

    def close(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        with self._lock:
            for iid in list(self._active):
                self._stop_active_locked(iid)
            self._active.clear()

    # ---- internals -------------------------------------------------------------
    def _new_observed(self) -> dict[str, Any]:
        return {
            "status": "stopped",
            "pid": None,
            "started_at": None,
            "exited_at": None,
            "return_code": None,
            "error": None,
            "restarts": 0,
            "next_restart": None,
            "restart_times": [],
        }

    def _status_locked(self, instance_id: str) -> dict[str, Any]:
        obs = self._observed.get(instance_id) or self._new_observed()
        active = self._active.get(instance_id)
        now = time.monotonic()
        out = {
            "status": obs.get("status") or "stopped",
            "pid": active.proc.pid if active is not None else None,
            "started_at": obs.get("started_at"),
            "exited_at": obs.get("exited_at"),
            "return_code": obs.get("return_code"),
            "error": obs.get("error"),
            "restarts": int(obs.get("restarts") or 0),
            "desired_state": self._desired.get(instance_id, "stopped"),
        }
        next_restart = obs.get("next_restart")
        if next_restart is not None:
            out["next_restart_seconds"] = round(max(0.0, float(next_restart) - now), 2)
        else:
            out["next_restart_seconds"] = None
        if active is not None:
            out["uptime_seconds"] = round(max(0.0, now - active.started_mono), 1)
        else:
            out["uptime_seconds"] = None
        return out

    def _base_env(self) -> dict[str, str]:
        env = {k: os.environ[k] for k in BASE_ENV_ALLOWLIST if k in os.environ}
        if not env.get("PATH"):
            env["PATH"] = "/usr/local/bin:/usr/bin:/bin"
        return env

    def _tool_arguments(self, plugin: dict[str, Any], arguments: object) -> list[str]:
        if arguments is None or arguments == [] or arguments == "":
            return []
        if str(plugin.get("mode")) != "tool":
            raise RunnerError("Arguments can only be passed to tool plugins.")
        if isinstance(arguments, str):
            try:
                args = shlex.split(arguments)
            except ValueError as exc:
                raise RunnerError(f"Invalid tool arguments: {exc}") from exc
        elif isinstance(arguments, (list, tuple)) and all(isinstance(a, str) for a in arguments):
            args = list(arguments)
        else:
            raise RunnerError("arguments must be a string or a list of strings.")
        if len(args) > 64:
            raise RunnerError("Too many tool arguments (maximum 64).")
        total = 0
        for arg in args:
            if "\x00" in arg or len(arg) > 4096:
                raise RunnerError("Tool argument is invalid or too long.")
            total += len(arg)
        if total > 16384:
            raise RunnerError("Tool arguments are too long.")
        return args

    def _build_command(self, plugin: dict[str, Any], snapshot: Path) -> tuple[list[str], Path]:
        command = [str(x) for x in (plugin.get("command") or [])]
        if not command:
            raise RunnerError("Plugin command is empty.")
        first = command[0]
        if "/" in first:
            if first.startswith("/") or ".." in Path(first).parts or "\\" in first:
                raise RunnerError("Plugin relative command is unsafe.")
            executable = snapshot / first
            if executable.is_symlink() or not executable.is_file():
                raise RunnerError("Plugin relative command is missing.")
            if not os.access(executable, os.X_OK):
                raise RunnerError("Plugin relative command is not executable.")
            command[0] = str(executable)
        # Resolve plain command names via PATH; shell=False always.
        if str(plugin.get("mode")) == "tool":
            # Tool processes run in the user's working folder. Keep plugin-owned script
            # arguments inside the immutable snapshot instead of resolving them there.
            snapshot_real = snapshot.resolve()

            def looks_like_file(value: str) -> bool:
                if not value or value.startswith("-") or "://" in value:
                    return False
                return value.startswith(("./", "../")) or value.lower().endswith(
                    (".py", ".sh", ".js", ".rb", ".pl")
                )

            def snapshot_file(value: str) -> Path | None:
                if os.path.isabs(value) or "\\" in value or ".." in Path(value).parts:
                    raise RunnerError(
                        "Tool plugin command script path must stay inside the plugin snapshot: "
                        f"{value}"
                    )
                candidate = snapshot / value
                if not candidate.exists():
                    return None
                if candidate.is_symlink():
                    raise RunnerError(
                        f"Tool plugin command script path must not be a symbolic link: {value}"
                    )
                if not candidate.is_file():
                    return None
                try:
                    resolved = candidate.resolve(strict=True)
                    resolved.relative_to(snapshot_real)
                except (OSError, ValueError) as exc:
                    raise RunnerError(
                        "Tool plugin command references an unsafe snapshot path."
                    ) from exc
                return resolved

            base = Path(command[0]).name.lower()
            runtime = None
            if base.startswith("python"):
                runtime = "python"
            elif base in ("node", "nodejs"):
                runtime = "node"
            elif base == "ruby":
                runtime = "ruby"
            elif base == "perl":
                runtime = "perl"
            elif base == "php":
                runtime = "php"
            elif base in ("bash", "sh", "dash", "zsh", "ksh"):
                runtime = "shell"
            allowed_flags = {
                "python": {
                    "-u", "-B", "-O", "-OO", "-E", "-I", "-S", "-s", "-q", "-v",
                    "--help", "--version",
                },
                "node": {"-v", "--version", "-h", "--help", "--enable-source-maps"},
                "ruby": {"-v", "-w", "-W", "-d", "--version", "--help"},
                "perl": {"-w", "-W", "-T", "-t", "-v", "-V", "--version", "--help"},
                "php": {"-q", "-v", "-l", "-s", "-w", "-h", "--version", "--help"},
                "shell": {
                    "-e", "-x", "-u", "-v", "-n", "-l", "-i", "-a", "-b", "-C",
                    "-E", "-T", "-P", "-h", "-m", "-p", "-r", "-t", "-B",
                },
            }.get(runtime) if runtime else None
            normalized = [command[0]]
            if allowed_flags is not None:
                args = command[1:]
                index = 0
                script_found = False
                while index < len(args):
                    arg = args[index]
                    if arg == "--":
                        if index + 1 >= len(args):
                            raise RunnerError("Tool interpreter command is missing a snapshot script.")
                        resolved = snapshot_file(args[index + 1])
                        if resolved is None:
                            raise RunnerError(
                                "Tool interpreter command references missing snapshot script: "
                                f"{args[index + 1]}"
                            )
                        normalized.append(arg)
                        normalized.append(str(resolved))
                        normalized.extend(args[index + 2 :])
                        script_found = True
                        break
                    if not arg or arg.startswith("-"):
                        if arg in allowed_flags:
                            normalized.append(arg)
                            index += 1
                            continue
                        raise RunnerError(f"Unsupported tool interpreter option: {arg}")
                    resolved = snapshot_file(arg)
                    if resolved is None:
                        raise RunnerError(
                            "Tool interpreter command references missing snapshot script: "
                            f"{arg}"
                        )
                    normalized.append(str(resolved))
                    normalized.extend(args[index + 1 :])
                    script_found = True
                    break
                if not script_found:
                    raise RunnerError("Tool interpreter command must run a snapshot script.")
            else:
                for arg in command[1:]:
                    if not looks_like_file(arg):
                        if arg and not arg.startswith("-") and "://" not in arg:
                            resolved = snapshot_file(arg)
                            if resolved is not None:
                                normalized.append(str(resolved))
                                continue
                        normalized.append(arg)
                        continue
                    resolved = snapshot_file(arg)
                    if resolved is None:
                        raise RunnerError(
                            f"Tool plugin command references missing snapshot file: {arg}"
                        )
                    normalized.append(str(resolved))
            command = normalized
        return command, snapshot

    def _launch_locked(
        self,
        instance_id: str,
        *,
        data: dict[str, Any] | None = None,
        arguments: object = None,
    ) -> None:
        data = data or instances.instance_secrets(self.store, instance_id)
        rec = data["record"]
        plugin = data["plugin"]
        token = data["token"]
        if not token:
            raise RunnerError("Instance has no Chavanni token.")
        snapshot = mkt.plugin_directory(self.store, plugin)
        command, cwd = self._build_command(plugin, snapshot)
        command.extend(self._tool_arguments(plugin, arguments))
        if str(plugin.get("mode")) == "tool":
            raw_workdir = rec.get("workdir")
            if raw_workdir:
                workdir = Path(str(raw_workdir))
                if not workdir.is_dir():
                    raise RunnerError(
                        "Instance working folder no longer exists; update the instance configuration."
                    )
                cwd = workdir
            else:
                home = Path.home()
                if home.is_dir():
                    cwd = home
        env = self._base_env()
        declared_env = data["env"]
        for key, value in declared_env.items():
            if key in ("CHAVANNI_URL", "CHAVANNI_TOKEN", "CHAVANNI_EXTENSION_ID"):
                continue
            env[key] = value
        env["CHAVANNI_URL"] = str(rec.get("chavanni_url") or "")
        env["CHAVANNI_TOKEN"] = token
        env["CHAVANNI_EXTENSION_ID"] = str(rec.get("extension_id") or "")
        env["CHAVANNI_EXTENSION_VERSION"] = str(plugin.get("version") or "0.1.0")
        secrets = [token, *[v for v in declared_env.values() if v]]
        log = self.store.log_path(instance_id)
        if log.is_symlink():
            raise RunnerError("Refusing to write to a symbolic linked log file.")
        self._write_log(instance_id, f"[{_utc_now()}] starting {instance_id}: {command[0]}\n", secrets)
        proc = subprocess.Popen(
            command,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            shell=False,
            close_fds=True,
            start_new_session=(os.name == "posix"),
        )
        started_at = _utc_now()
        started_mono = time.monotonic()
        reader = threading.Thread(
            target=self._pump_logs,
            args=(instance_id, proc, secrets),
            name=f"chavanni-runner-log-{instance_id}",
            daemon=True,
        )
        # start_new_session=True makes the child its own group leader with PGID == PID.
        pgid = proc.pid if os.name == "posix" else None
        self._active[instance_id] = _Active(
            proc=proc,
            reader=reader,
            started_mono=started_mono,
            started_at=started_at,
            secrets=secrets,
            pgid=pgid,
        )
        obs = self._observed.setdefault(instance_id, self._new_observed())
        obs.update(
            {
                "status": "running",
                "pid": proc.pid,
                "started_at": started_at,
                "exited_at": None,
                "return_code": None,
                "error": None,
                "next_restart": None,
            }
        )
        reader.start()

    def _pump_logs(self, instance_id: str, proc: subprocess.Popen[bytes], secrets: list[str]) -> None:
        stream = proc.stdout
        if stream is None:
            return
        redactor = _StreamRedactor(secrets)
        try:
            while True:
                reader_fn = getattr(stream, "read1", None)
                chunk = reader_fn(4096) if callable(reader_fn) else os.read(stream.fileno(), 4096)
                if not chunk:
                    break
                out = redactor.feed(chunk)
                if out:
                    self._write_log(instance_id, out, secrets, raw=True)
            tail = redactor.flush()
            if tail:
                self._write_log(instance_id, tail, secrets, raw=True)
        except Exception:  # noqa: BLE001 - logging must never kill the reader
            pass
        finally:
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                pass

    def _write_log(
        self, instance_id: str, text: str | bytes, secrets: list[str], *, raw: bool = False
    ) -> None:
        lock = self._log_locks.setdefault(instance_id, threading.Lock())
        log = self.store.log_path(instance_id)
        if raw and isinstance(text, bytes):
            data = text
        else:
            raw_text = text if isinstance(text, str) else text.decode("utf-8", "replace")
            redactor = _StreamRedactor(secrets)
            data = redactor.feed(raw_text.encode("utf-8", "replace")) + redactor.flush()
        with lock:
            if log.is_symlink():
                return
            try:
                log.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                current_size = log.stat().st_size if log.exists() else 0
                if current_size + len(data) > self.log_max_bytes:
                    rotated = log.with_name(log.name + ".1")
                    if rotated.is_symlink():
                        return
                    if rotated.exists():
                        rotated.unlink()
                    if log.exists():
                        os.replace(log, rotated)
                nofollow = getattr(os, "O_NOFOLLOW", 0)
                fd = os.open(
                    str(log),
                    os.O_WRONLY | os.O_CREAT | os.O_APPEND | nofollow,
                    0o600,
                )
                try:
                    view = memoryview(data)
                    off = 0
                    while off < len(view):
                        written = os.write(fd, view[off:])
                        if written <= 0:
                            break
                        off += written
                finally:
                    os.close(fd)
            except OSError:
                return

    def _group_alive(self, pgid: int | None) -> bool:
        if pgid is None or os.name != "posix":
            return False
        try:
            os.killpg(pgid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False

    def _signal_group(self, active: _Active, sig: int) -> None:
        if active.pgid is not None and os.name == "posix":
            try:
                os.killpg(active.pgid, sig)
                return
            except (ProcessLookupError, OSError):
                pass
        try:
            if sig == signal.SIGKILL:
                active.proc.kill()
            else:
                active.proc.terminate()
        except (ProcessLookupError, OSError):
            pass

    def _wait_group_gone(self, active: _Active, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if (
                active.proc.poll() is not None
                and not self._group_alive(active.pgid)
            ):
                return True
            time.sleep(0.03)
        return active.proc.poll() is not None and not self._group_alive(active.pgid)

    def _terminate_locked(self, instance_id: str, active: _Active) -> None:
        self._signal_group(active, signal.SIGTERM)
        if not self._wait_group_gone(active, self.stop_grace):
            self._signal_group(active, signal.SIGKILL)
            if not self._wait_group_gone(active, 2.0):
                try:
                    active.proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    pass
        active.reader.join(timeout=1.0)

    def _stop_active_locked(self, instance_id: str) -> None:
        active = self._active.pop(instance_id, None)
        if active is None:
            return
        self._terminate_locked(instance_id, active)
        self._write_log(
            instance_id,
            f"[{_utc_now()}] stopped {instance_id}\n",
            active.secrets,
        )

    def _record_launch_failure_locked(
        self, instance_id: str, message: str, *, schedule: bool = True
    ) -> None:
        obs = self._observed.setdefault(instance_id, self._new_observed())
        obs["error"] = message
        obs["exited_at"] = _utc_now()
        obs["pid"] = None
        if schedule and self._desired.get(instance_id) == "running":
            self._schedule_restart_locked(instance_id, obs, uptime=0.0)
        else:
            obs["status"] = "failed"

    def _schedule_restart_locked(
        self, instance_id: str, obs: dict[str, Any], *, uptime: float
    ) -> None:
        now = time.monotonic()
        times = list(obs.get("restart_times") or [])
        if uptime >= 60.0:
            times = []
        times = [t for t in times if now - float(t) <= self.crash_window]
        times.append(now)
        obs["restart_times"] = times
        if len(times) > self.max_restarts:
            obs["status"] = "crash_loop"
            obs["next_restart"] = None
            obs["error"] = obs.get("error") or "Process is crash-looping; fix it and start/restart again."
            self._write_log(
                instance_id,
                f"[{_utc_now()}] crash loop detected for {instance_id}; auto-restart stopped\n",
                [],
            )
            return
        obs["restarts"] = int(obs.get("restarts") or 0) + 1
        delay = min(self.restart_max, self.restart_base * (2 ** (len(times) - 1)))
        obs["status"] = "backoff"
        obs["next_restart"] = now + delay
        obs["error"] = obs.get("error") or "Process exited unexpectedly; waiting to restart."
        self._write_log(
            instance_id,
            f"[{_utc_now()}] {instance_id} exited; restarting in {delay:.1f}s\n",
            [],
        )

    def _reap_locked(self) -> None:
        for iid, active in list(self._active.items()):
            rc = active.proc.poll()
            if rc is None:
                continue
            self._handle_exit_locked(iid, active, rc)
        now = time.monotonic()
        for iid, obs in list(self._observed.items()):
            if (
                obs.get("status") == "backoff"
                and self._desired.get(iid) == "running"
                and obs.get("next_restart") is not None
                and float(obs["next_restart"]) <= now
            ):
                try:
                    self._launch_locked(iid)
                except Exception as exc:  # noqa: BLE001
                    self._record_launch_failure_locked(iid, str(exc))

    def _handle_exit_locked(self, instance_id: str, active: _Active, rc: int) -> None:
        self._active.pop(instance_id, None)
        # A leader can exit while descendants remain in its process group; clean them up.
        if self._group_alive(active.pgid):
            self._signal_group(active, signal.SIGTERM)
            if not self._wait_group_gone(active, min(1.0, self.stop_grace)):
                self._signal_group(active, signal.SIGKILL)
                self._wait_group_gone(active, 1.0)
        active.reader.join(timeout=1.0)
        obs = self._observed.setdefault(instance_id, self._new_observed())
        obs["pid"] = None
        obs["return_code"] = rc
        obs["exited_at"] = _utc_now()
        status = obs.get("status")
        self._write_log(
            instance_id,
            f"[{_utc_now()}] {instance_id} exited with code {rc}\n",
            active.secrets,
        )
        if status in ("stopped", "exited", "failed"):
            # A manual stop (or one-shot tool already accounted for) should not restart.
            if status == "stopped":
                return
        data = None
        try:
            data = instances.instance_secrets(self.store, instance_id)
        except Exception:  # noqa: BLE001
            pass
        mode = str((data or {}).get("plugin", {}).get("mode") or "service")
        if mode == "tool":
            obs["status"] = "exited" if rc == 0 else "failed"
            obs["error"] = None if rc == 0 else f"Exited with code {rc}"
            obs["next_restart"] = None
            return
        if self._desired.get(instance_id) != "running":
            obs["status"] = "stopped" if rc == 0 else "failed"
            return
        obs["error"] = f"Process exited unexpectedly with code {rc}."
        uptime = max(0.0, time.monotonic() - active.started_mono)
        self._schedule_restart_locked(instance_id, obs, uptime=uptime)

    def _background(self) -> None:
        while not self._stop_event.wait(0.15):
            try:
                with self._lock:
                    self._reap_locked()
            except Exception:  # noqa: BLE001 - supervisor loop must stay alive
                pass
