"""Disposable Chavanni instance for end-to-end tests.

Runs the current checkout's CLI (`CHAVANNI_BIN`) or a published image (`CHAVANNI_DOCKER_IMAGE`)
from a temporary data folder seeded with demo data. Tests use the public HTTP contract and the
documented `chavanni auth create-session` test helper; nothing imports Chavanni code.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

import httpx

from chavanni_ext.client import ChavanniClient


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _chavanni_prefix() -> list[str]:
    binary = os.environ.get("CHAVANNI_BIN")
    if binary:
        return [binary]
    found = shutil.which("chavanni")
    if found:
        return [found]
    core_dir = Path(os.environ.get("CHAVANNI_CORE_DIR", "")) if os.environ.get("CHAVANNI_CORE_DIR") else None
    if core_dir is None:
        sibling = Path(__file__).resolve().parents[2] / "chavanni"
        if (sibling / "pyproject.toml").is_file():
            core_dir = sibling
    if core_dir is not None:
        return ["uv", "run", "--directory", str(core_dir), "chavanni"]
    raise RuntimeError(
        "No Chavanni instance is available: set CHAVANNI_BIN to the chavanni command, "
        "CHAVANNI_CORE_DIR to a Chavanni checkout, or CHAVANNI_DOCKER_IMAGE to an image."
    )


def _wait_health(url: str, timeout: float = 30.0) -> None:
    deadline = time.time() + timeout
    last_error: Exception | None = None
    while time.time() < deadline:
        try:
            response = httpx.get(f"{url}/api/health", timeout=2.0)
            if response.status_code == 200:
                return
        except httpx.HTTPError as exc:
            last_error = exc
        time.sleep(0.15)
    raise RuntimeError(f"Chavanni did not become healthy at {url}: {last_error}")


class DisposableChavanni:
    def __init__(self) -> None:
        self.image = os.environ.get("CHAVANNI_DOCKER_IMAGE", "").strip()
        self.port = _free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.origin = self.url
        self.session_id = ""
        self._tmp: tempfile.TemporaryDirectory[str] | None = None
        self.data_dir = Path()
        self.config_dir = Path()
        self.proc: subprocess.Popen[bytes] | None = None
        self.container: str | None = None
        self.env: dict[str, str] = {}

    @property
    def docker(self) -> bool:
        return bool(self.image)

    def start(self) -> DisposableChavanni:
        if self.docker:
            self._start_docker()
        else:
            self._start_local()
        _wait_health(self.url)
        return self

    def _start_local(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="chavanni-e2e-")
        root = Path(self._tmp.name)
        self.data_dir = root / "data"
        self.config_dir = root / "config"
        self.env = {
            **os.environ,
            "CHAVANNI_DATA_DIR": str(self.data_dir),
            "CHAVANNI_CONFIG_DIR": str(self.config_dir),
            "CHAVANNI_HOSTNAME": "localhost",
            "CHAVANNI_RP_ID": "localhost",
            "CHAVANNI_ORIGIN": self.origin,
            "CHAVANNI_COOKIE_SECURE": "0",
        }
        prefix = _chavanni_prefix()
        self._run_cli([*prefix, "migrate"], check=True)
        self._run_cli([*prefix, "seed-demo"], check=True)
        session_out = self._run_cli([*prefix, "auth", "create-session"], check=True)
        self.session_id = session_out.strip().splitlines()[-1].strip()
        self._spawn_web()

    def _spawn_web(self) -> None:
        prefix = _chavanni_prefix()
        self.proc = subprocess.Popen(
            [*prefix, "web", "--host", "127.0.0.1", "--port", str(self.port)],
            env=self.env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def _start_docker(self) -> None:
        self.container = f"chavanni-e2e-{uuid.uuid4().hex[:10]}"
        result = subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--rm",
                "--name",
                self.container,
                "-p",
                f"127.0.0.1:{self.port}:8765",
                "-e",
                "CHAVANNI_HOSTNAME=localhost",
                "-e",
                "CHAVANNI_RP_ID=localhost",
                "-e",
                f"CHAVANNI_ORIGIN={self.origin}",
                "-e",
                "CHAVANNI_COOKIE_SECURE=0",
                "-e",
                "CHAVANNI_FORWARDED_ALLOW_IPS=*",
                self.image,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(f"Could not start {self.image}: {result.stderr}")
        _wait_health(self.url, timeout=60.0)
        self._docker_cli(["seed-demo"], check=True)
        self.session_id = self._docker_cli(["auth", "create-session"], check=True).strip().splitlines()[-1]

    def _run_cli(self, command: list[str], *, check: bool = False) -> str:
        result = subprocess.run(
            command, env=self.env, capture_output=True, text=True, check=False
        )
        if check and result.returncode != 0:
            raise RuntimeError(f"{command} failed: {result.stderr}")
        return result.stdout

    def _docker_cli(self, args: list[str], *, check: bool = False) -> str:
        assert self.container is not None
        result = subprocess.run(
            ["docker", "exec", self.container, "chavanni", *args],
            capture_output=True,
            text=True,
            check=False,
        )
        if check and result.returncode != 0:
            raise RuntimeError(f"docker exec chavanni {args} failed: {result.stderr}")
        return result.stdout

    def restart(self) -> None:
        if self.docker:
            assert self.container is not None
            result = subprocess.run(
                ["docker", "restart", self.container], capture_output=True, text=True, check=False
            )
            if result.returncode != 0:
                raise RuntimeError(f"docker restart failed: {result.stderr}")
            _wait_health(self.url, timeout=60.0)
            return
        if self.proc is not None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
            self.proc = None
        self._spawn_web()
        _wait_health(self.url)

    def stop(self) -> None:
        if self.docker:
            if self.container:
                subprocess.run(
                    ["docker", "rm", "-f", self.container],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.container = None
            return
        if self.proc is not None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
            self.proc = None
        if self._tmp is not None:
            self._tmp.cleanup()
            self._tmp = None

    def __enter__(self) -> DisposableChavanni:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()

    # -- HTTP helpers --------------------------------------------------------------------
    def _owner_headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {
            "Cookie": f"chavanni_session={self.session_id}",
            "Origin": self.origin,
        }
        if extra:
            headers.update(extra)
        return headers

    def owner(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        content: bytes | None = None,
        data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
    ) -> Any:
        with httpx.Client(base_url=self.url, timeout=20.0) as client:
            response = client.request(
                method,
                path,
                json=json_body,
                content=content,
                data=data,
                files=files,
                headers=self._owner_headers(),
            )
        if response.status_code >= 400:
            raise RuntimeError(f"owner {method} {path} failed ({response.status_code}): {response.text}")
        return response.json()

    def create_extension(
        self,
        manifest_path: Path | str | None,
        *,
        name: str,
        scopes: list[str] | None = None,
        trust_level: str = "review",
        settings_values: dict[str, Any] | None = None,
        pan_ids: list[str] | None = None,
        expires_in_days: int | None = 90,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"name": name, "trust_level": trust_level}
        if manifest_path is not None:
            body["manifest_toml"] = Path(manifest_path).read_text(encoding="utf-8")
        if scopes is not None:
            body["scopes"] = scopes
        if settings_values:
            body["settings_values"] = settings_values
        if pan_ids is not None:
            body["pan_ids"] = pan_ids
        body["expires_in_days"] = expires_in_days
        return self.owner("POST", "/api/settings/extensions", json_body=body)

    def client(self, registration: dict[str, Any]) -> ChavanniClient:
        ext = registration["extension"]
        return ChavanniClient(
            self.url,
            registration["token"],
            extension_id=ext["id"],
            version=ext["version"],
        )

    def inbox_items(self, *, include_history: bool = False) -> list[dict[str, Any]]:
        qs = "?include_history=true" if include_history else ""
        return self.owner("GET", f"/api/inbox/review{qs}")["items"]

    def db_exec(self, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        """Seed fixture rows into the disposable database (prices/snapshots) and read back."""
        import json

        payload = json.dumps({"sql": sql, "params": list(params)})
        if self.docker:
            assert self.container is not None
            script = (
                "import json,os,sqlite3,sys;"
                "p=json.loads(sys.stdin.read());"
                "c=sqlite3.connect(os.environ.get('CHAVANNI_DATA_DIR','/data') + '/chavanni.db');"
                "cur=c.execute(p['sql'], p['params']);"
                "rows=cur.fetchall() if cur.description else [];"
                "c.commit();"
                "print(json.dumps(rows))"
            )
            result = subprocess.run(
                ["docker", "exec", "-i", self.container, "python", "-c", script],
                input=payload,
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode != 0:
                raise RuntimeError(f"db_exec failed: {result.stderr}")
            return [tuple(r) for r in json.loads(result.stdout)]
        import sqlite3

        conn = sqlite3.connect(str(self.data_dir / "chavanni.db"))
        try:
            cur = conn.execute(sql, params)
            rows = [tuple(r) for r in cur.fetchall()] if cur.description else []
            conn.commit()
            return rows
        finally:
            conn.close()


@contextlib.contextmanager
def disposable() -> Iterator[DisposableChavanni]:
    instance = DisposableChavanni().start()
    try:
        yield instance
    finally:
        instance.stop()
