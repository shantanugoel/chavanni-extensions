# Chavanni Extensions

First-party extensions for [Chavanni](https://github.com/shantanugoel/chavanni), built only on its public **`chavanni/1`** extension contract. Nothing here imports Chavanni code or runs inside its process.

| Extension | What it does | Doors | Command |
| --- | --- | --- | --- |
| [Push CLI & folder watcher](extensions/push/README.md) | Deliver files from a folder, phone sync or script; move to `done/` or `failed/` with the receipt beside each file | Ingest | `chavanni-push` |
| [Mail fetcher](extensions/mail_fetcher/README.md) | Read one IMAP folder/label and deliver statement attachments without deleting mail | Ingest | `chavanni-mail` |
| [Converters](extensions/converters/README.md) | Turn Zerodha or Groww exports into the standard Chavanni statement JSON | Ingest | `chavanni-convert` |
| [Corporate-action proposer](extensions/corp_actions/README.md) | Spot price breaks in stored bhavcopy prices and reconcile ratios; propose changes or publish cards, no AI | Read, Change, Show | `chavanni-corp-actions` |
| AI agents over MCP | Any MCP agent can use `submit_statement`, `propose_change` and `publish_report`; see [docs in Chavanni](https://github.com/shantanugoel/chavanni/blob/main/docs/cli-and-mcp.md) | All four | Chavanni `/mcp` |

Each extension lives in its own folder under `extensions/<name>/` with its manifest, `runner.json`, README, Dockerfile, code and tests. `chavanni-extensions list` lists bundled extensions and `chavanni-extensions manifest <id>` prints a manifest to paste in Connections; `chavanni-marketplace.json` is the bundled marketplace index (custom marketplaces use the same schema).

## Install (2 minutes)

```bash
git clone https://github.com/shantanugoel/chavanni-extensions.git
cd chavanni-extensions
uv sync --python 3.12
```

In Chavanni open **Settings → Connections**, add an extension from its manifest (`extensions/<name>/chavanni-extension.toml`), approve only the scopes you expect, and copy the token shown once. Or use **Script token without manifest** and tick the scopes you need.

Set the connection once per shell:

```bash
export CHAVANNI_URL="http://localhost:8765"
export CHAVANNI_TOKEN="chv_..."
```

Then use any command below. Examples:

```bash
uv run chavanni-push statement.csv
uv run chavanni-push --watch ~/Dropbox/statements
uv run chavanni-convert groww groww_stocks_pnl_report.csv > statement.json
uv run chavanni-mail --listen
uv run chavanni-corp-actions --once
```

## What the contract guarantees

- Tokens are scoped (`read:*`, `submit:*`, `propose:*`, `publish:reports`) and PAN-limited when you choose PANs.
- Extensions never write the ledger directly. Files and changes land in **Inbox → To review**; approval is bound to a fresh preview and applies as one undoable unit.
- Re-delivery is safe: `retry_key` returns the same receipt for the same content, and the same file hash is never imported twice.
- Pull-based actions (`Check now`) work behind NAT: the extension long-polls `GET /api/ext/actions/next`.

## Test

Unit tests need no Chavanni instance:

```bash
uv run --extra dev pytest tests/test_client.py tests/test_catalogue.py extensions/*/tests
```

End-to-end tests start a disposable Chavanni instance from a temporary data folder seeded with demo data. Point them at a binary with `CHAVANNI_BIN`, or at a published image with `CHAVANNI_DOCKER_IMAGE`:

```bash
CHAVANNI_BIN=/path/to/chavanni uv run --extra dev pytest tests/test_e2e.py
CHAVANNI_DOCKER_IMAGE=ghcr.io/shantanugoel/chavanni:main uv run --extra dev pytest tests/test_e2e.py
```

## Docker

Build any extension from the repository root; see each extension README for its entry command:

```bash
docker build -f extensions/push/Dockerfile -t chavanni-push .
docker run --rm -e CHAVANNI_URL -e CHAVANNI_TOKEN -v "$PWD/inbox:/watch" chavanni-push --watch /watch
```

## License

MIT
