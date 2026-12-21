from __future__ import annotations

from typing import Any

from chavanni_ext_corp_actions import (
    detect_price_breaks,
    propose_price_breaks,
    publish_cards,
    reconcile_cards,
    run_once,
)


class FakeClient:
    def __init__(self, held: list[dict], prices: list[dict], reconcile: list[dict] | None = None):
        self.data = {
            "instruments.held": held,
            "prices": prices,
            "get_reconcile_status": reconcile or [],
        }
        self.changes: list[dict[str, Any]] = []
        self.reports: list[dict[str, Any]] = []
        self._n = 0

    def read(self, tool: str, args=None):
        return self.data.get(tool, [])

    def propose_change(self, operations, *, retry_key, evidence=None, owner_choice=None, **kwargs):
        self._n += 1
        self.changes.append(
            {
                "operations": operations,
                "retry_key": retry_key,
                "evidence": evidence,
                "owner_choice": owner_choice,
            }
        )
        return {"id": f"rcpt_c{self._n}", "status": "needs_review"}

    def publish_report(self, report, *, retry_key):
        self._n += 1
        self.reports.append({"report": report, "retry_key": retry_key})
        return {"id": f"rcpt_r{self._n}", "status": "applied"}


def _held(iid: int, ticker: str, isin: str, isins: list[dict] | None = None) -> dict:
    return {
        "instrument_id": iid,
        "name": f"{ticker} Ltd",
        "kind": "equity",
        "ticker": ticker,
        "isin": isin,
        "isins": isins or [{"isin": isin, "current": True, "changed_on": None}],
    }


def _price(iid: int, ticker: str, isin: str, day: str, price: str, source: str = "nse_bhavcopy") -> dict:
    return {
        "instrument_id": iid,
        "ticker": ticker,
        "isin": isin,
        "name": f"{ticker} Ltd",
        "as_of": day,
        "source": source,
        "price": price,
        "prev_close": None,
    }


def test_price_break_with_new_isin_is_a_split_and_same_isin_asks_owner() -> None:
    held = [
        _held(1, "ALPHA", "INE000A01019", [
            {"isin": "INE000A01019", "current": False, "changed_on": "2026-12-10"},
            {"isin": "INE000A01020", "current": True, "changed_on": "2026-12-10"},
        ]),
        _held(2, "BETA", "INE000A01029"),
    ]
    prices = [
        _price(1, "ALPHA", "INE000A01019", "2026-12-09", "100.00"),
        _price(1, "ALPHA", "INE000A01020", "2026-12-10", "50.00"),
        _price(2, "BETA", "INE000A01029", "2026-12-09", "200.00"),
        _price(2, "BETA", "INE000A01029", "2026-12-10", "100.00"),
    ]
    breaks = detect_price_breaks(held, prices)
    assert len(breaks) == 2
    alpha = next(b for b in breaks if b.instrument_id == 1)
    beta = next(b for b in breaks if b.instrument_id == 2)
    assert (alpha.ratio_num, alpha.ratio_den) == (2, 1)
    assert alpha.ex_date == "2026-12-10" and alpha.new_isin == "INE000A01020"
    assert beta.new_isin is None

    fake = FakeClient(held, prices)
    propose_price_breaks(fake, breaks)
    split_call = next(c for c in fake.changes if c["retry_key"].startswith("bhavcopy:1:"))
    assert split_call["operations"][0]["action_kind"] == "SPLIT"
    assert split_call["owner_choice"] is None
    assert split_call["evidence"]["quotes"][0]["text"].startswith("ISIN changed from")
    choice_call = next(c for c in fake.changes if c["retry_key"].startswith("bhavcopy:2:"))
    assert choice_call["owner_choice"]["options"][0]["value"] == "SPLIT"
    op = choice_call["operations"][0]
    assert op["action_kind"] == "$choice"
    assert op["choice_fields"]["BONUS"] == {"ratio_num": "1", "ratio_den": "1"}
    assert op["choice_fields"]["SPLIT"] == {"ratio_num": "2", "ratio_den": "1"}


def test_fractional_bonus_and_mixed_sources() -> None:
    # 3:2 price break (150 -> 100) is a 3:2 split or a 1:2 bonus.
    held = [_held(1, "DELTA", "INE000A01049")]
    prices = [
        _price(1, "DELTA", "INE000A01049", "2026-12-09", "150.00"),
        _price(1, "DELTA", "INE000A01049", "2026-12-10", "100.00"),
    ]
    breaks = detect_price_breaks(held, prices)
    assert len(breaks) == 1 and (breaks[0].ratio_num, breaks[0].ratio_den) == (3, 2)
    fake = FakeClient(held, prices)
    propose_price_breaks(fake, breaks)
    fields = fake.changes[0]["operations"][0]["choice_fields"]
    assert fields["BONUS"] == {"ratio_num": "1", "ratio_den": "2"}
    assert fields["SPLIT"] == {"ratio_num": "3", "ratio_den": "2"}
    # Mixed feeds on one day must not create a split: bhavcopy is preferred and compared to itself.
    mixed = [
        _price(1, "DELTA", "INE000A01049", "2026-12-10", "100.00", source="nse_bhavcopy"),
        _price(1, "DELTA", "INE000A01049", "2026-12-10", "50.00", source="yahoo_nse"),
        _price(1, "DELTA", "INE000A01049", "2026-12-09", "100.00", source="yahoo_nse"),
        _price(1, "DELTA", "INE000A01049", "2026-12-09", "100.00", source="nse_bhavcopy"),
    ]
    assert detect_price_breaks(held, mixed) == []
    # Two distinct instruments with the same ticker are never combined into one proposal.
    two = [_held(1, "SAME", "INE000A01059"), _held(2, "SAME", "INE000A01069")]
    cross = [
        _price(1, "SAME", "INE000A01059", "2026-12-09", "100.00"),
        _price(2, "SAME", "INE000A01069", "2026-12-10", "50.00"),
    ]
    assert detect_price_breaks(two, cross) == []


def test_non_clean_price_moves_are_ignored() -> None:
    held = [_held(1, "GAMMA", "INE000A01039")]
    prices = [
        _price(1, "GAMMA", "INE000A01039", "2026-12-09", "100.00"),
        _price(1, "GAMMA", "INE000A01039", "2026-12-10", "73.40"),
    ]
    assert detect_price_breaks(held, prices) == []


def test_reconcile_ratio_produces_card_only() -> None:
    rows = [
        {
            "status": "mismatch",
            "account_id": 10,
            "instrument_id": 3,
            "as_of": "2026-11-30",
            "reported_units": "48",
            "computed_units": "24",
            "instrument_name": "HDFC Bank Ltd",
        },
        {
            "status": "mismatch",
            "account_id": 10,
            "instrument_id": 4,
            "as_of": "2026-11-30",
            "reported_units": "50",
            "computed_units": "24",
        },
        {"status": "match", "account_id": 10, "instrument_id": 5, "reported_units": "1", "computed_units": "1"},
    ]
    cards = reconcile_cards(rows)
    assert len(cards) == 1
    card = cards[0]
    assert card["attach_type"] == "holding" and card["attach_id"] == "3"
    assert card["title"] == "Possible 1:2 split or 1:1 bonus"
    assert "48" in card["body"] and "24" in card["body"]
    fake = FakeClient([], [])
    publish_cards(fake, cards)
    assert len(fake.reports) == 1 and fake.changes == []
    assert fake.reports[0]["retry_key"] == "reconcile:10:3:2026-11-30"


def test_run_once_combines_breaks_and_reconcile_cards() -> None:
    held = [_held(1, "ALPHA", "INE000A01019")]
    prices = [
        _price(1, "ALPHA", "INE000A01019", "2026-12-09", "100.00"),
        _price(1, "ALPHA", "INE000A01019", "2026-12-10", "50.00"),
    ]
    reconcile = [
        {
            "status": "mismatch",
            "account_id": 10,
            "instrument_id": 1,
            "as_of": "2026-11-30",
            "reported_units": "48",
            "computed_units": "24",
        }
    ]
    fake = FakeClient(held, prices, reconcile)
    result = run_once(fake)
    assert result["breaks"] == 1 and result["cards"] == 1
    assert len(fake.changes) == 1 and len(fake.reports) == 1
    assert len(result["receipt_ids"]) == 2


def test_historical_isin_change_is_not_treated_as_a_new_split() -> None:
    held = [
        _held(1, "ALPHA", "INE000A01020", [
            {"isin": "INE000A01019", "current": False, "changed_on": "2020-01-01"},
            {"isin": "INE000A01020", "current": True, "changed_on": "2020-01-01"},
        ])
    ]
    prices = [
        _price(1, "ALPHA", "INE000A01019", "2026-12-09", "100.00"),
        _price(1, "ALPHA", "INE000A01020", "2026-12-10", "50.00"),
    ]
    breaks = detect_price_breaks(held, prices)
    assert len(breaks) == 1
    assert breaks[0].new_isin is None and breaks[0].old_isin is None
    fake = FakeClient(held, prices)
    propose_price_breaks(fake, breaks)
    change = fake.changes[0]
    assert change["operations"][0]["action_kind"] == "$choice"
    assert change["owner_choice"] is not None
    assert change["evidence"]["quotes"][0]["text"].startswith("2026-12-10 ALPHA close 50")


def test_prev_close_keeps_prior_trading_date_and_isin_transition() -> None:
    held = [
        _held(1, "ALPHA", "INE000A01020", [
            {"isin": "INE000A01019", "current": False, "changed_on": "2026-12-10"},
            {"isin": "INE000A01020", "current": True, "changed_on": "2026-12-10"},
        ])
    ]
    prices = [
        _price(1, "ALPHA", "INE000A01019", "2026-12-09", "100.00"),
        {**_price(1, "ALPHA", "INE000A01020", "2026-12-10", "50.00"), "prev_close": "100.00"},
    ]
    breaks = detect_price_breaks(held, prices)
    assert len(breaks) == 1
    brk = breaks[0]
    assert brk.previous_date == "2026-12-09" and brk.ex_date == "2026-12-10"
    assert brk.new_isin == "INE000A01020" and brk.old_isin == "INE000A01019"
    fake = FakeClient(held, prices)
    propose_price_breaks(fake, breaks)
    change = fake.changes[0]
    assert change["operations"][0]["action_kind"] == "SPLIT"
    doc = change["evidence"]["documents"][0]["text"]
    assert "2026-12-09 ALPHA close 100" in doc and "2026-12-10 ALPHA close 50" in doc


def test_manifest_auto_setting_and_listen_wires_loop(monkeypatch) -> None:
    import tomllib
    from pathlib import Path

    import chavanni_ext_corp_actions as corp_mod

    manifest = tomllib.loads(
        (Path(__file__).resolve().parents[1] / "chavanni-extension.toml").read_text()
    )
    assert manifest["settings"]["auto_check_minutes"]["default"] == 0
    captured = {}

    class DummyClient:
        def close(self):
            pass

        def settings(self):
            return {"values": {"auto_check_minutes": 2}}

    dummy = DummyClient()
    monkeypatch.setattr(corp_mod, "ChavanniClient", lambda *a, **k: dummy)
    monkeypatch.setattr(
        corp_mod, "run_action_loop", lambda client, handler, **kw: captured.update(kw) or 0
    )
    seen = {}

    def fake_run_once(client):
        seen["client"] = client
        return {"breaks": 1, "cards": 0, "proposed": [{"id": "r1"}], "failed": [], "receipts": [], "receipt_ids": []}

    monkeypatch.setattr(corp_mod, "run_once", fake_run_once)
    assert corp_mod.main(["--url", "http://x", "--token", "t", "--listen"]) == 0
    assert captured["interval_seconds"]() == 120.0
    scheduled = captured["scheduled"]()
    assert seen["client"] is dummy and scheduled["summary"].startswith("Proposed 1")
