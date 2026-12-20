from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from chavanni_ext.client import (
    ChavanniClient,
    ChavanniError,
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
