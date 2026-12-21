"""Groww P&L report -> standard Chavanni statement.

Groww's Stocks P&L report (Reports -> Stocks -> P&L -> Download) is a flat table:

Stock name, ISIN, Quantity, Buy date, Buy price, Buy value, Sell date, Sell price,
Sell value, Realised P&L, Remark

Dates are DD-MM-YYYY and rows are closed lots. Charges are only in the report summary, so they are
not invented here; the owner reviews the preview before committing.
"""

from __future__ import annotations

import csv
import hashlib
import io
import os
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

STATEMENT_FORMAT = "chavanni-statement"
STATEMENT_VERSION = 1

HEADERS = (
    "stock name",
    "isin",
    "quantity",
    "buy date",
    "buy price",
    "buy value",
    "sell date",
    "sell price",
    "sell value",
    "realised p&l",
    "remark",
)


def _norm(text: object) -> str:
    return " ".join(str(text or "").strip().lower().split())


def _decimal(value: object) -> Decimal | None:
    text = str(value if value is not None else "")
    for junk in ("₹", ",", " ", "\u00a0"):
        text = text.replace(junk, "")
    if text in ("", "-", "--", "—"):
        return None
    negative = text.startswith("(") and text.endswith(")")
    if negative:
        text = text[1:-1]
    try:
        dec = Decimal(text)
    except InvalidOperation:
        return None
    if not dec.is_finite():
        return None
    return -abs(dec) if negative else dec


def _date(value: object) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d-%b-%Y", "%d %b %Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Unrecognized date '{text}'")


def _dedup_key(
    *,
    event_type: str,
    instrument_key: str,
    trade_date: date,
    quantity: Decimal,
    amount: Decimal,
    external_ref: str | None,
) -> str:
    def norm(value: Decimal) -> str:
        text = format(value.normalize(), "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return text or "0"

    parts = [
        event_type.upper(),
        instrument_key.upper(),
        trade_date.isoformat(),
        norm(abs(quantity)),
        norm(abs(amount)),
    ]
    if external_ref:
        parts.append(external_ref.strip().upper())
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:32]


def _read_rows(raw: bytes, filename: str) -> list[list[object]]:
    if filename.lower().endswith(".xlsx") or raw[:4] == b"PK\x03\x04":
        import openpyxl

        wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        try:
            rows: list[list[object]] = []
            for ws in wb.worksheets:
                for row in ws.iter_rows(values_only=True):
                    rows.append(list(row))
            return rows
        finally:
            wb.close()
    text = raw.decode("utf-8-sig", errors="replace")
    return [list(row) for row in csv.reader(io.StringIO(text))]


def convert_groww(
    raw: bytes, filename: str, *, account_id: str | None = None
) -> dict[str, Any]:
    if not raw.strip():
        raise ValueError("Groww file is empty.")
    rows = _read_rows(raw, filename)
    client_id = (
        account_id or os.environ.get("CHAVANNI_GROWW_ACCOUNT_ID") or ""
    ).strip()
    external_id = client_id[:120] if client_id else "GROWW"
    account_key = f"demat:Groww:{external_id}"
    instruments: dict[str, dict[str, Any]] = {}
    events: list[dict[str, Any]] = []
    seen_occ: dict[str, int] = defaultdict(int)
    used = 0
    skipped = 0
    warnings: list[str] = []
    if not client_id:
        warnings.append(
            "This Groww P&L report has no client ID. Set CHAVANNI_GROWW_ACCOUNT_ID "
            "(or pass --account-id) so two Groww accounts stay separate. Confirm the account "
            "and PAN in Inbox → To review before applying."
        )
    min_date: date | None = None
    max_date: date | None = None
    remarks: list[str] = []

    for row_number, row in enumerate(rows, start=1):
        cells = [("" if c is None else c) for c in row]
        normalized = [_norm(c) for c in cells[:11]]
        if normalized[: len(HEADERS)] == list(HEADERS):
            continue
        if not any(str(c).strip() for c in cells):
            continue
        if len(cells) < 10 or not str(cells[0]).strip():
            skipped += 1
            continue
        name = " ".join(str(cells[0]).split())
        isin = str(cells[1]).strip().upper() or None
        quantity = _decimal(cells[2])
        try:
            buy_date = _date(cells[3])
            sell_date = _date(cells[6])
        except ValueError:
            skipped += 1
            continue
        buy_price = _decimal(cells[4])
        buy_value = _decimal(cells[5])
        sell_price = _decimal(cells[7])
        sell_value = _decimal(cells[8])
        remark = str(cells[10]).strip() if len(cells) > 10 else ""
        if quantity is None or quantity <= 0:
            skipped += 1
            continue
        if buy_price is None and buy_value is not None:
            buy_price = buy_value / quantity
        if sell_price is None and sell_value is not None:
            sell_price = sell_value / quantity
        if buy_value is None and buy_price is not None:
            buy_value = (buy_price * quantity).quantize(Decimal("0.01"))
        if sell_value is None and sell_price is not None:
            sell_value = (sell_price * quantity).quantize(Decimal("0.01"))
        if buy_price is None or sell_price is None or buy_value is None or sell_value is None:
            skipped += 1
            continue
        if remark:
            remarks.append(remark)
        instrument_key = isin or f"GROWW:{name.upper().replace(' ', '_')}"
        if instrument_key not in instruments:
            kind = "etf" if isin and isin.startswith("INF") else "equity"
            instruments[instrument_key] = {
                "instrument_key": instrument_key,
                "kind": kind,
                "isin": isin,
                "amfi_code": None,
                "ticker": None,
                "exchange": "NSE",
                "name": name,
                "amc": None,
                "category": None,
                "sub_category": None,
                "plan_type": None,
                "option_type": None,
                "currency": "INR",
                "metadata": {},
            }
        for event_type, trade_date, price, amount in (
            ("BUY", buy_date, buy_price, buy_value),
            ("SELL", sell_date, sell_price, sell_value),
        ):
            if min_date is None or trade_date < min_date:
                min_date = trade_date
            if max_date is None or trade_date > max_date:
                max_date = trade_date
            external_ref = f"{row_number}:{event_type}" if False else None
            dkey = _dedup_key(
                event_type=event_type,
                instrument_key=instrument_key,
                trade_date=trade_date,
                quantity=quantity,
                amount=amount,
                external_ref=external_ref,
            )
            occurrence = seen_occ[dkey]
            seen_occ[dkey] += 1
            detail = {"_row_index": used, "source_row": row_number}
            if remark:
                detail["remark"] = remark
            events.append(
                {
                    "account_key": account_key,
                    "instrument_key": instrument_key,
                    "event_type": event_type,
                    "trade_date": trade_date.isoformat(),
                    "settle_date": None,
                    "quantity": str(quantity),
                    "price": str(price),
                    "amount": str(amount),
                    "fees": "0",
                    "currency": "INR",
                    "dedup_key": dkey,
                    "occurrence_index": occurrence,
                    "detail": detail,
                    "description": f"Groww {event_type} {name}",
                }
            )
        used += 1
    if used == 0:
        raise ValueError("No Groww P&L trade rows were found in this file.")
    if skipped:
        warnings.append(
            f"Skipped {skipped} row(s) that were not Groww P&L trade rows or could not be read."
        )
    producer: dict[str, Any] = {
        "id": "converters-groww",
        "version": "0.1.0",
        "source": "groww p&l report",
        "note": (
            "Converted from Groww Stocks P&L. Charges are not in the table; verify before filing."
            + (f" Remarks seen: {'; '.join(sorted(set(remarks))[:3])}" if remarks else "")
        ),
    }
    return {
        "format": STATEMENT_FORMAT,
        "version": STATEMENT_VERSION,
        "producer": producer,
        "source_kind": "groww_pl",
        "accounts": [
            {
                "account_key": account_key,
                "kind": "demat",
                "institution": "Groww",
                "external_id": external_id,
                "detected_pan": None,
                "holding_pattern": "single",
                "holder_names": [],
                "holder_pans": [],
                "coverage_start": min_date.isoformat() if min_date else None,
                "coverage_end": max_date.isoformat() if max_date else None,
                "listing_complete": True,
            }
        ],
        "instruments": instruments,
        "events": events,
        "snapshots": [],
        "warnings": warnings,
    }
