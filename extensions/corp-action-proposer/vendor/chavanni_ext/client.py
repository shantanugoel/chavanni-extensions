"""Small synchronous client for the public chavanni/1 extension contract.

Only HTTP endpoints documented in the contract are used; no Chavanni code is imported.
"""

from __future__ import annotations

import hashlib
import json
import math
import mimetypes
import os
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx

CONTRACT = "chavanni/1"


class ChavanniError(RuntimeError):
    """A refused or failed call to Chavanni, carrying the plain detail message."""

    def __init__(self, status: int, message: str, detail: Any = None, body: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.detail = detail
        self.body = body


class ChavanniCompatibilityError(RuntimeError):
    """The extension needs a contract or feature this Chavanni does not support."""


def _error_message(detail: Any) -> str:
    if isinstance(detail, dict):
        for key in ("message", "error", "detail"):
            if isinstance(detail.get(key), str) and detail[key]:
                return str(detail[key])
        return json.dumps(detail, ensure_ascii=False)
    if detail is None:
        return ""
    return str(detail)


def file_retry_key(data: bytes, *, prefix: str = "sha256") -> str:
    """A stable retry key for a file: the same bytes always get the same key."""
    return f"{prefix}:{hashlib.sha256(data).hexdigest()}"


class ChavanniClient:
    """Talk to one Chavanni instance as one extension (or one task inside it)."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        extension_id: str,
        version: str = "0.1.0",
        contract: str = CONTRACT,
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.extension_id = extension_id
        self.version = version
        self.contract = contract
        self.timeout = timeout
        self._transport = transport
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=timeout,
            transport=transport,
            follow_redirects=False,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> ChavanniClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def with_task_token(self, task_token: str) -> ChavanniClient:
        """A client carrying the task-scoped token returned when an action is claimed."""
        return ChavanniClient(
            self.base_url,
            task_token,
            extension_id=self.extension_id,
            version=self.version,
            contract=self.contract,
            timeout=self.timeout,
            transport=self._transport,
        )

    def _headers(self, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Chavanni-Contract": self.contract,
            "Chavanni-Extension": f"{self.extension_id}/{self.version}",
        }
        if extra:
            headers.update(extra)
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        data: Mapping[str, Any] | None = None,
        files: Mapping[str, Any] | None = None,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> Any:
        try:
            response = self._client.request(
                method,
                path,
                json=json_body,
                data=data,
                files=files,
                params=params,
                headers=self._headers(headers),
                timeout=timeout if timeout is not None else self.timeout,
            )
        except httpx.HTTPError as exc:
            raise ChavanniError(0, f"Chavanni can't be reached at {self.base_url}: {exc}") from exc
        body: Any = None
        detail: Any = None
        try:
            body = response.json()
            if isinstance(body, dict):
                detail = body.get("detail")
        except ValueError:
            body = response.text
        if response.status_code >= 400:
            message = _error_message(detail) or f"Request failed ({response.status_code})"
            raise ChavanniError(response.status_code, message, detail, body)
        return body

    def connection_info(self) -> dict[str, Any]:
        """Read this connection's contracts/features/manifest/scopes from Chavanni."""
        body = self._request("GET", "/api/ext/connection")
        if not isinstance(body, dict):
            raise ChavanniError(0, "Chavanni returned invalid connection information.")
        return body

    def ensure_compatible(self, requires: Sequence[str] = ()) -> dict[str, Any]:
        """Fail clearly if Chavanni lacks the contract or required feature tokens.

        A 404 from /api/ext/connection means an older Chavanni with base chavanni/1 and no
        advertised features; extensions needing newer features fail with an actionable error.
        """
        try:
            info = self.connection_info()
        except ChavanniError as exc:
            if exc.status != 404:
                raise
            info = {"contracts": [CONTRACT], "features": []}
        contracts_raw = info.get("contracts")
        contracts = (
            [str(x) for x in contracts_raw]
            if isinstance(contracts_raw, list)
            else [CONTRACT]
        )
        if self.contract not in contracts:
            supported = ", ".join(contracts) if contracts else "none"
            raise ChavanniCompatibilityError(
                f"This extension requires contract '{self.contract}', but Chavanni supports "
                f"{supported}. Update Chavanni or use a compatible extension version."
            )
        features_raw = info.get("features")
        features = (
            {str(x) for x in features_raw}
            if isinstance(features_raw, list)
            else set()
        )
        missing = [str(item) for item in requires if str(item) not in features]
        if missing:
            raise ChavanniCompatibilityError(
                "This extension requires Chavanni feature(s) "
                + ", ".join(missing)
                + ", which this Chavanni does not advertise. Update Chavanni or use an older "
                "extension version."
            )
        return info

    # -- Door 2: ingest ------------------------------------------------------------------
    def submit_file(
        self,
        filename: str | bytes | Path,
        *,
        retry_key: str,
        content: bytes | None = None,
        expires_at: str | None = None,
        supersedes: str | None = None,
        content_type: str | None = None,
    ) -> dict[str, Any]:
        if isinstance(filename, (str, os.PathLike)) and content is None:
            path = Path(filename)
            raw = path.read_bytes()
            name = path.name
        else:
            raw = content if content is not None else b""
            name = str(filename)
        mime = content_type or mimetypes.guess_type(name)[0] or "application/octet-stream"
        data: dict[str, Any] = {"retry_key": retry_key}
        if expires_at:
            data["expires_at"] = expires_at
        if supersedes:
            data["supersedes"] = supersedes
        return self._request(
            "POST",
            "/api/ext/files",
            data=data,
            files={"file": (name, raw, mime)},
        )

    def submit_statement(
        self,
        statement: Mapping[str, Any],
        *,
        retry_key: str,
        expires_at: str | None = None,
        supersedes: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"retry_key": retry_key, "statement": dict(statement)}
        if expires_at:
            payload["expires_at"] = expires_at
        if supersedes:
            payload["supersedes"] = supersedes
        return self._request("POST", "/api/ext/statements", json_body=payload)

    # -- Door 3: change ------------------------------------------------------------------
    def propose_change(
        self,
        operations: Sequence[Mapping[str, Any]],
        *,
        retry_key: str,
        evidence: Mapping[str, Any] | None = None,
        owner_choice: Mapping[str, Any] | None = None,
        expires_at: str | None = None,
        supersedes: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "retry_key": retry_key,
            "operations": [dict(op) for op in operations],
            "evidence": dict(evidence or {}),
        }
        if owner_choice is not None:
            payload["owner_choice"] = dict(owner_choice)
        if expires_at:
            payload["expires_at"] = expires_at
        if supersedes:
            payload["supersedes"] = supersedes
        return self._request("POST", "/api/ext/changes", json_body=payload)

    # -- Door 4: show --------------------------------------------------------------------
    def publish_report(self, report: Mapping[str, Any], *, retry_key: str) -> dict[str, Any]:
        payload = dict(report)
        payload["retry_key"] = retry_key
        return self._request("POST", "/api/ext/reports", json_body=payload)

    # -- Receipts, events, settings ------------------------------------------------------
    def get_receipt(self, receipt_id: str) -> dict[str, Any]:
        return self._request("GET", f"/api/ext/receipts/{receipt_id}")

    def withdraw_receipt(self, receipt_id: str) -> dict[str, Any]:
        return self._request("DELETE", f"/api/ext/receipts/{receipt_id}")

    def events(self, *, after: int = 0, limit: int = 200) -> dict[str, Any]:
        return self._request("GET", "/api/ext/events", params={"after": after, "limit": limit})

    def settings(self) -> dict[str, Any]:
        return self._request("GET", "/api/ext/settings")

    # -- Door 1: read --------------------------------------------------------------------
    def read(self, tool: str, args: Mapping[str, Any] | None = None) -> Any:
        return self._request("POST", f"/api/ext/read/{tool}", json_body=dict(args or {}))

    # -- Actions -------------------------------------------------------------------------
    def next_action(self, *, wait: float = 30.0) -> dict[str, Any] | None:
        body = self._request(
            "GET",
            "/api/ext/actions/next",
            params={"wait": max(0.0, float(wait))},
            timeout=max(self.timeout, float(wait) + 10.0),
        )
        invocation = body.get("invocation") if isinstance(body, dict) else None
        return invocation if isinstance(invocation, dict) else None

    def progress(
        self,
        invocation_id: str,
        *,
        message: str | None = None,
        percent: float | None = None,
        stage: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if message is not None:
            payload["message"] = message
        if percent is not None:
            payload["percent"] = percent
        if stage is not None:
            payload["stage"] = stage
        return self._request(
            "POST", f"/api/ext/actions/{invocation_id}/progress", json_body=payload
        )

    def complete_action(
        self,
        invocation_id: str,
        *,
        status: str = "done",
        summary: str | None = None,
        receipt_ids: Sequence[str] | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"status": status}
        if summary is not None:
            payload["summary"] = summary
        if receipt_ids is not None:
            payload["receipt_ids"] = list(receipt_ids)
        if error is not None:
            payload["error"] = error
        return self._request(
            "POST", f"/api/ext/actions/{invocation_id}/result", json_body=payload
        )


ActionHandler = Callable[[Mapping[str, Any], ChavanniClient], Mapping[str, Any] | None]
ScheduledHandler = Callable[[], Mapping[str, Any] | None]
IntervalProvider = Callable[[], float | None]


def auto_check_interval_seconds(
    values: Mapping[str, Any],
    *,
    setting: str = "auto_check_minutes",
    max_minutes: float = 7 * 24 * 60,
) -> float | None:
    """Read a bounded auto-check interval from extension settings; 0/empty disables it."""
    raw = values.get(setting)
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool):
        raise ValueError(f"{setting} must be a number of minutes, not a boolean.")
    try:
        minutes = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{setting} must be a number of minutes.") from exc
    if not math.isfinite(minutes) or minutes < 0:
        raise ValueError(f"{setting} must be zero or a positive number of minutes.")
    if minutes == 0:
        return None
    if minutes > max_minutes:
        raise ValueError(f"{setting} must be at most {int(max_minutes)} minutes.")
    return minutes * 60.0


def _transient_poll_error(exc: ChavanniError) -> bool:
    return exc.status == 0 or exc.status in (408, 425, 429) or exc.status >= 500


def run_action_loop(
    client: ChavanniClient,
    handler: ActionHandler,
    *,
    wait: float = 30.0,
    iterations: int | None = None,
    stop_event: Any = None,
    log: Callable[[str], None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    retry_base: float = 1.0,
    retry_max: float = 30.0,
    scheduled: ScheduledHandler | None = None,
    interval_seconds: IntervalProvider | None = None,
    clock: Callable[[], float] = time.monotonic,
    settings_refresh_seconds: float = 30.0,
) -> int:
    """Long-poll for owner clicks and optionally run scheduled work in the same process.

    `handler(invocation, task_client)` returns an optional dict with `summary` and `receipt_ids`.
    Raising reports a failed invocation; Chavanni never re-runs it by itself.
    `scheduled()` runs on the instance client at the interval returned by `interval_seconds()`
    (None/0 disables). Settings are refreshed while disabled so enabling takes effect without a
    restart. Work is serialized; missed intervals are skipped rather than caught up. Transport and
    transient server errors while polling are retried with capped backoff; auth errors stop the
    loop. Returns how many owner invocations were handled.
    """
    handled = 0
    count = 0
    failures = 0
    interval: float | None = None
    next_due: float | None = None
    next_settings = clock()
    refresh_every = max(1.0, float(settings_refresh_seconds))
    schedule_enabled = interval_seconds is not None and scheduled is not None

    def refresh_interval(now: float) -> None:
        nonlocal interval, next_due, next_settings
        if interval_seconds is None:
            return
        next_settings = now + refresh_every
        try:
            raw = interval_seconds()
        except ChavanniError as exc:
            if not _transient_poll_error(exc):
                raise
            if log:
                log(f"Could not read auto-check interval ({exc}); keeping previous setting.")
            return
        except Exception as exc:  # noqa: BLE001 - bad setting must not kill the service
            if log:
                log(f"Invalid auto-check interval ({exc}); automatic checks are off.")
            interval = None
            next_due = None
            return
        if raw is None:
            interval = None
            next_due = None
            return
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = 0.0
        if not math.isfinite(value) or value <= 0:
            interval = None
            next_due = None
            return
        previous = interval
        interval = value
        if next_due is None or previous != interval:
            next_due = now + interval

    def run_scheduled() -> None:
        nonlocal next_due
        if scheduled is None or interval is None:
            return
        try:
            result = scheduled()
        except ChavanniError as exc:
            if not _transient_poll_error(exc):
                raise
            if log:
                log(f"Scheduled check failed ({exc}); will try again next interval.")
        except Exception as exc:  # noqa: BLE001 - keep the service alive
            if log:
                log(f"Scheduled check failed: {exc}")
        else:
            if log and result and result.get("summary"):
                log(f"Scheduled check: {result['summary']}")
        after = clock()
        # Skip missed intervals instead of running catch-up storms.
        next_due = after + (interval or 1.0)

    while True:
        if stop_event is not None and getattr(stop_event, "is_set", lambda: False)():
            break
        if iterations is not None and count >= iterations:
            break
        now = clock()
        if schedule_enabled and now >= next_settings:
            refresh_interval(now)
            now = clock()
        poll_wait = wait
        if schedule_enabled:
            if next_due is not None and now >= next_due and scheduled is not None:
                poll_wait = 0.0
            else:
                poll_wait = min(poll_wait, max(0.0, next_settings - now))
                if next_due is not None:
                    poll_wait = min(poll_wait, max(0.0, next_due - now))
        try:
            invocation = client.next_action(wait=max(0.0, poll_wait))
        except ChavanniError as exc:
            if not _transient_poll_error(exc):
                raise
            failures += 1
            delay = min(retry_max, retry_base * (2 ** min(failures - 1, 5)))
            if log:
                log(f"Action polling failed ({exc}); retrying in {delay:.1f}s")
            if stop_event is not None:
                if getattr(stop_event, "wait", None):
                    if stop_event.wait(delay):
                        break
                else:
                    sleep(delay)
            else:
                sleep(delay)
            continue
        failures = 0
        count += 1
        if invocation is None:
            now = clock()
            if schedule_enabled and now >= next_settings:
                refresh_interval(now)
                now = clock()
            if (
                schedule_enabled
                and interval is not None
                and next_due is not None
                and now >= next_due
            ):
                run_scheduled()
            continue
        handled += 1
        invocation_id = str(invocation["invocation_id"])
        task = client.with_task_token(str(invocation["task_token"]))
        try:
            task.progress(invocation_id, message="Starting…", percent=0)
            result = handler(invocation, task)
            payload = dict(result or {})
            status = str(payload.get("status") or "done")
            task.complete_action(
                invocation_id,
                status=status,
                summary=payload.get("summary"),
                receipt_ids=payload.get("receipt_ids"),
                error=payload.get("error"),
            )
            if log:
                log(f"{invocation['action_id']}: {payload.get('summary') or status}")
        except Exception as exc:  # noqa: BLE001 - report the failure visibly to the owner
            message = str(exc) or exc.__class__.__name__
            try:
                task.complete_action(invocation_id, status="failed", error=message, summary=message)
            except ChavanniError:
                pass
            if log:
                log(f"{invocation['action_id']} failed: {message}")
        finally:
            task.close()
    return handled


action_loop = run_action_loop


def ensure_compatible(
    client: ChavanniClient, requires: Sequence[str] = ()
) -> dict[str, Any]:
    """Convenience wrapper around ChavanniClient.ensure_compatible()."""
    return client.ensure_compatible(requires)


__all__ = [
    "CONTRACT",
    "ChavanniClient",
    "ChavanniCompatibilityError",
    "ChavanniError",
    "ACTION_LOOP_WAIT",
    "action_loop",
    "auto_check_interval_seconds",
    "ensure_compatible",
    "file_retry_key",
    "run_action_loop",
]

ACTION_LOOP_WAIT = 30.0
