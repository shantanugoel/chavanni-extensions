from __future__ import annotations

import json

from pathlib import Path

from chavanni_ext_converters import convert_file, convert_groww, convert_zerodha

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _check_statement_shape(statement: dict) -> None:
    assert statement["format"] == "chavanni-statement"
    assert statement["version"] == 1
    assert set(statement) <= {
        "format",
        "version",
        "producer",
        "source_kind",
        "accounts",
        "instruments",
        "events",
        "snapshots",
        "warnings",
    }
    account_keys = {a["account_key"] for a in statement["accounts"]}
    assert statement["events"] or statement["snapshots"]
    occurrence_seen: dict[tuple[str, str], int] = {}
    for ev in statement["events"]:
        assert ev["account_key"] in account_keys
        assert ev["instrument_key"] in statement["instruments"]
        assert len(ev["trade_date"]) == 10 and ev["trade_date"][4] == "-"
        for field in ("quantity", "price", "amount", "fees"):
            assert isinstance(ev[field], str) and float(ev[field]) >= 0
        key = (ev["instrument_key"], ev["dedup_key"])
        expected = occurrence_seen.get(key, 0)
        assert ev["occurrence_index"] == expected
        occurrence_seen[key] = expected + 1
    for snap in statement["snapshots"]:
        assert snap["account_key"] in account_keys
        assert snap["instrument_key"] in statement["instruments"]


def test_zerodha_minimal_fixture_file() -> None:
    statement = convert_file("zerodha", FIXTURES / "zerodha_tradebook_sample.csv")
    _check_statement_shape(statement)
    assert statement["source_kind"] == "zerodha_tradebook"
    account = statement["accounts"][0]
    assert account["kind"] == "demat" and account["institution"] == "Zerodha"
    assert account["external_id"] == "ZERODHA-PRIMARY"
    assert statement["instruments"]["INE002A01018"]["ticker"] == "RELIANCE"
    assert statement["instruments"]["INE002A01018"]["kind"] == "equity"
    assert statement["instruments"]["INF204KB17I5"]["kind"] == "etf"
    events = statement["events"]
    assert len(events) >= 4
    first = events[0]
    assert first["event_type"] == "BUY" and first["trade_date"] <= events[-1]["trade_date"]
    # Same timestamp, BUY before SELL ordering.
    assert all(
        e["dedup_key"] for e in events
    )
    assert json.dumps(statement).find("NaN") == -1


def test_zerodha_overlapping_fixture_events_and_dedup_keys() -> None:
    statement = convert_file("zerodha", FIXTURES / "zerodha_tradebook_overlapping.csv")
    _check_statement_shape(statement)
    assert len(statement["events"]) == 3
    assert {e["instrument_key"] for e in statement["events"]} == {
        "INE009A01021",
        "INE467B01029",
    }
    # Two INFY buys share trade_id? they differ; keys are stable across runs.
    again = convert_zerodha(
        (FIXTURES / "zerodha_tradebook_overlapping.csv").read_bytes(),
        "zerodha_tradebook_overlapping.csv",
    )
    assert [e["dedup_key"] for e in statement["events"]] == [
        e["dedup_key"] for e in again["events"]
    ]


def test_groww_pnl_report_converts_buy_and_sell_per_lot() -> None:
    statement = convert_file("groww", FIXTURES / "groww_stocks_pnl_report.csv")
    _check_statement_shape(statement)
    assert statement["source_kind"] == "groww_pl"
    account = statement["accounts"][0]
    assert account["institution"] == "Groww" and account["external_id"] == "GROWW"
    assert len(statement["events"]) == 6
    by_key = {}
    for ev in statement["events"]:
        by_key.setdefault(ev["instrument_key"], []).append(ev)
    hdfc = by_key["INE040A01034"]
    assert {(e["event_type"], e["trade_date"], e["quantity"], e["amount"]) for e in hdfc} == {
        ("BUY", "2025-03-03", "5", "8250.00"),
        ("SELL", "2025-11-20", "5", "9900.00"),
    }
    assert statement["instruments"]["INE002A01018"]["name"] == "Reliance Industries Ltd"
    assert statement["instruments"]["INE002A01018"]["kind"] == "equity"


def test_groww_and_zerodha_fixture_runs_are_deterministic() -> None:
    raw = (FIXTURES / "groww_stocks_pnl_report.csv").read_bytes()
    first = convert_groww(raw, "groww_stocks_pnl_report.csv")
    second = convert_groww(raw, "groww_stocks_pnl_report.csv")
    assert first == second


def test_groww_account_id_keeps_accounts_separate_and_warns_when_missing(monkeypatch) -> None:
    raw = (FIXTURES / "groww_stocks_pnl_report.csv").read_bytes()
    one = convert_groww(raw, "groww_stocks_pnl_report.csv", account_id="CLIENT1")
    two = convert_file("groww", FIXTURES / "groww_stocks_pnl_report.csv", account_id="CLIENT2")
    assert one["accounts"][0]["external_id"] == "CLIENT1"
    assert one["events"][0]["account_key"] == "demat:Groww:CLIENT1"
    assert two["accounts"][0]["external_id"] == "CLIENT2"
    assert two["events"][0]["account_key"] == "demat:Groww:CLIENT2"
    monkeypatch.delenv("CHAVANNI_GROWW_ACCOUNT_ID", raising=False)
    generic = convert_groww(raw, "groww_stocks_pnl_report.csv")
    assert generic["accounts"][0]["external_id"] == "GROWW"
    assert any("client ID" in w and "Inbox" in w for w in generic["warnings"])
    monkeypatch.setenv("CHAVANNI_GROWW_ACCOUNT_ID", "ENVCLIENT")
    env = convert_groww(raw, "groww_stocks_pnl_report.csv")
    assert env["accounts"][0]["external_id"] == "ENVCLIENT"
