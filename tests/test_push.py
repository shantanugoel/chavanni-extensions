from __future__ import annotations

import json
from pathlib import Path

import httpx

from chavanni_ext.client import ChavanniClient, ChavanniError
from chavanni_ext.push import submit_one, watch_folder


class FakeCore:
    def __init__(self) -> None:
        self.receipts: dict[tuple[str, str], dict] = {}
        self.files: dict[str, str] = {}
        self.fail_next = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.fail_next:
            raise httpx.ConnectError("down")
        body = request.read().decode("utf-8", errors="replace")
        if request.url.path == "/api/ext/files":
            # pull retry_key from multipart
            retry_key = body.split('name="retry_key"')[1].split("\r\n\r\n")[1].split("\r\n")[0]
            content_hash = body.split('filename="')[1].split('"')[0] + str(len(body))
            key = (retry_key, content_hash)
            receipt = self.receipts.get(key)
            if receipt is None:
                receipt = {
                    "id": f"rcpt_{len(self.receipts) + 1}",
                    "status": "needs_review" if "bad" not in body else "failed",
                    "detail": "Waiting in Inbox → To review.",
                    "error": "bad file" if "bad" in body else None,
                }
                self.receipts[key] = receipt
            return httpx.Response(201, json=receipt)
        if request.url.path == "/api/ext/statements":
            payload = json.loads(body)
            key = (payload["retry_key"], "statement")
            receipt = self.receipts.get(key)
            if receipt is None:
                receipt = {"id": f"rcpt_{len(self.receipts) + 1}", "status": "needs_review", "detail": "Waiting."}
                self.receipts[key] = receipt
            return httpx.Response(201, json=receipt)
        return httpx.Response(404, json={"detail": "not found"})


def _client(core: FakeCore) -> ChavanniClient:
    return ChavanniClient(
        "https://chavanni.test",
        "chv_x",
        extension_id="push-cli",
        transport=httpx.MockTransport(core.handler),
    )


def test_pushing_same_file_twice_returns_same_receipt(tmp_path: Path) -> None:
    core = FakeCore()
    f = tmp_path / "statement.csv"
    f.write_bytes(b"a,b,c\n1,2,3\n")
    with _client(core) as client:
        first = submit_one(client, f)
        second = submit_one(client, f)
    assert first["id"] == second["id"]
    assert len(core.receipts) == 1


def test_watch_moves_done_and_failed_with_receipts_and_retries_network_errors(tmp_path: Path) -> None:
    core = FakeCore()
    folder = tmp_path / "inbox"
    folder.mkdir()
    good = folder / "good.csv"
    good.write_bytes(b"good file")
    bad = folder / "bad.csv"
    bad.write_bytes(b"bad file")
    with _client(core) as client:
        core.fail_next = True
        delivered = watch_folder(client, folder, interval=0, iterations=2)
        assert delivered == 0
        assert good.exists() and bad.exists()  # network error leaves files to retry
        core.fail_next = False
        delivered = watch_folder(client, folder, interval=0, iterations=2)
        assert delivered == 2
        assert not good.exists() and not bad.exists()
        assert (folder / "done" / "good.csv").is_file()
        assert (folder / "failed" / "bad.csv").is_file()
        done_receipt = json.loads((folder / "done" / "good.csv.receipt.json").read_text())
        failed_receipt = json.loads((folder / "failed" / "bad.csv.receipt.json").read_text())
        assert done_receipt["status"] == "needs_review"
        assert failed_receipt["status"] == "failed"
        # A later run finds nothing to deliver twice.
        assert watch_folder(client, folder, interval=0, iterations=1) == 0


def test_watch_convert_submits_statement(tmp_path: Path) -> None:
    core = FakeCore()
    folder = tmp_path / "inbox"
    folder.mkdir()
    fixture = Path(__file__).parent / "fixtures" / "zerodha_tradebook_sample.csv"
    target = folder / "zerodha_tradebook_sample.csv"
    target.write_bytes(fixture.read_bytes())
    with _client(core) as client:
        delivered = watch_folder(
            client, folder, interval=0, iterations=2, convert="zerodha"
        )
    assert delivered == 1
    assert (folder / "done" / "zerodha_tradebook_sample.csv").is_file()
    assert any(k[1] == "statement" for k in core.receipts)


def test_watch_waits_for_an_unchanged_poll(tmp_path: Path) -> None:
    core = FakeCore()
    folder = tmp_path / "inbox"
    folder.mkdir()
    target = folder / "new.csv"
    target.write_bytes(b"first bytes")
    with _client(core) as client:
        # First poll only records the signature; nothing is uploaded yet.
        assert watch_folder(client, folder, interval=0, iterations=1) == 0
        assert len(core.receipts) == 0 and target.exists()
        # The file changes before the next complete poll, so it is still not uploaded.
        target.write_bytes(b"final bytes")
        assert watch_folder(client, folder, interval=0, iterations=1) == 0
        assert len(core.receipts) == 0 and target.exists()
        # Two consecutive polls see the same size and mtime, so now it is delivered.
        assert watch_folder(client, folder, interval=0, iterations=2) == 1
        assert (folder / "done" / "new.csv").is_file()
