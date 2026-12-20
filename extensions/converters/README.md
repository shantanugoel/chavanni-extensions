# Converters

Turn broker exports into the versioned **standard Chavanni statement JSON** (`format: chavanni-statement`, `version: 1`), which Chavanni validates and sends through the same account matching, duplicate and conflict flow as a built-in parser.

## Converters

- `zerodha` — Zerodha Console tradebook CSV/XLSX (comparison converter; matches the built-in reader on its fixtures).
- `groww` — Groww Stocks P&L report (closed lots), CSV/XLSX. Charges are not in the P&L table; the owner verifies the preview before committing.

## CLI

```bash
uv run chavanni-convert zerodha tests/fixtures/zerodha_tradebook_sample.csv > statement.json
uv run chavanni-convert groww tests/fixtures/groww_stocks_pnl_report.csv -o groww.json
```

Submit the JSON with a `submit:statements` token (or push through the watcher with `chavanni-push --convert groww file.csv`). In Chavanni, open **Inbox → To review** to confirm the owner PAN and commit.

The JSON Schema is served by Chavanni at `GET /api/ext/schema/statement` (requires a token) and is defined in `chavanni/core/ingest/standard_statement.py` in core.
