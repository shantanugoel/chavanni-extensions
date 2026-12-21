from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from chavanni_ext.client import (
    ChavanniClient,
    ChavanniCompatibilityError,
    ChavanniError,
    ensure_compatible,
    file_retry_key,
    run_action_loop,
)


def _client(handler) -> ChavanniClient:
    return ChavanniClient(
        "https://chavanni.test",
        "chv_token",
        extension_id="demo-ext",
        version="0.2.0",
        transport=httpx.MockTransport(handler),
    )


def test_headers_retry_keys_and_calls() -> None:
    seen: list[tuple[str, str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.read()
        seen.append(
            (
                request.method,
                request.url.path,
                {
                    "headers": dict(request.headers),
                    "body": body.decode("utf-8", errors="replace"),
                    "query": dict(request.url.params),
                },
            )
        )
        if request.url.path == "/api/ext/files":
            return httpx.Response(201, json={"id": "rcpt_1", "status": "staged"})
        if request.url.path == "/api/ext/statements":
            return httpx.Response(201, json={"id": "rcpt_2", "status": "needs_review"})
        if request.url.path == "/api/ext/changes":
            return httpx.Response(201, json={"id": "rcpt_3", "status": "needs_review"})
        if request.url.path == "/api/ext/reports":
            return httpx.Response(201, json={"id": "rcpt_4", "status": "applied"})
        if request.url.path == "/api/ext/events":
            return httpx.Response(200, json={"events": [], "next_cursor": 0})
        if request.url.path == "/api/ext/read/prices":
            return httpx.Response(200, json=[])
        return httpx.Response(200, json={"ok": True})

    with _client(handler) as client:
        assert client.submit_file("statement.pdf", content=b"pdf-bytes", retry_key=file_retry_key(b"pdf-bytes"))["id"] == "rcpt_1"
        assert client.submit_statement({"format": "chavanni-statement"}, retry_key="stmt-1")["id"] == "rcpt_2"
        assert client.propose_change([{"kind": "corporate_action"}], retry_key="chg-1")["id"] == "rcpt_3"
        assert client.publish_report({"kind": "card", "title": "Hi"}, retry_key="rep-1")["id"] == "rcpt_4"
        assert client.events(after=5)["next_cursor"] == 0
        assert client.read("prices", {"x": 1}) == []
        assert client.get_receipt("rcpt_1")["ok"] is True

    for method, path, info in seen:
        assert info["headers"]["authorization"] == "Bearer chv_token"
        assert info["headers"]["chavanni-contract"] == "chavanni/1"
        assert info["headers"]["chavanni-extension"] == "demo-ext/0.2.0"
    file_call = next(s for s in seen if s[1] == "/api/ext/files")
    assert "statement.pdf" in file_call[2]["body"] and "pdf-bytes" in file_call[2]["body"]
    assert "sha256:" in file_call[2]["body"]
    change_call = next(s for s in seen if s[1] == "/api/ext/changes")
    parsed = json.loads(change_call[2]["body"])
    assert parsed["retry_key"] == "chg-1" and parsed["operations"] == [{"kind": "corporate_action"}]
    assert next(s for s in seen if s[1] == "/api/ext/events")[2]["query"].get("after") == "5"


def test_errors_carry_plain_detail_message() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/changes"):
            return httpx.Response(
                400,
                json={"detail": {"message": "This action is already recorded.", "code": "dup"}},
            )
        return httpx.Response(409, json={"detail": "This retry key was already used."})

    with _client(handler) as client:
        with pytest.raises(ChavanniError) as exc:
            client.propose_change([], retry_key="k")
        assert exc.value.status == 400 and "already recorded" in str(exc.value)
        with pytest.raises(ChavanniError) as exc2:
            client.submit_file("a.csv", content=b"x", retry_key="k")
        assert exc2.value.status == 409 and "retry key" in str(exc2.value)


def test_action_loop_reports_progress_result_and_failure() -> None:
    events: list[tuple[str, str, dict[str, Any] | None]] = []
    queue = [
        {
            "invocation_id": "act_1",
            "action_id": "check_now",
            "parameters": {},
            "task_token": "cht_task1",
            "expires_at": "2030-01-01T00:00:00+00:00",
        },
        {
            "invocation_id": "act_2",
            "action_id": "check_now",
            "parameters": {},
            "task_token": "cht_task2",
            "expires_at": "2030-01-01T00:00:00+00:00",
        },
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = request.read()
        if path == "/api/ext/actions/next":
            inv = queue.pop(0) if queue else None
            return httpx.Response(200, json={"invocation": inv})
        payload = json.loads(body) if body else None
        events.append((path, request.headers["authorization"], payload))
        return httpx.Response(200, json={"ok": True})

    client = _client(handler)
    calls = []

    def work(invocation, task):
        calls.append((invocation["invocation_id"], task.token))
        task.progress(invocation["invocation_id"], message="Working", percent=50)
        return {"summary": "Delivered 1", "receipt_ids": ["rcpt_1"]}

    def boom(invocation, task):
        raise RuntimeError("mailbox refused login")

    # First invocation succeeds, second fails; iterations cover both claims.
    loop_client = _client(handler)
    queue[:] = [
        {
            "invocation_id": "act_1",
            "action_id": "check_now",
            "parameters": {},
            "task_token": "cht_task1",
            "expires_at": "2030-01-01T00:00:00+00:00",
        },
        {
            "invocation_id": "act_2",
            "action_id": "check_now",
            "parameters": {},
            "task_token": "cht_task2",
            "expires_at": "2030-01-01T00:00:00+00:00",
        },
    ]

    def handler2(invocation, task):
        if invocation["invocation_id"] == "act_1":
            return work(invocation, task)
        return boom(invocation, task)

    handled = run_action_loop(loop_client, handler2, wait=0.01, iterations=2)
    assert handled == 2
    progress = [e for e in events if e[0].endswith("/progress")]
    results = [e for e in events if e[0].endswith("/result")]
    assert progress and progress[0][1] == "Bearer cht_task1"
    assert results[0][2]["status"] == "done"
    assert results[0][2]["summary"] == "Delivered 1"
    assert results[0][2]["receipt_ids"] == ["rcpt_1"]
    assert results[1][2]["status"] == "failed"
    assert "refused login" in results[1][2]["error"]
    loop_client.close()
    client.close()


def test_action_loop_retries_transient_poll_errors_and_stops_on_auth() -> None:
    attempts = {"count": 0}
    queue = [
        {
            "invocation_id": "act_9",
            "action_id": "check_now",
            "parameters": {},
            "task_token": "cht_task9",
            "expires_at": "2030-01-01T00:00:00+00:00",
        }
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/ext/actions/next":
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise httpx.ConnectError("temporary network failure")
            if attempts["count"] == 2:
                return httpx.Response(503, json={"detail": "restarting"})
            inv = queue.pop(0) if queue else None
            return httpx.Response(200, json={"invocation": inv})
        return httpx.Response(200, json={"ok": True})

    sleeps: list[float] = []
    with _client(handler) as client:
        handled = run_action_loop(
            client,
            lambda invocation, task: {"summary": "ok"},
            wait=0.01,
            iterations=1,
            sleep=lambda delay: sleeps.append(delay),
            retry_base=2.0,
        )
    assert handled == 1
    assert attempts["count"] == 3
    assert sleeps == [2.0, 4.0]

    def unauthorized(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "token revoked"})

    with _client(unauthorized) as client:
        with pytest.raises(ChavanniError) as exc:
            run_action_loop(client, lambda inv, task: None, wait=0.01, iterations=1)
        assert exc.value.status == 401


def test_auto_check_interval_parses_bounds_and_off() -> None:
    from chavanni_ext.client import auto_check_interval_seconds

    assert auto_check_interval_seconds({"auto_check_minutes": 0}) is None
    assert auto_check_interval_seconds({"auto_check_minutes": ""}) is None
    assert auto_check_interval_seconds({"auto_check_minutes": None}) is None
    assert auto_check_interval_seconds({}) is None
    assert auto_check_interval_seconds({"auto_check_minutes": 30}) == 1800.0
    assert auto_check_interval_seconds({"auto_check_minutes": 7 * 24 * 60}) == 7 * 24 * 3600.0
    for bad in (-1, "soon", 999999, float("nan"), float("inf"), float("-inf"), True, False):
        with pytest.raises(ValueError):
            auto_check_interval_seconds({"auto_check_minutes": bad})


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _Task:
    def __init__(self) -> None:
        self.events: list[tuple[str, Any]] = []

    def progress(self, invocation_id: str, **kwargs: Any) -> None:
        self.events.append(("progress", kwargs))

    def complete_action(self, invocation_id: str, **kwargs: Any) -> None:
        self.events.append(("complete", kwargs))

    def close(self) -> None:
        self.events.append(("close", None))


class _LoopClient:
    def __init__(self, clock: _Clock, settings_values: dict[str, Any]) -> None:
        self.clock = clock
        self.settings_values = settings_values
        self.settings_calls = 0
        self.waits: list[float] = []
        self.queue: list[dict[str, Any]] = []
        self.release_at = 0.0
        self.tasks: list[tuple[str, _Task]] = []

    def settings(self) -> dict[str, Any]:
        self.settings_calls += 1
        return {"values": dict(self.settings_values)}

    def next_action(self, *, wait: float = 30.0) -> dict[str, Any] | None:
        self.waits.append(wait)
        if wait > 0:
            self.clock.advance(wait)
        if self.queue and self.clock() >= self.release_at:
            return self.queue.pop(0)
        return None

    def with_task_token(self, token: str) -> _Task:
        task = _Task()
        self.tasks.append((token, task))
        return task


def test_action_loop_runs_scheduled_checks_and_skips_catchup_after_long_work() -> None:
    from chavanni_ext.client import auto_check_interval_seconds

    clock = _Clock()
    client = _LoopClient(clock, {"auto_check_minutes": 1})
    runs: list[float] = []

    def scheduled() -> dict[str, Any]:
        runs.append(clock.now)
        if len(runs) == 1:
            clock.advance(100)  # simulated long check (more than one interval)
        return {"summary": f"run {len(runs)}"}

    logs: list[str] = []
    handled = run_action_loop(
        client,
        lambda inv, task: {"summary": "manual"},
        wait=30.0,
        iterations=4,
        log=logs.append,
        scheduled=scheduled,
        interval_seconds=lambda: auto_check_interval_seconds(client.settings()["values"]),
        clock=clock,
        settings_refresh_seconds=30.0,
    )
    assert handled == 0
    # First check at 60s, then the next check is 60s after the 100s run (no burst catch-up).
    assert runs == [60.0, 220.0]
    assert all(w <= 30.0 for w in client.waits)
    assert any("Scheduled check: run 1" in line for line in logs)


def test_action_loop_refreshes_disabled_setting_and_runs_when_enabled() -> None:
    from chavanni_ext.client import auto_check_interval_seconds

    clock = _Clock()
    client = _LoopClient(clock, {"auto_check_minutes": 0})
    runs: list[float] = []

    provider_calls = {"n": 0}

    def interval() -> float | None:
        provider_calls["n"] += 1
        if provider_calls["n"] == 2:
            client.settings_values["auto_check_minutes"] = 1
        return auto_check_interval_seconds(client.settings_values)

    handled = run_action_loop(
        client,
        lambda inv, task: None,
        wait=30.0,
        iterations=8,
        scheduled=lambda: (runs.append(clock.now), {"summary": "auto"})[1],
        interval_seconds=interval,
        clock=clock,
        settings_refresh_seconds=10.0,
    )
    assert handled == 0
    assert provider_calls["n"] >= 2
    assert runs, "enabling the setting should schedule without restarting"


def test_action_loop_serializes_manual_action_before_due_schedule_and_uses_task() -> None:
    clock = _Clock()
    client = _LoopClient(clock, {"auto_check_minutes": 1})
    client.release_at = 1.0
    client.queue.append(
        {
            "invocation_id": "act_1",
            "action_id": "check_now",
            "parameters": {},
            "task_token": "cht_task1",
            "expires_at": "2030-01-01T00:00:00+00:00",
        }
    )
    order: list[str] = []

    def scheduled() -> dict[str, Any]:
        order.append("scheduled")
        return {"summary": "scheduled"}

    handled = run_action_loop(
        client,
        lambda inv, task: (order.append("manual"), {"summary": "manual"})[1],
        wait=30.0,
        iterations=3,
        scheduled=scheduled,
        interval_seconds=lambda: 60.0,
        clock=clock,
        settings_refresh_seconds=30.0,
    )
    assert handled == 1
    assert order[:2] == ["manual", "scheduled"]
    assert client.tasks and client.tasks[0][0] == "cht_task1"
    assert any(ev[0] == "complete" for ev in client.tasks[0][1].events)


def test_action_loop_scheduled_failure_continues_but_auth_failure_stops() -> None:
    clock = _Clock()
    client = _LoopClient(clock, {})
    calls = {"n": 0}

    def scheduled() -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("temporary mail error")

    logs: list[str] = []
    run_action_loop(
        client,
        lambda inv, task: None,
        wait=30.0,
        iterations=4,
        log=logs.append,
        scheduled=scheduled,
        interval_seconds=lambda: 60.0,
        clock=clock,
        settings_refresh_seconds=30.0,
    )
    assert calls["n"] == 2
    assert any("Scheduled check failed" in line for line in logs)

    clock2 = _Clock()
    client2 = _LoopClient(clock2, {})

    def revoked() -> None:
        raise ChavanniError(401, "token revoked")

    with pytest.raises(ChavanniError):
        run_action_loop(
            client2,
            lambda inv, task: None,
            wait=30.0,
            iterations=2,
            scheduled=revoked,
            interval_seconds=lambda: 60.0,
            clock=clock2,
            settings_refresh_seconds=30.0,
        )

    # Bad interval config disables automatic work and logs instead of crashing.
    clock3 = _Clock()
    client3 = _LoopClient(clock3, {})

    def bad_interval() -> float:
        raise ValueError("auto_check_minutes must be zero or positive")

    handled = run_action_loop(
        client3,
        lambda inv, task: None,
        wait=30.0,
        iterations=2,
        log=logs.append,
        scheduled=lambda: {"summary": "should not run"},
        interval_seconds=bad_interval,
        clock=clock3,
        settings_refresh_seconds=30.0,
    )
    assert handled == 0
    assert any("Invalid auto-check interval" in line for line in logs)


def test_action_loop_refreshes_settings_before_due_work_when_both_deadlines_coincide() -> None:
    clock = _Clock()
    client = _LoopClient(clock, {})
    runs: list[float] = []

    def interval() -> float | None:
        return 60.0 if clock.now < 45 else None

    handled = run_action_loop(
        client,
        lambda inv, task: None,
        wait=30.0,
        iterations=2,
        scheduled=lambda: (runs.append(clock.now), {"summary": "auto"})[1],
        interval_seconds=interval,
        clock=clock,
        settings_refresh_seconds=30.0,
    )
    assert handled == 0
    assert clock.now == 60.0
    assert runs == []


def test_action_loop_without_scheduled_callback_ignores_interval_and_does_not_busy_loop() -> None:
    clock = _Clock()
    client = _LoopClient(clock, {})
    calls = {"n": 0}

    def interval() -> float:
        calls["n"] += 1
        return 1.0

    handled = run_action_loop(
        client,
        lambda inv, task: None,
        wait=30.0,
        iterations=3,
        interval_seconds=interval,
        scheduled=None,
        clock=clock,
        settings_refresh_seconds=30.0,
    )
    assert handled == 0
    assert calls["n"] == 0
    assert client.waits == [30.0, 30.0, 30.0]
    assert clock.now == 90.0


def test_action_loop_transient_settings_failure_preserves_previous_interval() -> None:
    clock = _Clock()
    client = _LoopClient(clock, {})
    runs: list[float] = []
    calls = {"n": 0}

    def interval() -> float:
        calls["n"] += 1
        if calls["n"] == 2:
            raise ChavanniError(503, "server busy")
        return 60.0

    logs: list[str] = []
    run_action_loop(
        client,
        lambda inv, task: None,
        wait=30.0,
        iterations=3,
        log=logs.append,
        scheduled=lambda: (runs.append(clock.now), {"summary": "auto"})[1],
        interval_seconds=interval,
        clock=clock,
        settings_refresh_seconds=30.0,
    )
    assert runs == [60.0]
    assert any("keeping previous setting" in line for line in logs)


def test_ensure_compatible_reads_connection_features_and_old_chavanni_fallback() -> None:
    calls: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(dict(request.headers))
        if request.url.path == "/api/ext/connection":
            return httpx.Response(
                200,
                json={
                    "contracts": ["chavanni/1"],
                    "features": ["actions.long_poll", "reports.cards"],
                    "manifest_sha256": "abc",
                },
            )
        return httpx.Response(404, json={"detail": "Not Found"})

    with _client(handler) as client:
        info = client.ensure_compatible(["actions.long_poll"])
        assert info["manifest_sha256"] == "abc"
        assert ensure_compatible(client, ["reports.cards"])["features"] == [
            "actions.long_poll",
            "reports.cards",
        ]
        with pytest.raises(ChavanniCompatibilityError, match="future.feature"):
            client.ensure_compatible(["future.feature"])
        assert calls[0]["authorization"] == "Bearer chv_token"
        assert calls[0]["chavanni-contract"] == "chavanni/1"
        assert calls[0]["chavanni-extension"] == "demo-ext/0.2.0"

    def old_core(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"detail": "Not Found"})

    with _client(old_core) as client:
        assert client.ensure_compatible([])["features"] == []
        with pytest.raises(ChavanniCompatibilityError, match="actions.long_poll"):
            client.ensure_compatible(["actions.long_poll"])

    def unsupported_contract(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"contracts": ["chavanni/2"], "features": []})

    with _client(unsupported_contract) as client:
        with pytest.raises(ChavanniCompatibilityError, match="contract"):
            client.ensure_compatible([])
