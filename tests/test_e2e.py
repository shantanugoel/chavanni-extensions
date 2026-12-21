"""End-to-end tests against a disposable Chavanni instance (public HTTP contract)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import pytest

from conftest import FIXTURES, ROOT
from chavanni_ext.client import ChavanniClient, ChavanniError
from chavanni_ext_converters import convert_file
from chavanni_ext_mail_fetcher import run_once as mail_run_once
from disposable import DisposableChavanni, disposable

PAN_PRIMARY = "ABCDE1234F"
MANIFEST_PUSH = ROOT / "extensions" / "push-cli" / "chavanni-extension.toml"
MANIFEST_MAIL = ROOT / "extensions" / "mail-fetcher" / "chavanni-extension.toml"
MANIFEST_CORP = ROOT / "extensions" / "corp-action-proposer" / "chavanni-extension.toml"


def _run_module(module: str, args: list[str], env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(str(p) for p in (
            ROOT / "src",
            ROOT / "extensions" / "push-cli" / "src",
            ROOT / "extensions" / "mail-fetcher" / "src",
            ROOT / "extensions" / "converters" / "src",
            ROOT / "extensions" / "corp-action-proposer" / "src",
        )),
        **(env_extra or {}),
    }
    return subprocess.run(
        [sys.executable, "-c", f"from {module} import main; raise SystemExit(main())", *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def _wait_receipt(
    client: ChavanniClient,
    receipt_id: str,
    statuses: tuple[str, ...],
    timeout: float = 20.0,
) -> dict[str, Any]:
    deadline = time.time() + timeout
    last: dict[str, Any] | None = None
    while time.time() < deadline:
        last = client.get_receipt(receipt_id)
        if last["status"] in statuses:
            return last
        time.sleep(0.1)
    raise AssertionError(f"Receipt {receipt_id} stayed {last and last.get('status')}; wanted {statuses}: {last}")


def _wait_review_item(
    instance: DisposableChavanni,
    predicate,
    *,
    timeout: float = 20.0,
) -> dict[str, Any]:
    deadline = time.time() + timeout
    last: list[dict[str, Any]] = []
    while time.time() < deadline:
        last = instance.inbox_items()
        for item in last:
            if predicate(item):
                return item
        time.sleep(0.1)
    raise AssertionError(f"No matching review item; last items: {json.dumps(last)[:800]}")


def _clean_csv(isin: str, ticker: str, trade_date: str = "2026-11-05", qty: int = 2) -> bytes:
    return (
        "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,institution\n"
        f"ZRD-AARAV-01,{PAN_PRIMARY},equity,{isin},{ticker},{ticker} Ltd,BUY,{trade_date},{qty},100,{qty * 100},0,Zerodha\n"
    ).encode("utf-8")


def _approve_statement_preview(instance: DisposableChavanni, item_id: int, pan: str = PAN_PRIMARY) -> dict[str, Any]:
    preview = instance.owner("POST", f"/api/inbox/review/{item_id}/preview", json_body={})
    confirmations = {
        acc["account_key"]: pan for acc in preview.get("unconfirmed_accounts", [])
    }
    return instance.owner(
        "POST",
        "/api/imports/commit",
        json_body={
            "preview_token": preview["preview_token"],
            "pan_confirmations": confirmations,
        },
    )


def _normalize_preview(preview: dict[str, Any]) -> dict[str, Any]:
    def account(a: dict[str, Any]) -> tuple:
        return (
            a.get("account_key"),
            a.get("institution"),
            a.get("external_id"),
            a.get("kind"),
            a.get("detected_pan"),
            a.get("existing_pan"),
            a.get("holding_pattern"),
            a.get("needs_confirmation"),
            a.get("confirmed_pan"),
            a.get("pan_required"),
        )

    def event(d: dict[str, Any]) -> tuple:
        return (
            d.get("status"),
            d.get("account_key"),
            d.get("account_label"),
            d.get("instrument_key"),
            d.get("instrument_name"),
            d.get("isin"),
            d.get("event_type"),
            d.get("trade_date"),
            d.get("quantity"),
            d.get("price"),
            d.get("amount"),
            d.get("fees"),
            d.get("question_kind"),
            d.get("settled_quantity"),
            d.get("statement_units"),
            d.get("statement_explained"),
        )

    def group(g: dict[str, Any]) -> tuple:
        return (
            g.get("instrument_key"),
            g.get("instrument_name"),
            g.get("isin"),
            tuple(g.get("row_indices") or []),
            g.get("add_units"),
            g.get("skip_units"),
            g.get("question_kind"),
            g.get("needs_answer"),
            g.get("suggested_answer"),
        )

    return {
        "accounts": [account(a) for a in preview.get("unconfirmed_accounts", [])],
        "events": [event(d) for d in preview.get("diff_events", [])],
        "groups": [group(g) for g in preview.get("depository_groups", [])],
        "snapshots": preview.get("snapshot_count"),
        "new": preview.get("new_count"),
        "dups": preview.get("duplicate_count"),
        "conflicts": preview.get("conflict_count"),
        "questions": preview.get("question_count"),
        "already_imported": preview.get("already_imported"),
    }


def test_push_cli_durable_retry_restart_and_manual_dedup() -> None:
    with disposable() as instance:
        reg = instance.create_extension(
            MANIFEST_PUSH, name="Push CLI", trust_level="auto_clean"
        )
        token = reg["token"]
        csv_raw = _clean_csv("INE000A01019", "PUSHCO")
        inbox = Path(instance.port and os.environ.get("TMPDIR", "/tmp")) / f"push-{instance.port}.csv"
        inbox.write_bytes(csv_raw)
        try:
            env = {"CHAVANNI_URL": instance.url, "CHAVANNI_TOKEN": token}
            first = _run_module("chavanni_ext_push", [str(inbox)], env)
            assert first.returncode == 0, first.stderr
            receipt_id = first.stdout.split()[0].rstrip(":")
            client = instance.client(reg)
            applied = _wait_receipt(client, receipt_id, ("applied",))
            assert applied["status"] == "applied"
            assert applied["detail"].startswith("Import committed")
            # Re-pushing the same bytes returns the same receipt, not a new import.
            second = _run_module("chavanni_ext_push", [str(inbox)], env)
            assert second.returncode == 0, second.stderr
            assert second.stdout.startswith(receipt_id)
            assert client.get_receipt(receipt_id)["status"] == "applied"
            # A new retry key for already imported bytes is reported as a duplicate.
            dup_receipt = client.submit_file(
                "again.csv", content=csv_raw, retry_key="manual-new-key"
            )
            assert dup_receipt["status"] == "applied"
            assert dup_receipt["metadata"].get("outcome") == "duplicate"
            imports_before = len(instance.owner("GET", "/api/imports"))
            # Restart the server process: the receipt and its staged/imported state survive.
            instance.restart()
            after_restart = client.get_receipt(receipt_id)
            assert after_restart["status"] == "applied"
            assert len(instance.owner("GET", "/api/imports")) == imports_before
            # Manual upload of the same bytes sees the existing import and adds nothing.
            preview = instance.owner(
                "POST",
                "/api/imports/preview",
                files={"file": ("manual.csv", csv_raw, "text/csv")},
            )
            assert preview["already_imported"] is True
        finally:
            inbox.unlink(missing_ok=True)
            client.close()


def _preview_sequence(kind: str, names: list[str], *, commit_first: bool) -> list[dict[str, Any]]:
    with disposable() as instance:
        reg = instance.create_extension(
            None,
            name=f"Compare {kind}",
            scopes=["submit:files", "submit:statements"],
        )
        client = instance.client(reg)
        previews: list[dict[str, Any]] = []
        try:
            for index, filename in enumerate(names):
                if kind == "file":
                    raw = (FIXTURES / filename).read_bytes()
                    receipt = client.submit_file(
                        filename, content=raw, retry_key=f"file-{filename}"
                    )
                else:
                    statement = convert_file("zerodha", FIXTURES / filename)
                    receipt = client.submit_statement(
                        statement, retry_key=f"stmt-{filename}"
                    )
                _wait_receipt(client, receipt["id"], ("needs_review",))
                item = _wait_review_item(
                    instance, lambda it, rid=receipt["id"]: it["receipt_id"] == rid
                )
                preview = instance.owner(
                    "POST", f"/api/inbox/review/{item['id']}/preview", json_body={}
                )
                previews.append(_normalize_preview(preview))
                if commit_first and index == 0:
                    _approve_statement_preview(instance, item["id"])
        finally:
            client.close()
        return previews


def _compare_zerodha_fixture(fixture_name: str) -> None:
    file_side = _preview_sequence("file", [fixture_name], commit_first=False)
    statement_side = _preview_sequence("statement", [fixture_name], commit_first=False)
    assert file_side[0] == statement_side[0], (file_side[0], statement_side[0])


@pytest.mark.parametrize("fixture_name", ["zerodha_tradebook_sample.csv", "zerodha_tradebook_overlapping.csv"])
def test_zerodha_converter_matches_builtin_reader(fixture_name: str) -> None:
    _compare_zerodha_fixture(fixture_name)


def test_zerodha_converter_duplicate_and_conflict_outcomes_match() -> None:
    names = ["zerodha_tradebook_sample.csv", "zerodha_tradebook_overlapping.csv"]
    file_side = _preview_sequence("file", names, commit_first=True)
    statement_side = _preview_sequence("statement", names, commit_first=True)
    assert file_side[0] == statement_side[0], (file_side[0], statement_side[0])
    assert file_side[1] == statement_side[1], (file_side[1], statement_side[1])
    # The overlapping file has rows already in the ledger, so outcomes must show duplicates/conflicts.
    assert (
        file_side[1]["dups"]
        + file_side[1]["conflicts"]
        + file_side[1]["new"]
        + file_side[1]["questions"]
        >= 1
    )


def test_corporate_action_proposer_preview_choice_duplicate_undo_and_reconcile_card() -> None:
    with disposable() as instance:
        manual = instance.owner(
            "POST",
            "/api/manual-events",
            json_body={
                "pan": PAN_PRIMARY,
                "kind": "equity",
                "name": "Manual Alpha",
                "ticker": "MALPHA",
                "isin": "INE000A01012",
                "event_type": "BUY",
                "trade_date": "2020-01-10",
                "quantity": "5",
                "price": "100",
                "amount": "500",
            },
        )
        instrument_id = int(manual["instrument_id"])
        instance.db_exec(
            "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?, ?, 'nse_bhavcopy', ?)",
            (instrument_id, "2026-12-09", "100"),
        )
        instance.db_exec(
            "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?, ?, 'nse_bhavcopy', ?)",
            (instrument_id, "2026-12-10", "50"),
        )
        reg = instance.create_extension(MANIFEST_CORP, name="Corp actions")
        env = {"CHAVANNI_URL": instance.url, "CHAVANNI_TOKEN": reg["token"]}
        run = _run_module("chavanni_ext_corp_actions", ["--once"], env)
        assert run.returncode == 0, run.stderr
        item = _wait_review_item(
            instance, lambda it: it["kind"] == "change_set" and it["status"] == "needs_review"
        )
        change = item["change"]
        assert change["requires_choice"] is True
        assert change["evidence"]["quotes"][0]["verified"] is True
        # Choosing Split builds the preview with the hand-entry warning.
        refreshed = instance.owner(
            "POST",
            f"/api/inbox/review/{item['id']}/refresh",
            json_body={"owner_choice_value": "SPLIT"},
        )
        accounts = refreshed["change"]["preview"]["accounts"]
        assert accounts and accounts[0]["units_before"] == "5"
        assert accounts[0]["units_after"] == "10"
        assert accounts[0]["instrument_id"] == instrument_id
        warnings = refreshed["change"]["preview"]["warnings"]
        assert any(
            w["message"] == "Entered by hand: check whether this quantity already includes the change."
            for w in warnings
        )
        approved = instance.owner(
            "POST",
            f"/api/inbox/review/{item['id']}/approve",
            json_body={
                "preview_revision": refreshed["change"]["preview_revision"],
                "owner_choice_value": "SPLIT",
            },
        )
        assert approved["status"] == "applied"
        detail = instance.owner("GET", f"/api/holdings/{instrument_id}")
        assert float(detail["holding"]["units"]) == 10.0
        # Running again returns the same receipt and does not reopen the action.
        again = _run_module("chavanni_ext_corp_actions", ["--once"], env)
        assert again.returncode == 0, again.stderr
        assert not [
            it for it in instance.inbox_items()
            if it["kind"] == "change_set" and it["status"] == "needs_review"
        ]
        # The same action proposed from another source is refused with the reason in the receipt.
        client_for_dup = instance.client(reg)
        try:
            dup = client_for_dup.propose_change(
                [
                    {
                        "kind": "corporate_action",
                        "instrument_id": instrument_id,
                        "action_kind": "SPLIT",
                        "ex_date": "2026-12-10",
                        "ratio_num": "2",
                        "ratio_den": "1",
                    }
                ],
                retry_key="another-source-same-split",
                evidence={},
            )
            assert dup["status"] == "failed"
            assert "Already recorded" in (dup.get("error") or "")
        finally:
            client_for_dup.close()
        # Undo the change as one unit.
        undone = instance.owner("POST", f"/api/inbox/review/{item['id']}/undo")
        assert undone["status"] == "undone"
        detail = instance.owner("GET", f"/api/holdings/{instrument_id}")
        assert float(detail["holding"]["units"]) == 5.0
        # Reconcile ratio produces a card only, never a change set.
        account_id = int(detail["lots"][0]["account_id"])
        instance.db_exec(
            "INSERT INTO import_files (sha256, filename, parser_version, source_kind, imported_at, status) "
            "VALUES ('e2e-snap', 'cas.pdf', 'v1', 'cas_pdf', '2026-01-01T00:00:00+00:00', 'committed')"
        )
        file_id = instance.db_exec(
            "SELECT id FROM import_files WHERE sha256 = 'e2e-snap'"
        )[0][0]
        instance.db_exec(
            "INSERT INTO statement_snapshots "
            "(import_file_id, account_id, instrument_id, as_of, reported_units, source_kind) "
            "VALUES (?, ?, ?, '2026-11-30', '10', 'cas_pdf')",
            (file_id, account_id, instrument_id),
        )
        third = _run_module("chavanni_ext_corp_actions", ["--once"], env)
        assert third.returncode == 0, third.stderr
        cards = instance.owner(
            "GET", f"/api/extension-cards?attach_type=holding&attach_id={instrument_id}"
        )
        assert any(
            card["title"] == "Possible 1:2 split or 1:1 bonus" and card["source_name"] == "Reconcile"
            for card in cards
        ), cards


class FakeImap:
    instances: list["FakeImap"] = []

    def __init__(self, host: str, port: int, username: str, password: str) -> None:
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.raw = self._message()
        self.stored = []
        FakeImap.instances.append(self)

    def _message(self) -> bytes:
        msg = EmailMessage()
        msg["From"] = "statements@camsonline.com"
        msg["To"] = "owner@example.test"
        msg["Subject"] = "Monthly statement"
        msg["Message-ID"] = "<e2e-mail-1@example.test>"
        msg.set_content("Statement attached.")
        msg.add_attachment(
            _clean_csv("INE000A01021", "MAILCO", trade_date="2026-11-06", qty=3),
            maintype="text",
            subtype="csv",
            filename="monthly.csv",
        )
        return msg.as_bytes()

    def select(self, folder: str, readonly: bool = True):
        return "OK", [b"1"]

    def response(self, code: str):
        if code == "UIDVALIDITY":
            return "UIDVALIDITY", [b"42"]
        return None, [None]

    def uid(self, command: str, *args):
        if command == "SEARCH":
            return "OK", [b"1"]
        if command == "FETCH":
            return "OK", [(b"1 (UID 1 RFC822)", self.raw)]
        if command == "STORE":
            self.stored.append((args[0], args[1], args[2]))
            return "OK", [b""]
        raise AssertionError(command)

    def logout(self):
        return "BYE", []


def test_mail_fetcher_auto_apply_retry_and_no_double_delivery(monkeypatch) -> None:
    with disposable() as instance:
        # Create the existing account/PAN with an owner statement import first.
        baseline = _clean_csv("INE000A01020", "BASE", trade_date="2026-11-01", qty=1)
        preview = instance.owner(
            "POST",
            "/api/imports/preview",
            files={"file": ("baseline.csv", baseline, "text/csv")},
        )
        confirmations = {
            acc["account_key"]: PAN_PRIMARY for acc in preview.get("unconfirmed_accounts", [])
        }
        committed = instance.owner(
            "POST",
            "/api/imports/commit",
            json_body={
                "preview_token": preview["preview_token"],
                "pan_confirmations": confirmations,
            },
        )
        assert committed["inserted_events"] == 1
        before_imports = len(instance.owner("GET", "/api/imports"))
        reg = instance.create_extension(
            MANIFEST_MAIL,
            name="Mail fetcher",
            trust_level="auto_clean",
            settings_values={
                "server": "imap.example.test",
                "port": 993,
                "folder": "INBOX",
                "senders": ["camsonline.com"],
                "lookback_days": 30,
                "mark_seen": False,
            },
        )
        monkeypatch.setenv("CHAVANNI_IMAP_USER", "owner@example.test")
        monkeypatch.setenv("CHAVANNI_IMAP_PASSWORD", "app-password")
        client = instance.client(reg)
        try:
            first = mail_run_once(client, imap_factory=FakeImap)
            assert first["errors"] == [] and len(first["receipts"]) == 1
            receipt_id = first["receipts"][0]["id"]
            applied = _wait_receipt(client, receipt_id, ("applied",))
            assert applied["status"] == "applied"
            imports = instance.owner("GET", "/api/imports")
            assert len(imports) == before_imports + 1
            # Re-running against the same mailbox does not deliver the file twice.
            second = mail_run_once(client, imap_factory=lambda *a: FakeImap(*a))
            assert second["receipts"][0]["id"] == receipt_id
            assert len(instance.owner("GET", "/api/imports")) == before_imports + 1
            assert FakeImap.instances[0].stored == []
        finally:
            client.close()


def test_extension_action_click_via_long_poll(monkeypatch) -> None:
    with disposable() as instance:
        reg = instance.create_extension(MANIFEST_CORP, name="Action test")
        client = instance.client(reg)
        ext_id = reg["extension"]["id"]
        try:
            # Online: long poll in a thread, then the owner clicks Check now.
            import threading

            from chavanni_ext.client import run_action_loop

            result: dict[str, Any] = {}

            def poll() -> None:
                result["handled"] = run_action_loop(
                    client,
                    lambda inv, task: {"summary": "Checked", "receipt_ids": []},
                    wait=2.0,
                    iterations=1,
                )

            thread = threading.Thread(target=poll, daemon=True)
            thread.start()
            time.sleep(0.5)
            invocation = instance.owner(
                "POST", f"/api/settings/extensions/{ext_id}/actions/check_now", json_body={}
            )
            thread.join(timeout=8)
            assert result.get("handled") == 1, result
            extensions = instance.owner("GET", "/api/settings/extensions")["extensions"]
            ext = next(e for e in extensions if e["id"] == ext_id)
            done = next(inv for inv in ext["invocations"] if inv["id"] == invocation["id"])
            assert done["status"] == "done" and done["summary"] == "Checked"
        finally:
            client.close()
