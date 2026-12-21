from __future__ import annotations

import json
import os
import signal
import stat
import time
from pathlib import Path

import httpx
import pytest

from chavanni_runner import cli
from chavanni_runner.server import RunnerServer
from chavanni_runner.supervisor import Supervisor
from chavanni_runner.store import RunnerError, RunnerStore


def _market_source(root: Path, *, mode: str = "service", script: str | None = None, env=None):
    plugin = root / "extensions" / "demo"
    plugin.mkdir(parents=True, exist_ok=True)
    (root / "chavanni-marketplace.json").write_text(
        json.dumps(
            {
                "schema": "chavanni-marketplace/1",
                "id": "demo-market",
                "name": "Demo market",
                "plugins": [
                    {
                        "id": "demo-ext",
                        "name": "Demo extension",
                        "version": "0.1.0",
                        "description": "demo",
                        "path": "extensions/demo",
                    }
                ],
            }
        )
    )
    (plugin / "chavanni-extension.toml").write_text(
        'id = "demo-ext"\nversion = "0.1.0"\ncontract = "chavanni/1"\n'
    )
    meta = {
        "schema": "chavanni-runner-plugin/1",
        "mode": mode,
        "command": ["python3", "plugin.py"],
        "env": list(env or []),
    }
    if mode == "tool":
        meta["usage"] = "plugin.py [arguments]"
    (plugin / "runner.json").write_text(json.dumps(meta))
    if script is None:
        if mode == "service":
            script = (
                "import os, sys, time\n"
                "print('TOKEN=' + os.environ.get('DEMO_TOKEN', '') + "
                "' URL=' + os.environ.get('CHAVANNI_URL', '') + "
                "' EXT=' + os.environ.get('CHAVANNI_EXTENSION_ID', ''), flush=True)\n"
                "time.sleep(60)\n"
            )
        else:
            script = "print('tool done', flush=True)\n"
    if mode == "tool" and not script.startswith("#!"):
        script = "#!/usr/bin/env python3\n" + script
    plugin_file = plugin / "plugin.py"
    plugin_file.write_text(script)
    if mode == "tool":
        plugin_file.chmod(0o755)
    return plugin


def _start_server(tmp_path: Path, **options):
    store = RunnerStore(tmp_path / "home")
    supervisor_options = {
        "restart_base": 0.05,
        "restart_max": 0.2,
        "max_restarts": 3,
        "stop_grace": 1.0,
        **options,
    }
    server = RunnerServer(store, port=0, supervisor_options=supervisor_options)
    server.start_background()
    return store, server


def _client(server: RunnerServer) -> httpx.Client:
    return httpx.Client(
        base_url=server.base_url,
        headers={"Authorization": f"Bearer {server.token}"},
        timeout=5.0,
    )


def _wait(predicate, timeout: float = 5.0, interval: float = 0.05):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"condition not met; last={last!r}")


def test_http_auth_host_origin_and_instance_secrets(tmp_path: Path):
    store, server = _start_server(tmp_path)
    source = tmp_path / "market"
    _market_source(source, env=["DEMO_TOKEN"])
    try:
        with httpx.Client(base_url=server.base_url, timeout=5.0) as raw:
            assert raw.get("/api/health").status_code == 401
            assert raw.get(
                "/api/health", headers={"Authorization": "Bearer wrong"}
            ).status_code == 401
        with _client(server) as client:
            assert client.get("/api/health").json()["ok"] is True
            assert client.get("/api/health", headers={"Host": "evil.test"}).status_code == 400
            r = client.post(
                "/api/marketplaces",
                json={"name": "demo", "source": str(source)},
                headers={"Origin": "http://evil.example"},
            )
            assert r.status_code == 403
            r = client.post("/api/marketplaces", json={"name": "demo", "source": str(source)})
            assert r.status_code == 201, r.text
            r = client.post("/api/plugins/demo-ext/install", json={})
            assert r.status_code == 400 and "trust" in r.json()["error"].lower()
            r = client.post(
                "/api/plugins/demo-ext/install",
                json={"trust": True},
                headers={"Origin": server.base_url},
            )
            assert r.status_code == 200, r.text
            # Instance input validation.
            bad = client.post(
                "/api/instances",
                json={
                    "name": "Mail",
                    "plugin_id": "demo-ext",
                    "chavanni_url": "http://127.0.0.1:8765",
                    "extension_id": "mail-fetcher",
                    "token": "chv_secret_token_value",
                    "env": {"NOT_DECLARED": "x"},
                },
            )
            assert bad.status_code == 400 and "declared" in bad.json()["error"].lower()
            r = client.post(
                "/api/instances",
                json={
                    "name": "Mail",
                    "plugin_id": "demo-ext",
                    "chavanni_url": "http://127.0.0.1:8765/",
                    "extension_id": "mail-fetcher",
                    "token": "chv_secret_token_value",
                    "env": {"DEMO_TOKEN": "secret_env_value"},
                },
            )
            assert r.status_code == 201, r.text
            inst = r.json()
            assert inst["id"] == "mail"
            assert inst["chavanni_url"] == "http://127.0.0.1:8765"
            assert inst["has_token"] is True
            assert inst["env_set"] == {"DEMO_TOKEN": True}
            assert "chv_secret_token_value" not in r.text
            assert "secret_env_value" not in r.text
            secret_path = store.instance_env_path("mail")
            assert stat.S_IMODE(secret_path.stat().st_mode) == 0o600
            secrets = json.loads(secret_path.read_text())
            assert secrets["CHAVANNI_TOKEN"] == "chv_secret_token_value"
            state_raw = store.state_path.read_text()
            assert "chv_secret_token_value" not in state_raw
            assert "secret_env_value" not in state_raw
            # Update secrets without echoing old/new values.
            r = client.patch(
                "/api/instances/mail",
                json={"token": "chv_new_secret_value", "env": {"DEMO_TOKEN": "new_env"}},
            )
            assert r.status_code == 200, r.text
            assert "chv_new_secret_value" not in r.text and "new_env" not in r.text
            secrets = json.loads(secret_path.read_text())
            assert secrets["CHAVANNI_TOKEN"] == "chv_new_secret_value"
            assert secrets["DEMO_TOKEN"] == "new_env"
            # Service plugins reject tool arguments.
            r = client.post("/api/instances/mail/start", json={"arguments": ["x"]})
            assert r.status_code == 400 and "tool plugins" in r.json()["error"].lower()
            # Uninstall blocked while instance exists.
            r = client.delete("/api/plugins/demo-ext")
            assert r.status_code == 400 and "used by instance" in r.json()["error"].lower()
            # Removing the instance clears state/secrets and unblocks uninstall.
            assert client.delete("/api/instances/mail").status_code == 200
            assert not secret_path.exists()
            assert client.delete("/api/plugins/demo-ext").status_code == 200
    finally:
        server.stop()


def test_service_lifecycle_log_redaction_restart_and_single_lock(tmp_path: Path):
    source = tmp_path / "market"
    _market_source(source, env=["DEMO_TOKEN"])
    store, server = _start_server(tmp_path)
    try:
        with pytest.raises(RunnerError, match="already running"):
            RunnerServer(store, port=0)
        with _client(server) as client:
            assert client.post(
                "/api/marketplaces", json={"name": "demo", "source": str(source)}
            ).status_code == 201
            assert client.post(
                "/api/plugins/demo-ext/install", json={"trust": True}
            ).status_code == 200
            r = client.post(
                "/api/instances",
                json={
                    "name": "Service One",
                    "plugin_id": "demo-ext",
                    "chavanni_url": "http://127.0.0.1:8765",
                    "extension_id": "mail-fetcher-2",
                    "token": "chv_token_secret_123",
                    "env": {"DEMO_TOKEN": "env_secret_456"},
                    "start": True,
                },
            )
            assert r.status_code == 201, r.text
            iid = r.json()["id"]

            def running():
                data = client.get(f"/api/instances/{iid}").json()
                return data if data["runtime"]["status"] == "running" else None

            data = _wait(running)
            pid = data["runtime"]["pid"]
            assert pid and data["runtime"]["desired_state"] == "running"
            _wait(
                lambda: "TOKEN=[redacted]" in client.get(f"/api/instances/{iid}/logs").json()["text"]
            )
            logs = client.get(f"/api/instances/{iid}/logs").json()["text"]
            assert "chv_token_secret_123" not in logs and "env_secret_456" not in logs
            assert "URL=http://127.0.0.1:8765" in logs and "EXT=mail-fetcher-2" in logs
            # Stop persists desired_state and kills the process.
            data = client.post(f"/api/instances/{iid}/stop").json()
            assert data["runtime"]["status"] == "stopped"
            assert data["desired_state"] == "stopped"
            with pytest.raises(ProcessLookupError):
                os.kill(pid, 0)
            # Start again and simulate a crash: supervisor restarts with backoff.
            client.post(f"/api/instances/{iid}/start")
            data = _wait(running)
            new_pid = data["runtime"]["pid"]
            os.kill(new_pid, signal.SIGKILL)
            data = _wait(
                lambda: (
                    d
                    if (d := client.get(f"/api/instances/{iid}").json())["runtime"]["status"]
                    == "running"
                    and d["runtime"]["pid"] != new_pid
                    else None
                )
            )
            assert data["runtime"]["restarts"] >= 1
            # Explicit restart replaces the process.
            old = data["runtime"]["pid"]
            data = client.post(f"/api/instances/{iid}/restart").json()
            assert data["runtime"]["status"] == "running" and data["runtime"]["pid"] != old
            # Logs survive and remain redacted.
            logs = client.get(f"/api/instances/{iid}/logs?lines=200").json()["text"]
            assert "chv_token_secret_123" not in logs and "env_secret_456" not in logs
            client.post(f"/api/instances/{iid}/stop")
    finally:
        server.stop()


def test_tool_mode_and_crash_loop_and_cli(tmp_path: Path, capsys):
    tool_source = tmp_path / "tool-market"
    _market_source(tool_source, mode="tool")
    crash_source = tmp_path / "crash-market"
    crash_root = crash_source / "extensions" / "crash"
    crash_root.mkdir(parents=True)
    (crash_source / "chavanni-marketplace.json").write_text(
        json.dumps(
            {
                "schema": "chavanni-marketplace/1",
                "id": "crash",
                "name": "Crash",
                "plugins": [
                    {
                        "id": "crash-ext",
                        "name": "Crash ext",
                        "version": "0.1.0",
                        "description": "",
                        "path": "extensions/crash",
                    }
                ],
            }
        )
    )
    (crash_root / "chavanni-extension.toml").write_text(
        'id = "crash-ext"\nversion = "0.1.0"\ncontract = "chavanni/1"\n'
    )
    (crash_root / "runner.json").write_text(
        json.dumps(
            {
                "schema": "chavanni-runner-plugin/1",
                "mode": "service",
                "command": ["python3", "plugin.py"],
                "env": [],
            }
        )
    )
    (crash_root / "plugin.py").write_text("import sys; print('boom'); sys.exit(2)\n")
    store, server = _start_server(tmp_path, max_restarts=2)
    try:
        with _client(server) as client:
            client.post("/api/marketplaces", json={"name": "tool", "source": str(tool_source)})
            client.post("/api/marketplaces", json={"name": "crash", "source": str(crash_source)})
            assert client.post("/api/plugins/demo-ext/install", json={"trust": True}).status_code == 200
            assert client.post("/api/plugins/crash-ext/install", json={"trust": True}).status_code == 200
            r = client.post(
                "/api/instances",
                json={
                    "name": "Tool Run",
                    "plugin_id": "demo-ext",
                    "chavanni_url": "http://127.0.0.1:8765",
                    "extension_id": "tool-ext",
                    "token": "chv_tool_token_123",
                },
            )
            tool_id = r.json()["id"]
            r = client.post(f"/api/instances/{tool_id}/start")
            assert r.status_code == 200
            _wait(
                lambda: client.get(f"/api/instances/{tool_id}").json()["runtime"]["status"]
                in ("exited", "failed")
            )
            data = client.get(f"/api/instances/{tool_id}").json()
            assert data["runtime"]["status"] == "exited" and data["runtime"]["return_code"] == 0
            time.sleep(0.2)
            assert client.get(f"/api/instances/{tool_id}").json()["runtime"]["restarts"] == 0
            assert "tool done" in client.get(f"/api/instances/{tool_id}/logs").json()["text"]
            # Crash-loop detection stops auto restarts.
            r = client.post(
                "/api/instances",
                json={
                    "name": "Crash Loop",
                    "plugin_id": "crash-ext",
                    "chavanni_url": "http://127.0.0.1:8765",
                    "extension_id": "crash-ext",
                    "token": "chv_crash_token_123",
                },
            )
            crash_id = r.json()["id"]
            client.post(f"/api/instances/{crash_id}/start")
            _wait(
                lambda: client.get(f"/api/instances/{crash_id}").json()["runtime"]["status"]
                == "crash_loop"
            )
            assert "crash loop" in client.get(f"/api/instances/{crash_id}/logs").json()["text"].lower()
        # CLI commands talk to the running daemon.
        base_args = ["--home", str(store.home), "--port", str(server.port)]
        assert cli.main([*base_args, "status"]) == 0
        assert "Instances:" in capsys.readouterr().out
        assert cli.main([*base_args, "marketplace", "list"]) == 0
        assert "bundled" in capsys.readouterr().out
        assert cli.main([*base_args, "plugin", "list"]) == 0
        assert "demo-ext" in capsys.readouterr().out
        assert cli.main([*base_args, "instance", "list"]) == 0
        out = capsys.readouterr().out
        assert "Tool Run" in out and "Crash Loop" in out
        assert cli.main([*base_args, "instance", "logs", tool_id]) == 0
        assert "tool done" in capsys.readouterr().out
    finally:
        server.stop()


def test_redactor_overlapping_secrets_and_trust_bool_validation_and_proxy_env(tmp_path: Path, monkeypatch, capsys):
    from chavanni_runner.supervisor import _StreamRedactor

    redactor = _StreamRedactor(["prefix", "prefix-private-tail"])
    out = redactor.feed(b"value prefix-") + redactor.feed(b"private-tail end\n")
    assert out == b"value [redacted] end\n"

    source = tmp_path / "market"
    _market_source(source, env=["DEMO_TOKEN"])
    store, server = _start_server(tmp_path)
    try:
        with _client(server) as client:
            client.post("/api/marketplaces", json={"name": "demo", "source": str(source)})
            r = client.post("/api/plugins/demo-ext/install", json={"trust": "false"})
            assert r.status_code == 400 and "true or false" in r.json()["error"].lower()
            r = client.post("/api/plugins/demo-ext/install", json={"trust": 1})
            assert r.status_code == 400
            assert client.post(
                "/api/plugins/demo-ext/install", json={"trust": True}
            ).status_code == 200
        # CLI must ignore HTTP(S)_PROXY for localhost API calls and send the bearer token directly.
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
        monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
        base_args = ["--home", str(store.home), "--port", str(server.port)]
        assert cli.main([*base_args, "status"]) == 0
        assert "Runner version" in capsys.readouterr().out
    finally:
        server.stop()


def test_stop_kills_descendant_process_group(tmp_path: Path):
    script = (
        "import subprocess, time\n"
        "child = subprocess.Popen(['sleep', '60'])\n"
        "print('child=' + str(child.pid), flush=True)\n"
        "time.sleep(60)\n"
    )
    source = tmp_path / "market"
    _market_source(source, script=script)
    store, server = _start_server(tmp_path)
    try:
        with _client(server) as client:
            client.post("/api/marketplaces", json={"name": "demo", "source": str(source)})
            client.post("/api/plugins/demo-ext/install", json={"trust": True})
            r = client.post(
                "/api/instances",
                json={
                    "name": "Tree",
                    "plugin_id": "demo-ext",
                    "chavanni_url": "http://127.0.0.1:8765",
                    "extension_id": "tree-ext",
                    "token": "chv_tree_token_123",
                    "start": True,
                },
            )
            iid = r.json()["id"]

            def child_pid():
                text = client.get(f"/api/instances/{iid}/logs").json()["text"]
                for line in text.splitlines():
                    if line.startswith("child="):
                        return int(line.split("=", 1)[1])
                return None

            pid = _wait(child_pid)
            client.post(f"/api/instances/{iid}/stop")
            _wait(
                lambda: (lambda p: _pid_gone(p))(
                    pid
                ),
                timeout=5.0,
            )
    finally:
        server.stop()


def _pid_gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return False
    except ProcessLookupError:
        return True


def test_raw_malformed_requests_and_non_ascii_auth_are_handled(tmp_path: Path):
    import socket

    _, server = _start_server(tmp_path)
    try:
        port = server.port

        def raw(request: bytes) -> bytes:
            with socket.create_connection(("127.0.0.1", port), timeout=3.0) as sock:
                sock.sendall(request)
                chunks = []
                while True:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    chunks.append(chunk)
                return b"".join(chunks)

        r = raw(
            (
                b"GET /api/health HTTP/1.1\r\n"
                + f"Host: 127.0.0.1:{port}\r\n".encode()
                + b"Authorization: Bearer \xe9\r\nConnection: close\r\n\r\n"
            )
        )
        assert b" 401 " in r.split(b"\r\n", 1)[0]
        r = raw(
            (
                b"GET http://[ HTTP/1.1\r\n"
                + f"Host: 127.0.0.1:{port}\r\n".encode()
                + f"Authorization: Bearer {server.token}\r\n".encode()
                + b"Connection: close\r\n\r\n"
            )
        )
        assert b" 400 " in r.split(b"\r\n", 1)[0]
    finally:
        server.stop()


def test_server_init_failure_releases_lock_and_stop_without_serving_does_not_deadlock(tmp_path: Path):
    home = tmp_path / "home"
    store = RunnerStore(home)
    store.state_path.write_text("{corrupt")
    with pytest.raises(Exception):
        RunnerServer(store, port=0)
    # After fixing state, the same home can be acquired (no leaked flock/supervisor).
    store.state_path.unlink()
    server = RunnerServer(store, port=0)
    # Never called start_background/serve_forever; stop must still return promptly.
    t0 = time.monotonic()
    server.stop()
    assert time.monotonic() - t0 < 2.0
    server2 = RunnerServer(store, port=0)
    server2.stop()


def test_patch_name_does_not_restart_but_url_or_token_change_does(tmp_path: Path):
    source = tmp_path / "market"
    _market_source(source, env=["DEMO_TOKEN"])
    _, server = _start_server(tmp_path)
    try:
        with _client(server) as client:
            client.post("/api/marketplaces", json={"name": "demo", "source": str(source)})
            client.post("/api/plugins/demo-ext/install", json={"trust": True})
            r = client.post(
                "/api/instances",
                json={
                    "name": "Patch Me",
                    "plugin_id": "demo-ext",
                    "chavanni_url": "http://127.0.0.1:8765",
                    "extension_id": "patch-ext",
                    "token": "chv_patch_token_1",
                    "env": {"DEMO_TOKEN": "secret1"},
                    "start": True,
                },
            )
            iid = r.json()["id"]

            def pid():
                data = client.get(f"/api/instances/{iid}").json()
                return data["runtime"]["pid"] if data["runtime"]["status"] == "running" else None

            p1 = _wait(pid)
            r = client.patch(f"/api/instances/{iid}", json={"name": "Renamed"})
            assert r.status_code == 200
            assert r.json()["name"] == "Renamed"
            assert pid() == p1
            r = client.patch(f"/api/instances/{iid}", json={"token": "chv_patch_token_2"})
            assert r.status_code == 200
            p2 = _wait(lambda: (lambda x: x if x and x != p1 else None)(pid()))
            assert p2 != p1
            r = client.patch(
                f"/api/instances/{iid}", json={"chavanni_url": "http://127.0.0.1:9999"}
            )
            assert r.status_code == 200
            _wait(lambda: (lambda x: x if x and x != p2 else None)(pid()))
            client.post(f"/api/instances/{iid}/stop")
    finally:
        server.stop()


def test_local_ui_shell_has_nonce_csp_no_token_and_host_guard(tmp_path: Path):
    import re

    _, server = _start_server(tmp_path)
    try:
        with httpx.Client(base_url=server.base_url, timeout=5.0) as client:
            r = client.get("/")
            assert r.status_code == 200
            assert "text/html" in r.headers["content-type"]
            csp = r.headers["content-security-policy"]
            match = re.search(r"script-src 'nonce-([^']+)'", csp)
            assert match and "frame-ancestors 'none'" in csp and "default-src 'none'" in csp
            assert '__NONCE__' not in r.text and match.group(1) in r.text
            assert server.token not in r.text
            assert "Chavanni Runner" in r.text and "Add instance" in r.text
            assert "style=" not in r.text and "[hidden]" in r.text
            for css_class in (
                "row-start",
                "login-card",
                "mt4",
                "mt6",
                "mt10",
                "mb10",
                "check-row",
                "edit-card",
            ):
                assert "." + css_class in r.text
            assert "Run arguments" in r.text or "Run arguments for" in r.text
            assert "data-run-args-id" in r.text and "state.runArgs" in r.text
            assert "inst.env_set" in r.text and "inst.manifest_toml" in r.text
            assert "esc(draft.token)" not in r.text
            assert "state.addDraft.token = \"\"" in r.text
            assert 'activeEl.tagName' in r.text and 'state.showAdd || state.editingId !== null' in r.text
            bad = client.get("/", headers={"Host": "evil.test"})
            assert bad.status_code == 400
            assert server.token not in bad.text
    finally:
        server.stop()


def test_tool_arguments_from_api_and_cli(tmp_path: Path, capsys):
    source = tmp_path / "tool-args-market"
    _market_source(
        source,
        mode="tool",
        script=(
            "import json, os, sys, time\n"
            "if 'wait' in sys.argv[1:]: time.sleep(0.8)\n"
            "print(json.dumps(sys.argv[1:]), flush=True)\n"
            "if len(sys.argv) > 1 and os.path.isfile(sys.argv[1]):\n"
            "    print('FILE=' + open(sys.argv[1], encoding='utf-8').read().strip(), flush=True)\n"
        ),
    )
    _, server = _start_server(tmp_path)
    try:
        with _client(server) as client:
            assert client.post(
                "/api/marketplaces", json={"name": "args", "source": str(source)}
            ).status_code == 201
            assert client.post(
                "/api/plugins/demo-ext/install", json={"trust": True}
            ).status_code == 200
            tool_dir = tmp_path / "work"
            tool_dir.mkdir()
            (tool_dir / "input.txt").write_text("hello-from-workdir\n", encoding="utf-8")
            (tool_dir / "plugin.py").write_text(
                "print('HIJACKED plugin.py from workdir', flush=True)\n", encoding="utf-8"
            )
            base_instance = {
                "name": "Arg Tool",
                "plugin_id": "demo-ext",
                "chavanni_url": "http://127.0.0.1:8765",
                "extension_id": "arg-ext",
                "token": "chv_arg_token",
            }
            bad_dir = client.post(
                "/api/instances", json={**base_instance, "workdir": "relative/path"}
            )
            assert bad_dir.status_code == 400
            missing_dir = client.post(
                "/api/instances", json={**base_instance, "workdir": str(tool_dir / "nope")}
            )
            assert missing_dir.status_code == 400
            r = client.post("/api/instances", json={**base_instance, "workdir": str(tool_dir)})
            assert r.status_code == 201, r.text
            assert r.json()["workdir"] == str(tool_dir.resolve())
            iid = r.json()["id"]

            def logs_contain(expected: str) -> bool:
                text = client.get(f"/api/instances/{iid}/logs?lines=500").json()["text"]
                return expected in text

            # Concurrent tool start is rejected instead of silently discarding arguments.
            r = client.post(f"/api/instances/{iid}/start", json={"arguments": ["input.txt", "wait"]})
            assert r.status_code == 200, r.text
            r = client.post(f"/api/instances/{iid}/start", json={"arguments": ["other"]})
            assert r.status_code == 400 and "already running" in r.json()["error"].lower()
            _wait(
                lambda: client.get(f"/api/instances/{iid}").json()["runtime"]["status"]
                == "exited"
            )
            assert _wait(lambda: logs_contain("FILE=hello-from-workdir"))
            assert "HIJACKED" not in client.get(f"/api/instances/{iid}/logs?lines=500").json()["text"]

            # Clearing workdir returns to default home; set it again for relative file args.
            r = client.patch(f"/api/instances/{iid}", json={"workdir": ""})
            assert r.status_code == 200 and r.json()["workdir"] is None
            r = client.patch(f"/api/instances/{iid}", json={"workdir": str(tool_dir)})
            assert r.status_code == 200 and r.json()["workdir"] == str(tool_dir.resolve())

            def run(arguments):
                r = client.post(
                    f"/api/instances/{iid}/start", json={"arguments": arguments}
                )
                assert r.status_code == 200, r.text
                _wait(
                    lambda: client.get(f"/api/instances/{iid}").json()["runtime"]["status"]
                    == "exited"
                )

            run('one "two words" \'three\'')
            assert _wait(lambda: logs_contain('["one", "two words", "three"]'))
            run(["a", "b c"])
            assert _wait(lambda: logs_contain('["a", "b c"]'))
            for bad in ("unterminated '", 5, ["x"] * 65, ["bad\x00arg"]):
                r = client.post(
                    f"/api/instances/{iid}/start", json={"arguments": bad}
                )
                assert r.status_code == 400, (bad, r.text)

            base_args = ["--home", str(server.store.home), "--port", str(server.port)]
            assert cli.main(
                [*base_args, "instance", "start", iid, "--arg", "cli one", "--arg", "cli-two"]
            ) == 0
            capsys.readouterr()
            _wait(
                lambda: (
                    client.get(f"/api/instances/{iid}").json()["runtime"]["status"]
                    == "exited"
                )
            )
            assert _wait(lambda: logs_contain('["cli one", "cli-two"]'))
    finally:
        server.stop()


def test_tool_missing_snapshot_script_is_rejected(tmp_path: Path):
    source = tmp_path / "missing-script-market"
    _market_source(source, mode="tool")
    meta_path = source / "extensions" / "demo" / "runner.json"
    meta = json.loads(meta_path.read_text())
    meta["command"] = ["python3", "missing.py"]
    meta_path.write_text(json.dumps(meta))
    _, server = _start_server(tmp_path)
    try:
        with _client(server) as client:
            assert client.post(
                "/api/marketplaces", json={"name": "missing", "source": str(source)}
            ).status_code == 201
            assert client.post(
                "/api/plugins/demo-ext/install", json={"trust": True}
            ).status_code == 200
            r = client.post(
                "/api/instances",
                json={
                    "name": "Missing Script",
                    "plugin_id": "demo-ext",
                    "chavanni_url": "http://127.0.0.1:8765",
                    "extension_id": "missing-ext",
                    "token": "chv_missing_token",
                },
            )
            iid = r.json()["id"]
            r = client.post(f"/api/instances/{iid}/start", json={})
            assert r.status_code == 400 and "missing snapshot" in r.json()["error"].lower()
    finally:
        server.stop()


def test_tool_command_script_paths_stay_in_snapshot(tmp_path: Path):
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "tool.py").write_text("print('ok')\n")
    base = {"mode": "tool", "command": ["python3", "tool.py"]}
    resolved_cmd, _ = Supervisor._build_command(None, base, snapshot)
    assert resolved_cmd == ["python3", str((snapshot / "tool.py").resolve())]
    worker = snapshot / "worker"
    worker.write_text("print('worker')\n")
    resolved_worker, _ = Supervisor._build_command(
        None, {"mode": "tool", "command": ["python3", "worker"]}, snapshot
    )
    assert resolved_worker == ["python3", str(worker.resolve())]
    bash_worker, _ = Supervisor._build_command(
        None, {"mode": "tool", "command": ["bash", "-e", "worker"]}, snapshot
    )
    assert bash_worker == ["bash", "-e", str(worker.resolve())]
    python_flag, _ = Supervisor._build_command(
        None, {"mode": "tool", "command": ["python3", "-u", "worker"]}, snapshot
    )
    assert python_flag == ["python3", "-u", str(worker.resolve())]
    args_cmd, _ = Supervisor._build_command(
        None,
        {
            "mode": "tool",
            "command": ["mytool", "--endpoint", "https://example.com/api", "sub/arg"],
        },
        snapshot,
    )
    assert args_cmd == ["mytool", "--endpoint", "https://example.com/api", "sub/arg"]
    for command in (
        ["python3", "missing.py"],
        ["python3", "missing-worker"],
        ["python3", "../plugin.py"],
        ["python3", "/tmp/plugin.py"],
        ["python3", "sub\\plugin.py"],
        ["python3", "-m", "package", "subcommand"],
        ["python3", "-c", "print(1)"],
        ["ruby", "-e", "puts 1"],
        ["bash", "-c", "echo hi"],
        ["python3", "-Z", "worker"],
        ["python3", "-W", "ignore", "worker"],
        ["node", "--require", "./bootstrap.js", "worker.js"],
        ["python3"],
    ):
        with pytest.raises(RunnerError):
            Supervisor._build_command(None, {"mode": "tool", "command": command}, snapshot)
