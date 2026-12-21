"""Zerodha Console tradebook -> standard Chavanni statement (comparison converter)."""

from __future__ import annotations

import csv
import hashlib
import io
import re
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

STATEMENT_FORMAT = "chavanni-statement"
STATEMENT_VERSION = 1
PRODUCER = {"id": "converters", "version": "0.1.0", "source": "zerodha tradebook"}

CLIENT_ID_FOR_RE = re.compile(
    r"tradebook\s+(?:for|of)\s+((?=[A-Z0-9]*\d)[A-Z]{2,3}[A-Z0-9]{3,5})\b", re.I
)
CLIENT_ID_TOKEN_RE = re.compile(r"\b((?=[A-Z0-9]*\d)[A-Z]{2,3}[A-Z0-9]{3,5})\b")
FILENAME_CLIENT_RE = re.compile(
    r"tradebook[-_]((?=[A-Z0-9]*\d)[A-Z]{2,3}[A-Z0-9]{3,5})\b", re.I
)
ALLOWED_SEGMENTS = frozenset({"", "EQ", "MF", "SM", "BE", "BZ", "GB", "SLB"})

HEADER_ALIASES = {
    "symbol": "symbol",
    "scrip": "symbol",
    "scrip_name": "symbol",
    "trading_symbol": "symbol",
    "tradingsymbol": "symbol",
    "stock_symbol": "symbol",
    "scheme_name": "symbol",
    "fund_name": "symbol",
    "security": "symbol",
    "instrument": "symbol",
    "trade_date": "trade_date",
    "date": "trade_date",
    "execution_date": "trade_date",
    "txn_date": "trade_date",
    "transaction_date": "trade_date",
    "order_date": "trade_date",
    "order_execution_time": "order_execution_time",
    "execution_time": "order_execution_time",
    "trade_time": "order_execution_time",
    "order_time": "order_execution_time",
    "trade_type": "trade_type",
    "type": "trade_type",
    "buy_sell": "trade_type",
    "transaction_type": "trade_type",
    "txn_type": "trade_type",
    "action": "trade_type",
    "side": "trade_type",
    "quantity": "quantity",
    "qty": "quantity",
    "units": "quantity",
    "trade_qty": "quantity",
    "traded_qty": "quantity",
    "price": "price",
    "trade_price": "price",
    "avg_price": "price",
    "average_price": "price",
    "rate": "price",
    "nav": "price",
    "execution_price": "price",
    "isin": "isin",
    "isin_code": "isin",
    "exchange": "exchange",
    "exch": "exchange",
    "segment": "segment",
    "market_segment": "segment",
    "series": "series",
    "trade_id": "trade_id",
    "trade_no": "trade_id",
    "trade_number": "trade_id",
    "order_id": "order_id",
    "order_no": "order_id",
    "order_number": "order_id",
}

_ETF_HINTS = ("BEES", "ETF", "IETF")
_ETF_PREFIXES = ("SETF", "NETF", "EBBETF")
_COMMON_ETFS = {
    "GOLDBEES",
    "NIFTYBEES",
    "BANKBEES",
    "JUNIORBEES",
    "ITBEES",
    "LIQUIDBEES",
    "PSUBNKBEES",
    "SETFNIF50",
    "SETFNIFBK",
    "ICICINIFTY",
    "ICICIB22",
    "CPSEETF",
    "CONSUMBEES",
    "MOM100",
    "MON100",
    "MOTILALOSMIDX100",
}


def _norm_header(cell: object) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(cell or "").strip().lower()).strip("_")


def _canonical(cells: list[object]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for cell in cells:
        canon = HEADER_ALIASES.get(_norm_header(cell), _norm_header(cell))
        if canon and canon in seen:
            out.append("")
            continue
        if canon:
            seen.add(canon)
        out.append(canon)
    return out


def _is_header(canon: list[str]) -> bool:
    cols = {c for c in canon if c}
    return (
        {"symbol", "trade_type", "quantity", "price"} <= cols
        and bool({"trade_date", "order_execution_time"} & cols)
    )


def _decimal(value: object) -> Decimal | None:
    text = str(value if value is not None else "").replace(",", "").strip()
    if not text:
        return None
    try:
        dec = Decimal(text)
    except InvalidOperation:
        return None
    return dec if dec.is_finite() else None


def _parse_date(value: object) -> date:
    if isinstance(value, datetime):
        parsed = value.date()
    elif isinstance(value, date):
        parsed = value
    else:
        text = str(value or "").strip()
        if not text:
            raise ValueError("Empty date")
        parsed = None
        if len(text) >= 10 and text[4] in ("-", "/") and text[7] in ("-", "/"):
            try:
                parsed = date.fromisoformat(text[:10].replace("/", "-"))
            except ValueError:
                parsed = None
        if parsed is None:
            for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d", "%d-%b-%Y"):
                try:
                    parsed = datetime.strptime(text[:11].strip(), fmt).date()
                    break
                except ValueError:
                    continue
            if parsed is None:
                parsed = date.fromisoformat(text[:10])
    if parsed < date(1900, 1, 1):
        raise ValueError("Date before 1900")
    return parsed


def _clean_ref(value: object) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value or "").strip()


def _normalize_symbol(symbol: str) -> str:
    clean = symbol.strip().upper()
    for suffix in ("-EQ", "-BE", "-BZ", "-SM"):
        if clean.endswith(suffix) and len(clean) > len(suffix):
            return clean[: -len(suffix)]
    return clean


def _instrument_kind(isin: str | None, symbol: str, segment: str) -> str:
    if segment == "MF":
        return "mutual_fund"
    ticker = symbol.upper()
    if ticker.startswith("SGB"):
        return "sgb"
    if isin and isin.upper().startswith("INF"):
        if (
            ticker in _COMMON_ETFS
            or ticker.endswith(_ETF_HINTS)
            or ticker.startswith(_ETF_PREFIXES)
            or "ETF" in ticker
        ):
            return "etf"
    if ticker in _COMMON_ETFS or ticker.endswith("BEES"):
        return "etf"
    return "equity"


def _compute_dedup_key(
    *, event_type: str, instrument_key: str, trade_date: date, quantity: Decimal, amount: Decimal, external_ref: str | None
) -> str:
    def norm(value: Decimal) -> str:
        q = value.normalize()
        text = format(q, "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return text or "0"

    parts = [
        event_type.upper(),
        instrument_key.strip().upper(),
        trade_date.isoformat(),
        norm(abs(quantity)),
        norm(abs(amount)),
    ]
    if external_ref and external_ref.strip():
        parts.append(external_ref.strip().upper())
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:32]


def _rows_from_csv(raw: bytes) -> list[list[object]]:
    text = raw.decode("utf-8-sig", errors="replace")
    reader = csv.reader(io.StringIO(text))
    return [list(row) for row in reader]


def _rows_from_xlsx(raw: bytes) -> list[list[object]]:
    try:
        import openpyxl
    except ImportError as exc:  # pragma: no cover - dependency is declared
        raise ValueError("Install openpyxl to convert .xlsx tradebooks.") from exc
    wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    try:
        rows: list[list[object]] = []
        for ws in wb.worksheets:
            for row in ws.iter_rows(values_only=True):
                rows.append(list(row))
        return rows
    finally:
        wb.close()


def _detect_client_id(rows: list[list[object]], filename: str | None) -> str | None:
    for row in rows:
        cells = [str(c).strip() for c in row if c is not None and str(c).strip()]
        if not cells:
            continue
        joined = " ".join(cells)
        match = CLIENT_ID_FOR_RE.search(joined)
        if match:
            return match.group(1).upper()
        for idx, text in enumerate(cells):
            if "client id" in text.lower() or "user id" in text.lower():
                m = CLIENT_ID_TOKEN_RE.search(text)
                if m:
                    return m.group(1).upper()
                if idx + 1 < len(cells):
                    m2 = CLIENT_ID_TOKEN_RE.search(cells[idx + 1])
                    if m2:
                        return m2.group(1).upper()
    if filename:
        m = FILENAME_CLIENT_RE.search(filename)
        if m:
            return m.group(1).upper()
    return None


def convert_zerodha(raw: bytes, filename: str) -> dict[str, Any]:
    """Convert a Zerodha Console tradebook CSV/XLSX to a standard statement."""
    if not raw.strip():
        raise ValueError("Zerodha tradebook file is empty.")
    is_xlsx = filename.lower().endswith(".xlsx") or raw[:4] == b"PK\x03\x04"
    rows = _rows_from_xlsx(raw) if is_xlsx else _rows_from_csv(raw)
    client_id = _detect_client_id(rows, filename)
    external_id = f"ZERODHA-{client_id}" if client_id else "ZERODHA-PRIMARY"
    account_key = f"demat:Zerodha:{external_id}"

    header: list[str] | None = None
    header_idx = -1
    for idx, row in enumerate(rows):
        canon = _canonical(row)
        if _is_header(canon):
            header = canon
            header_idx = idx
            break
    if header is None:
        raise ValueError(
            "Zerodha tradebook header row not found (expected columns: symbol, "
            "trade_date/order_execution_time, trade_type, quantity, price)."
        )

    instruments: dict[str, dict[str, Any]] = {}
    staged: list[tuple[date, str, int, int, dict[str, Any]]] = []
    seen_trade_keys: set[tuple[str, str, str, date, str]] = set()
    warnings: list[str] = []
    malformed = 0
    skipped_segment = 0
    intra_dups = 0
    zero_price = 0
    missing_isin: set[str] = set()
    min_d: date | None = None
    max_d: date | None = None
    row_index = 0

    for raw_row in rows[header_idx + 1 :]:
        if not any(c is not None and str(c).strip() for c in raw_row):
            continue
        row_index += 1
        values = raw_row if is_xlsx else [str(c or "").strip() for c in raw_row]
        data: dict[str, object] = {}
        for idx in range(min(len(header), len(values))):
            key = header[idx]
            if key and key not in data:
                data[key] = values[idx]
        raw_symbol = str(data.get("symbol") or "").strip().upper()
        if not raw_symbol:
            malformed += 1
            continue
        symbol = _normalize_symbol(raw_symbol)
        segment = str(data.get("segment") or "").strip().upper()
        if segment not in ALLOWED_SEGMENTS:
            skipped_segment += 1
            continue
        trade_type = str(data.get("trade_type") or "").strip().lower()
        if trade_type in ("buy", "b"):
            event_type = "BUY"
        elif trade_type in ("sell", "s"):
            event_type = "SELL"
        else:
            malformed += 1
            continue
        qty_dec = _decimal(data.get("quantity"))
        price_dec = _decimal(data.get("price"))
        if qty_dec is None or price_dec is None or qty_dec <= 0 or price_dec < 0:
            malformed += 1
            continue
        qty = abs(qty_dec)
        price = abs(price_dec)
        if price == 0:
            zero_price += 1
        try:
            trade_date = _parse_date(data.get("trade_date") or data.get("order_execution_time"))
        except ValueError:
            malformed += 1
            continue
        isin_raw = str(data.get("isin") or "").strip().upper() or None
        exchange = str(data.get("exchange") or "NSE").strip().upper() or "NSE"
        series = str(data.get("series") or "").strip().upper()
        trade_id = _clean_ref(data.get("trade_id"))
        order_id = _clean_ref(data.get("order_id"))
        exec_time = str(data.get("order_execution_time") or "").strip()
        amount = (qty * price).quantize(Decimal("0.01"))
        inst_key = isin_raw or f"{exchange}:{symbol}"
        if trade_id:
            tkey = (exchange, event_type, inst_key, trade_date, trade_id)
            if tkey in seen_trade_keys:
                intra_dups += 1
                continue
            seen_trade_keys.add(tkey)
        min_d = trade_date if min_d is None or trade_date < min_d else min_d
        max_d = trade_date if max_d is None or trade_date > max_d else max_d
        if inst_key not in instruments:
            kind = _instrument_kind(isin_raw, symbol, segment)
            instruments[inst_key] = {
                "instrument_key": inst_key,
                "kind": kind,
                "isin": isin_raw,
                "amfi_code": None,
                "ticker": symbol,
                "exchange": "AMFI" if segment == "MF" else exchange,
                "name": symbol,
                "amc": None,
                "category": None,
                "sub_category": None,
                "plan_type": None,
                "option_type": None,
                "currency": "INR",
                "metadata": {},
            }
        if isin_raw is None:
            missing_isin.add(symbol)
        dkey = _compute_dedup_key(
            event_type=event_type,
            instrument_key=inst_key,
            trade_date=trade_date,
            quantity=qty,
            amount=amount,
            external_ref=trade_id or None,
        )
        detail: dict[str, Any] = {
            "trade_id": trade_id,
            "order_id": order_id,
            "exchange": exchange,
            "_row_index": row_index,
        }
        if segment:
            detail["segment"] = segment
        if series:
            detail["series"] = series
        if exec_time:
            detail["order_execution_time"] = exec_time
        staged.append(
            (
                trade_date,
                exec_time,
                0 if event_type == "BUY" else 1,
                row_index,
                {
                    "instrument_key": inst_key,
                    "event_type": event_type,
                    "trade_date": trade_date,
                    "quantity": qty,
                    "price": price,
                    "amount": amount,
                    "dedup_key": dkey,
                    "detail": detail,
                    "description": f"Zerodha {event_type} {symbol}",
                },
            )
        )

    staged.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    seen_occ: dict[str, int] = defaultdict(int)
    events: list[dict[str, Any]] = []
    for _, _, _, _, payload in staged:
        dkey = str(payload["dedup_key"])
        occurrence = seen_occ[dkey]
        seen_occ[dkey] += 1
        events.append(
            {
                "account_key": account_key,
                "instrument_key": payload["instrument_key"],
                "event_type": payload["event_type"],
                "trade_date": payload["trade_date"].isoformat(),
                "settle_date": None,
                "quantity": str(payload["quantity"]),
                "price": str(payload["price"]),
                "amount": str(payload["amount"]),
                "fees": "0",
                "currency": "INR",
                "dedup_key": dkey,
                "occurrence_index": occurrence,
                "detail": payload["detail"],
                "description": payload["description"],
            }
        )
    if skipped_segment:
        warnings.append(
            f"Skipped {skipped_segment} non-delivery segment row(s); only EQ/MF/delivery rows are imported."
        )
    if intra_dups:
        warnings.append(
            f"Skipped {intra_dups} duplicate row(s) sharing an identical trade_id inside the file."
        )
    if malformed:
        warnings.append(f"Total malformed rows skipped: {malformed}.")
    if zero_price:
        warnings.append(f"{zero_price} row(s) had zero execution price; verify cost basis.")
    if missing_isin:
        warnings.append(
            f"Missing ISIN for symbol(s): {', '.join(sorted(missing_isin))}; matched by exchange ticker."
        )
    return {
        "format": STATEMENT_FORMAT,
        "version": STATEMENT_VERSION,
        "producer": {**PRODUCER, "id": "converters-zerodha"},
        "source_kind": "zerodha_tradebook",
        "accounts": [
            {
                "account_key": account_key,
                "kind": "demat",
                "institution": "Zerodha",
                "external_id": external_id,
                "detected_pan": None,
                "holding_pattern": "single",
                "holder_names": [],
                "holder_pans": [],
                "coverage_start": min_d.isoformat() if min_d else None,
                "coverage_end": max_d.isoformat() if max_d else None,
                "listing_complete": True,
            }
        ],
        "instruments": instruments,
        "events": events,
        "snapshots": [],
        "warnings": warnings,
    }
