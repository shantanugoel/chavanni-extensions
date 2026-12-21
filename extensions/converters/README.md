# Converters

Turn broker exports into the versioned **standard Chavanni statement JSON** (`format: chavanni-statement`, `version: 1`), which Chavanni validates and sends through the same account matching, duplicate and conflict flow as a built-in parser.

## Converters

- `zerodha` — Zerodha Console tradebook CSV/XLSX (comparison converter; matches the built-in reader on its fixtures).
- `groww` — Groww Stocks P&L report (closed lots), CSV/XLSX. Charges are not in the P&L table, and the export has no client ID: pass `--account-id <client id>` or set `CHAVANNI_GROWW_ACCOUNT_ID` so two Groww accounts stay separate. Without one, Chavanni warns and still asks the owner to confirm the account and PAN in **Inbox → To review**.

## CLI

```bash
uv run chavanni-convert zerodha extensions/converters/tests/fixtures/zerodha_tradebook_sample.csv > statement.json
uv run chavanni-convert groww extensions/converters/tests/fixtures/groww_stocks_pnl_report.csv --account-id YOUR_CLIENT_ID -o groww.json
```

Submit the JSON with a `submit:statements` token (or push through the watcher with `chavanni-push --convert groww file.csv`). In Chavanni, open **Inbox → To review** to confirm the owner PAN and commit.

When using the optional runner, install the **Broker converters** plugin and create a tool instance for the saved Chavanni connection and optional `CHAVANNI_GROWW_ACCOUNT_ID`; enter arguments such as `groww groww_stocks_pnl_report.csv` in **Run arguments** and click **Run once** (or use `chavanni-runner instance start <id> --arg groww --arg groww_stocks_pnl_report.csv`). See [Runner docs](https://github.com/shantanugoel/chavanni/blob/main/docs/runner.md).

The JSON Schema is served by Chavanni at `GET /api/ext/schema/statement` (requires a token) and is defined in `chavanni/core/ingest/standard_statement.py` in core.

## Docker

```bash
docker build -f extensions/converters/Dockerfile -t chavanni-convert .
docker run --rm -v "$PWD:/work:ro" chavanni-convert groww /work/groww_stocks_pnl_report.csv > statement.json
```

Pass `--account-id` or `CHAVANNI_GROWW_ACCOUNT_ID` as documented above; the converter only prints statement JSON to stdout.
