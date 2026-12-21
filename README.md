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

## Optional runner

For a guided setup, multiple independent instances and background supervision, start the optional companion:

```bash
uv run chavanni-runner serve
```

It opens a local-only UI at `http://127.0.0.1:4310` (the printed URL signs you in) where you can install bundled or custom-marketplace plugins, copy a connection manifest for Chavanni, add one or more instances (each with its own token, scopes, settings and local secret environment) and start/stop them. Automatic checks stay extension-owned and off by default (`auto_check_minutes = 0`); turn them on per instance in **Settings → Connections**. The runner never runs inside or spawns Chavanni, and every extension below still works standalone without it.

See [Runner docs](docs/runner.md) and [Marketplaces and plugin authoring](docs/marketplace.md).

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
uv run --extra dev pytest --ignore=tests/test_e2e.py
```

End-to-end tests start a disposable Chavanni instance from a temporary data folder seeded with demo data. Point them at a binary with `CHAVANNI_BIN`, or at a published image with `CHAVANNI_DOCKER_IMAGE`:

```bash
CHAVANNI_BIN=/path/to/chavanni uv run --extra dev pytest tests/test_e2e.py
CHAVANNI_DOCKER_IMAGE=ghcr.io/shantanugoel/chavanni:main uv run --extra dev pytest tests/test_e2e.py
```

## Docker

The root `Dockerfile` builds one image with every bundled command and the runner; `compose.yaml` is an optional host-networked local runner example (Linux, or Docker Desktop with host networking enabled):

```bash
docker build -t chavanni-extensions:local .
docker run --rm chavanni-extensions:local chavanni-extensions list
docker run --rm --network host -e CHAVANNI_URL=http://127.0.0.1:8765 -e CHAVANNI_TOKEN \
  -v "$PWD/inbox:/watch" chavanni-extensions:local chavanni-push --watch /watch
docker compose up -d --build
```

Per-extension Dockerfiles remain available too; see each extension README for its entry command.

## License

MIT
