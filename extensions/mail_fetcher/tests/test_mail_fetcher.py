from __future__ import annotations

from email.message import EmailMessage

from chavanni_ext.client import ChavanniError
from chavanni_ext_mail_fetcher import Attachment, run_once


def _raw_mail(sender: str = "statements@camsonline.com", filename: str = "CAS.pdf") -> bytes:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "owner@example.test"
    msg["Subject"] = "Your CAS statement"
    msg["Message-ID"] = f"<cas-2026-11-{filename}@example.test>"
    msg.set_content("Attached is your statement.")
    msg.add_attachment(
        b"%PDF-1.4 sample statement bytes", maintype="application", subtype="pdf", filename=filename
    )
    return msg.as_bytes()


class FakeImap:
    instances: list[FakeImap] = []

    def __init__(self, host: str, port: int, username: str, password: str) -> None:
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.selected: list[tuple[str, bool]] = []
        self.stored: list[tuple[bytes, str, str]] = []
        self.logged_out = False
        self.messages = [b"1", b"2"]
        self.raw = {b"1": _raw_mail(), b"2": _raw_mail("alerts@kfintech.com", "KFin.csv")}
        FakeImap.instances.append(self)

    def select(self, folder: str, readonly: bool = True):
        self.selected.append((folder, readonly))
        return "OK", [b"2"]

    def response(self, code: str):
        if code == "UIDVALIDITY":
            return "UIDVALIDITY", [b"777"]
        return None, [None]

    parts_seen: list[str] = []

    def uid(self, command: str, *args):
        if command == "SEARCH":
            self.criteria = args[-1]
            return "OK", [b" ".join(self.messages)]
        if command == "FETCH":
            self.parts_seen.append(args[1])
            return "OK", [(b"1 (UID " + args[0] + b" RFC822)", self.raw[args[0]])]
        if command == "STORE":
            self.stored.append((args[0], args[1], args[2]))
            return "OK", [b""]
        raise AssertionError(command)

    def logout(self):
        self.logged_out = True
        return "BYE", []


class FakeClient:
    def __init__(self, settings: dict | None = None) -> None:
        self._settings = settings or {
            "server": "imap.example.test",
            "port": 993,
            "folder": "CAS",
            "senders": [],
            "lookback_days": 30,
            "mark_seen": False,
        }
        self.calls: list[dict] = []
        self.receipts: dict[str, dict] = {}
        self.fail = False

    def settings(self):
        return {"values": self._settings}

    def submit_file(self, filename, *, retry_key: str, content: bytes = b"", **kwargs):
        if self.fail:
            raise ChavanniError(0, "Chavanni temporarily unavailable")
        self.calls.append({"filename": filename, "retry_key": retry_key, "size": len(content)})
        receipt = self.receipts.get(retry_key)
        if receipt is None:
            receipt = {
                "id": f"rcpt_{len(self.receipts) + 1}",
                "status": "needs_review",
                "detail": "Waiting in Inbox → To review.",
                "retry_key": retry_key,
            }
            self.receipts[retry_key] = receipt
        return receipt


def test_run_once_delivers_attachments_with_stable_retry_keys(monkeypatch) -> None:
    FakeImap.instances.clear()
    monkeypatch.setenv("CHAVANNI_IMAP_USER", "owner@example.test")
    monkeypatch.setenv("CHAVANNI_IMAP_PASSWORD", "app-password")
    client = FakeClient()
    first = run_once(client, imap_factory=FakeImap)
    assert first["attachments"] == 2 and len(first["receipts"]) == 2
    keys_first = [c["retry_key"] for c in client.calls]
    assert all(k.startswith("imap:") and len(k) < 200 for k in keys_first)
    assert first["errors"] == []
    # Mail is not marked seen unless configured.
    assert FakeImap.instances[0].stored == []
    assert FakeImap.instances[0].selected == [('"CAS"', True)]
    assert FakeImap.instances[0].parts_seen and all("PEEK" in p for p in FakeImap.instances[0].parts_seen)
    assert "SINCE" in FakeImap.instances[0].criteria

    second = run_once(client, imap_factory=FakeImap)
    assert [r["id"] for r in second["receipts"]] == [r["id"] for r in first["receipts"]]
    assert [c["retry_key"] for c in client.calls[2:]] == keys_first
    assert len(client.receipts) == 2


def test_sender_filter_and_mark_seen_after_success(monkeypatch) -> None:
    FakeImap.instances.clear()
    monkeypatch.setenv("CHAVANNI_IMAP_USER", "owner@example.test")
    monkeypatch.setenv("CHAVANNI_IMAP_PASSWORD", "app-password")
    client = FakeClient(settings={"server": "imap.example.test", "folder": "CAS", "senders": ["camsonline.com"], "mark_seen": True})
    result = run_once(client, imap_factory=FakeImap)
    assert result["attachments"] == 1 and len(result["receipts"]) == 1
    assert client.calls[0]["filename"] == "CAS.pdf"
    assert len(FakeImap.instances[0].stored) == 1
    assert FakeImap.instances[0].stored[0][0] == b"1"
    assert FakeImap.instances[0].selected == [('"CAS"', False)]


def test_partial_failure_does_not_mark_seen_and_retry_is_idempotent(monkeypatch) -> None:
    FakeImap.instances.clear()
    monkeypatch.setenv("CHAVANNI_IMAP_USER", "owner@example.test")
    monkeypatch.setenv("CHAVANNI_IMAP_PASSWORD", "app-password")
    client = FakeClient(settings={"server": "imap.example.test", "folder": "CAS", "mark_seen": True})
    client.fail = True
    first = run_once(client, imap_factory=FakeImap)
    assert first["receipts"] == [] and len(first["errors"]) == 2
    assert FakeImap.instances[0].stored == []
    client.fail = False
    second = run_once(client, imap_factory=FakeImap)
    assert len(second["receipts"]) == 2
    assert len(client.calls) == 2
    keys = [c["retry_key"] for c in client.calls]
    assert all(k.startswith("imap:") and len(k) < 200 for k in keys)
    ids = [r["id"] for r in second["receipts"]]
    third = run_once(client, imap_factory=FakeImap)
    assert [r["id"] for r in third["receipts"]] == ids
    assert [c["retry_key"] for c in client.calls[2:]] == keys


def test_sender_allowlist_matches_address_domain_not_display_name() -> None:
    from chavanni_ext_mail_fetcher import _sender_allowed

    assert _sender_allowed("Owner <statements@camsonline.com>", ["camsonline.com"])
    assert not _sender_allowed("Old <x@sub.camsonline.com>", ["camsonline.com"]) is False  # subdomain allowed
    assert not _sender_allowed("camsonline.com <evil@example.test>", ["camsonline.com"])
    assert not _sender_allowed("Person <x@notcamsonline.com>", ["camsonline.com"])
    assert _sender_allowed("Owner <alerts@kfintech.com>", ["alerts@kfintech.com"])


def test_attachment_dataclass_retry_key_uses_message_and_content() -> None:
    a = Attachment("m1", "m1", "s", "subj", "a.pdf", b"abc", b"1")
    b = Attachment("m1", "m1", "s", "subj", "a.pdf", b"abc", b"1")
    c = Attachment("m2", "m2", "s", "subj", "a.pdf", b"abc", b"2")
    assert a.retry_key == b.retry_key and a.retry_key != c.retry_key


def test_missing_message_id_fallback_uses_folder_uidvalidity_and_uid(monkeypatch) -> None:
    from chavanni_ext_mail_fetcher import fetch_new_attachments

    class NoIdImap(FakeImap):
        instances = []

        def __init__(self, host: str, port: int, username: str, password: str) -> None:
            super().__init__(host, port, username, password)
            self.raw = {
                b"1": _raw_mail().replace(b"Message-ID:", b"X-Ignored:"),
            }
            self.messages = [b"1"]
            NoIdImap.instances.append(self)

    attachments, conn, uids = fetch_new_attachments(
        {"server": "imap.example.test", "folder": "CAS"},
        username="owner@example.test",
        password="pw",
        imap_factory=NoIdImap,
    )
    try:
        assert uids == [b"1"] and len(attachments) == 1
        assert attachments[0].message_key == "uid:CAS:777:1"
        assert attachments[0].uidvalidity == "777" and attachments[0].folder == "CAS"
    finally:
        if conn is not None:
            conn.logout()


def test_manifest_default_disables_auto_checks_and_listen_wires_loop(monkeypatch) -> None:
    import tomllib
    from pathlib import Path

    import chavanni_ext_mail_fetcher as mail_mod

    manifest = tomllib.loads(
        (Path(__file__).resolve().parents[1] / "chavanni-extension.toml").read_text()
    )
    auto = manifest["settings"]["auto_check_minutes"]
    assert auto["type"] == "integer" and auto["default"] == 0
    captured = {}

    class DummyClient:
        def close(self):
            pass

        def settings(self):
            return {"values": {"auto_check_minutes": 2}}

    dummy = DummyClient()
    monkeypatch.setattr(mail_mod, "ChavanniClient", lambda *a, **k: dummy)
    monkeypatch.setattr(
        mail_mod, "run_action_loop", lambda client, handler, **kw: captured.update(kw) or 0
    )
    seen = {}

    def fake_run_once(client):
        seen["client"] = client
        return {"checked": 1, "attachments": 1, "receipts": [{"id": "r1"}], "receipt_ids": ["r1"], "errors": []}

    monkeypatch.setattr(mail_mod, "run_once", fake_run_once)
    assert mail_mod.main(["--url", "http://x", "--token", "t", "--listen"]) == 0
    assert captured["interval_seconds"]() == 120.0
    scheduled = captured["scheduled"]()
    assert seen["client"] is dummy and scheduled["summary"].startswith("Delivered 1")
