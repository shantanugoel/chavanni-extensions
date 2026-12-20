"""Rule-based corporate-action proposer (no AI, no paid feeds).

Sources:
- daily bhavcopy prices already stored in Chavanni (`read:prices`): a clean overnight price break
  (for example a halving) on a held symbol. A new ISIN for the same symbol means a split; the same
  ISIN asks the owner to choose split or bonus.
- Reconcile ratios (`read:reconcile`): statement units versus ledger units at a clean integer
  ratio produce a dismissible holding card only, never a change set.
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Any

from chavanni_ext.client import ChavanniClient, ChavanniError, run_action_loop

MIN_BREAK_RATIO = 1.5


@dataclass(frozen=True, slots=True)
class PriceBreak:
    instrument_id: int
    ticker: str
    name: str
    ex_date: str
    previous_date: str
    previous_close: Decimal
    close: Decimal
    ratio_num: int
    ratio_den: int
    new_isin: str | None = None
    old_isin: str | None = None

    @property
    def key(self) -> str:
        return f"bhavcopy:{self.instrument_id}:{self.ex_date}:{self.ratio_num}:{self.ratio_den}"


def _decimal(value: object) -> Decimal | None:
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return dec if dec.is_finite() else None


def _clean_ratio(ratio: Decimal) -> tuple[int, int] | None:
    """Only simple corporate-action ratios (for example 2:1, 3:2, 11:10)."""
    if ratio < Decimal(str(MIN_BREAK_RATIO)):
        return None
    frac = Fraction(ratio).limit_denominator(10)
    if frac.numerator == frac.denominator or frac <= 1:
        return None
    # A bonus 1:10 makes the price factor 11:10; allow up to 11 new for 10 old.
    if frac.numerator > 11 or frac.denominator > 10:
        return None
    # Accept ordinary market prices rounded to two decimals (within 0.5%).
    diff = abs(float(frac) - float(ratio))
    if diff > max(0.005 * float(ratio), 0.02):
        return None
    return frac.numerator, frac.denominator


def _group_prices(prices: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Group rows by ticker, keeping one price source per instrument so a merge ratio is never
    invented by comparing different feeds on the same day.

    When a ticker has any nse_bhavcopy rows (the daily bhavcopy Chavanni already downloads),
    those are used alone; otherwise the source of the newest row is used.
    """
    by_ticker: dict[str, list[dict[str, Any]]] = {}
    for row in prices:
        key = str(row.get("ticker") or "").strip().upper() or f"#{row.get('instrument_id')}"
        by_ticker.setdefault(key, []).append(row)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for key, rows in by_ticker.items():
        bhav = [r for r in rows if str(r.get("source") or "") == "nse_bhavcopy"]
        if bhav:
            chosen = bhav
        else:
            newest = max(rows, key=lambda r: (str(r.get("as_of") or ""), str(r.get("source") or "")))
            source = str(newest.get("source") or "")
            chosen = [r for r in rows if str(r.get("source") or "") == source]
        chosen.sort(
            key=lambda r: (
                str(r.get("as_of") or ""),
                int(r.get("instrument_id") or 0),
            ),
            reverse=True,
        )
        grouped[key] = chosen
    return grouped


def _held_index(held: list[dict[str, Any]]) -> tuple[dict[int, dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    by_id: dict[int, dict[str, Any]] = {}
    by_ticker: dict[str, list[dict[str, Any]]] = {}
    for entry in held:
        iid = int(entry.get("instrument_id") or 0)
        if not iid:
            continue
        by_id[iid] = entry
        ticker = str(entry.get("ticker") or "").strip().upper()
        if ticker:
            by_ticker.setdefault(ticker, []).append(entry)
    return by_id, by_ticker


def detect_price_breaks(
    held: list[dict[str, Any]], prices: list[dict[str, Any]]
) -> list[PriceBreak]:
    """Find clean overnight falls in stored prices for held instruments."""
    by_id, by_ticker = _held_index(held)
    breaks: list[PriceBreak] = []
    grouped = _group_prices(prices)
    for ticker, rows in grouped.items():
        # Latest distinct date per instrument (prefer bhavcopy rows when both exist).
        latest: dict[int, dict[str, Any]] = {}
        previous: dict[int, dict[str, Any]] = {}
        for row in rows:
            iid = int(row.get("instrument_id") or 0)
            as_of = str(row.get("as_of") or "")
            price = _decimal(row.get("price"))
            if not iid or not as_of or price is None or price <= 0:
                continue
            if iid not in latest:
                latest[iid] = row
            elif str(latest[iid]["as_of"]) != as_of and iid not in previous:
                previous[iid] = row
        # Case A: one instrument with two days of prices.
        for iid, row in latest.items():
            own_prev_close = _decimal(row.get("prev_close"))
            prev_row = previous.get(iid)
            if own_prev_close is not None and own_prev_close > 0:
                # The stored row's own previous close is the exact overnight comparison.
                prev_row = {"as_of": row.get("as_of"), "price": str(own_prev_close)}
            elif prev_row is None:
                # Maybe another instrument of the same ticker has the earlier price (ISIN change).
                others = [
                    r
                    for r in rows
                    if int(r.get("instrument_id") or 0) != iid
                    and str(r.get("as_of") or "") < str(row["as_of"])
                    and _decimal(r.get("price"))
                ]
                if others:
                    prev_row = others[0]
            if prev_row is None:
                continue
            prev_close = _decimal(prev_row.get("price"))
            close = _decimal(row.get("price"))
            if prev_close is None or close is None or close >= prev_close:
                continue
            ratio = _clean_ratio(prev_close / close)
            if ratio is None:
                continue
            entry = by_id.get(iid) or next(iter(by_ticker.get(ticker, [])), {})
            new_isin = None
            old_isin = None
            isin_changed = False
            candidates = by_ticker.get(ticker, []) or ([entry] if entry else [])
            isins: list[dict[str, Any]] = []
            for cand in candidates:
                for item in cand.get("isins") or []:
                    if item.get("isin"):
                        isins.append(item)
            unique_isins = {str(x["isin"]).upper() for x in isins}
            if len(unique_isins) > 1:
                isin_changed = True
                current = next((x for x in isins if x.get("current")), isins[-1])
                new_isin = str(current["isin"]).upper()
                old_isin = next(
                    (str(x["isin"]).upper() for x in isins if str(x["isin"]).upper() != new_isin),
                    None,
                )
            elif len(candidates) > 1:
                ids = {int(c.get("instrument_id") or 0) for c in candidates}
                if len(ids) > 1:
                    isin_changed = True
                    # The instrument priced on the new day is the new ISIN's instrument.
                    new_ids = {
                        int(r.get("instrument_id") or 0)
                        for r in rows
                        if str(r.get("as_of")) == str(row["as_of"])
                    }
                    new_inst = next(
                        (by_id.get(x) for x in new_ids if x in by_id and by_id[x].get("isin")),
                        entry,
                    )
                    new_isin = str(new_inst.get("isin") or "").upper() or None
                    old_isin = next(
                        (
                            str(by_id[x].get("isin") or "").upper()
                            for x in ids
                            if by_id.get(x) and by_id[x].get("isin")
                            and str(by_id[x].get("isin")).upper() != new_isin
                        ),
                        None,
                    )
                    if new_inst.get("instrument_id") and int(new_inst["instrument_id"]) != iid:
                        # Keep the old holding's instrument for the split action.
                        pass
            breaks.append(
                PriceBreak(
                    instrument_id=iid,
                    ticker=str(row.get("ticker") or ticker),
                    name=str(row.get("name") or entry.get("name") or ticker),
                    ex_date=str(row["as_of"]),
                    previous_date=str(prev_row["as_of"]),
                    previous_close=prev_close,
                    close=close,
                    ratio_num=ratio[0],
                    ratio_den=ratio[1],
                    new_isin=new_isin if isin_changed else None,
                    old_isin=old_isin if isin_changed else None,
                )
            )
    # One proposal per instrument and date (take the first clean break).
    seen: set[tuple[int, str]] = set()
    out: list[PriceBreak] = []
    for item in sorted(breaks, key=lambda b: (b.ex_date, b.instrument_id)):
        key = (item.instrument_id, item.ex_date)
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def reconcile_cards(reconcile_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Simple statement-vs-ledger unit ratios become holding cards, never change sets."""
    cards: list[dict[str, Any]] = []
    for row in reconcile_rows:
        if str(row.get("status")) != "mismatch":
            continue
        reported = _decimal(row.get("reported_units"))
        computed = _decimal(row.get("computed_units"))
        if reported is None or computed is None or reported <= 0 or computed <= 0:
            continue
        bigger, smaller = max(reported, computed), min(reported, computed)
        ratio = bigger / smaller
        if abs(ratio - round(ratio)) > Decimal("0.01") or float(ratio) < 1.5:
            continue
        factor = int(round(float(ratio)))
        direction = "statement" if reported > computed else "ledger"
        title = f"Possible 1:{factor} split or 1:{factor - 1} bonus"
        body = (
            f"Your {direction} shows {bigger.normalize():f} units while the other side has "
            f"{smaller.normalize():f} on {row.get('as_of') or 'the statement date'}. "
            "Check the company filing: a split or bonus may not be recorded yet."
        )
        cards.append(
            {
                "retry_key": f"reconcile:{row.get('account_id')}:{row.get('instrument_id')}:{row.get('as_of')}",
                "kind": "card",
                "title": title,
                "body": body,
                "attach_type": "holding",
                "attach_id": str(row.get("instrument_id")),
                "source_name": "Reconcile",
                "as_of": row.get("as_of"),
            }
        )
    return cards


def _evidence_document(candidate: PriceBreak) -> tuple[dict[str, Any], dict[str, Any]]:
    lines = [
        "Stored bhavcopy prices:",
        f"{candidate.previous_date} {candidate.ticker} close {candidate.previous_close.normalize():f}",
        f"{candidate.ex_date} {candidate.ticker} close {candidate.close.normalize():f}",
    ]
    if candidate.new_isin:
        lines.append(
            f"ISIN changed from {candidate.old_isin or 'old ISIN'} to {candidate.new_isin} on {candidate.ex_date}"
        )
    text = "\n".join(lines)
    quote = lines[2]
    if candidate.new_isin:
        quote = lines[3]
    return (
        {"source_name": "bhavcopy", "documents": [{"name": "bhavcopy rows", "text": text}]},
        {"document": "bhavcopy rows", "text": quote},
    )


def propose_price_breaks(client: ChavanniClient, breaks: list[PriceBreak]) -> list[dict[str, Any]]:
    receipts: list[dict[str, Any]] = []
    for candidate in breaks:
        evidence, quote = _evidence_document(candidate)
        evidence["quotes"] = [quote]
        if candidate.new_isin:
            operations: list[dict[str, Any]] = [
                {
                    "kind": "corporate_action",
                    "instrument_id": candidate.instrument_id,
                    "action_kind": "SPLIT",
                    "ex_date": candidate.ex_date,
                    "ratio_num": str(candidate.ratio_num),
                    "ratio_den": str(candidate.ratio_den),
                }
            ]
            owner_choice = None
        else:
            operations = [
                {
                    "kind": "corporate_action",
                    "instrument_id": candidate.instrument_id,
                    "action_kind": "$choice",
                    "ex_date": candidate.ex_date,
                    "ratio_num": str(candidate.ratio_num),
                    "ratio_den": str(candidate.ratio_den),
                    "choice_fields": {
                        "BONUS": {
                            "ratio_num": str(candidate.ratio_num - candidate.ratio_den),
                            "ratio_den": str(candidate.ratio_den),
                        },
                        "SPLIT": {
                            "ratio_num": str(candidate.ratio_num),
                            "ratio_den": str(candidate.ratio_den),
                        },
                    },
                }
            ]
            owner_choice = {
                "id": "action_kind",
                "prompt": (
                    f"{candidate.name} fell from {candidate.previous_close.normalize():f} to "
                    f"{candidate.close.normalize():f} overnight. Is this a split or a bonus?"
                ),
                "options": [
                    {"value": "SPLIT", "label": "Split"},
                    {"value": "BONUS", "label": "Bonus"},
                ],
            }
        receipt = client.propose_change(
            operations,
            retry_key=candidate.key,
            evidence=evidence,
            owner_choice=owner_choice,
        )
        receipts.append(receipt)
    return receipts


def publish_cards(client: ChavanniClient, cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    receipts = []
    for card in cards:
        report = {k: v for k, v in card.items() if k != "retry_key"}
        receipts.append(client.publish_report(report, retry_key=str(card["retry_key"])))
    return receipts


def run_once(client: ChavanniClient, *, progress: Any = None) -> dict[str, Any]:
    held = client.read("instruments.held") or []
    prices = client.read("prices") or []
    if progress:
        progress("Reading held instruments and stored prices…")
    breaks = detect_price_breaks(held, prices)
    if progress:
        progress(f"{len(breaks)} price break(s) found; checking reconcile ratios…")
    cards: list[dict[str, Any]] = []
    try:
        reconcile_rows = client.read("get_reconcile_status") or []
        cards = reconcile_cards(reconcile_rows)
    except ChavanniError:
        # Reconcile scope is optional for a deployment that only wants bhavcopy proposals.
        cards = []
    proposal_receipts = propose_price_breaks(client, breaks)
    card_receipts = publish_cards(client, cards)
    return {
        "breaks": len(breaks),
        "cards": len(cards),
        "receipts": proposal_receipts + card_receipts,
        "receipt_ids": [r["id"] for r in proposal_receipts + card_receipts if r.get("id")],
        "proposed": [
            r for r in proposal_receipts if r.get("status") != "failed"
        ],
        "failed": [r for r in proposal_receipts + card_receipts if r.get("status") == "failed"],
    }


def _handler(invocation: dict[str, Any], task: ChavanniClient) -> dict[str, Any]:
    iid = str(invocation["invocation_id"])
    result = run_once(task, progress=lambda m: task.progress(iid, message=m))
    summary = (
        f"Proposed {len(result['proposed'])} corporate action(s) and published "
        f"{result['cards']} card(s)"
    )
    if result["failed"]:
        errors = "; ".join(str(r.get("error") or r.get("detail") or "") for r in result["failed"])
        return {
            "status": "failed",
            "summary": summary + f" with {len(result['failed'])} failed proposal(s)",
            "receipt_ids": result["receipt_ids"],
            "error": errors[:1000] or "Some proposals failed.",
        }
    return {"summary": summary, "receipt_ids": result["receipt_ids"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="chavanni-corp-actions",
        description="Rule-based corporate-action proposer using stored bhavcopy prices and reconcile.",
    )
    parser.add_argument("--url", default=os.environ.get("CHAVANNI_URL", ""))
    parser.add_argument("--token", default=os.environ.get("CHAVANNI_TOKEN", ""))
    parser.add_argument(
        "--extension-id",
        default=os.environ.get("CHAVANNI_EXTENSION_ID", "corp-action-proposer"),
    )
    parser.add_argument(
        "--version", default=os.environ.get("CHAVANNI_EXTENSION_VERSION", "0.1.0")
    )
    parser.add_argument("--once", action="store_true", help="Run once and exit")
    parser.add_argument("--wait", type=float, default=30.0)
    args = parser.parse_args(argv)
    if not args.url or not args.token:
        print("Set CHAVANNI_URL and CHAVANNI_TOKEN first.", file=sys.stderr)
        return 1
    client = ChavanniClient(args.url, args.token, extension_id=args.extension_id, version=args.version)
    try:
        if args.once:
            result = run_once(client)
            print(
                f"{result['breaks']} price break(s), {len(result['proposed'])} proposal(s), "
                f"{result['cards']} card(s)."
            )
            for receipt in result["receipts"]:
                detail = receipt.get("detail") or receipt.get("error") or ""
                print(f"  {receipt.get('id')}: {receipt.get('status')} — {detail}")
            if result["failed"]:
                for receipt in result["failed"]:
                    print(f"  skipped: {receipt.get('error') or receipt.get('detail')}", file=sys.stderr)
            return 0
        run_action_loop(client, _handler, wait=args.wait, log=lambda m: print(m, flush=True))
        return 0
    except KeyboardInterrupt:
        return 0
    except (ChavanniError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
