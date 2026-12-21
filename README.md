# Chavanni Extensions

First-party extensions for [Chavanni](https://github.com/shantanugoel/chavanni), their small
**`chavanni/1`** Python SDK, and the first-party Git marketplace consumed by `chavanni-runner`.
Nothing here imports Chavanni code or runs inside its process.

- **Use an extension:** install and connect one below.
- **Build one:** read the short [extension and marketplace authoring guide](docs/authoring.md).
- **Work on this repo:** see [Layout](#layout) and [Test](#test).

## Use an extension

| Manifest ID | Extension | What it does | Command | Docs |
| --- | --- | --- | --- | --- |
| `push-cli` | Push CLI & folder watcher | Deliver files from a folder, phone sync or script; move them to `done/` or `failed/` with receipts | `chavanni-push` | [README](extensions/push-cli/README.md) |
| `mail-fetcher` | Mail fetcher | Read one IMAP folder/label and deliver statement attachments without deleting mail | `chavanni-mail` | [README](extensions/mail-fetcher/README.md) |
| `corp-action-proposer` | Corporate actions | Rule-based price-break and reconcile proposals/cards, no AI | `chavanni-corp-actions` | [README](extensions/corp-action-proposer/README.md) |
| `converters` | Broker converters | Convert Zerodha or Groww exports into standard Chavanni statement JSON | `chavanni-convert` | [README](extensions/converters/README.md) |

Every extension works standalone. The optional runner (`chavanni-runner` in the Chavanni repo) can
also install and supervise the same self-contained snapshots. AI agents over MCP use Chavanni's own
[CLI & MCP docs](https://github.com/shantanugoel/chavanni/blob/main/docs/cli-and-mcp.md).

```bash
git clone https://github.com/shantanugoel/chavanni-extensions.git
cd chavanni-extensions
uv sync --python 3.12

# Create a connection in Chavanni Settings → Connections using
# extensions/<manifest-id>/chavanni-extension.toml, then copy its one-time token:
export CHAVANNI_URL="http://localhost:8765"
export CHAVANNI_TOKEN="chv_..."

uv run chavanni-push statement.csv
uv run chavanni-convert groww extensions/converters/tests/fixtures/groww_stocks_pnl_report.csv
uv run chavanni-mail --listen
uv run chavanni-corp-actions --once
```

## Build an extension or marketplace

The [authoring guide](docs/authoring.md) has a working SDK example, the minimal extension layout,
how to make a plugin runner-installable, test it, and publish a marketplace. In short:

- `src/chavanni_ext/` is the Python SDK: `ChavanniClient` for the public HTTP contract and
  `client.ensure_compatible(requires)` for startup compatibility checks.
- A marketplace is a repository with `chavanni-marketplace.json` and relative plugin folders.
- A plugin folder is copied into a runner snapshot verbatim: it must contain its manifest,
  `runner.json`, `run.py` launcher, code and any vendored SDK/converter copies it imports.
- This repository itself is a directly usable marketplace; `chavanni-runner` defaults to it.

```bash
uv run chavanni-extensions list
uv run chavanni-extensions manifest mail-fetcher
uv run chavanni-extensions validate
uv run chavanni-extensions validate /path/to/another-marketplace
```

## Layout

```text
src/chavanni_ext/           Shared chavanni/1 SDK (client + compatibility helper)
src/chavanni_marketplace/   Marketplace catalogue/validation CLI + bundled metadata
extensions/<manifest-id>/   One self-contained plugin snapshot per extension
  chavanni-extension.toml     Manifest (id, version, contract, scopes, settings, actions)
  runner.json                 Runner mode/command/env/usage metadata
  run.py                      Snapshot-local launcher for runner installs
  src/<package>/              Extension code
  vendor/                     Generated copies of SDK/converters needed inside the snapshot
  tests/                      That extension's tests
scripts/sync_vendor.py      Refresh and check vendored snapshot copies
docs/authoring.md           Short guide to SDK, extension and marketplace authoring
```

`vendor/` exists because runner snapshots are isolated copies of one plugin folder: `run.py`
adds that folder's `src/` and `vendor/` to `sys.path`, so no imports may reach outside it.
`mail-fetcher`, `corp-action-proposer` and `push-cli` vendor the SDK; `push-cli` also vendors the
converters for `--convert`; `converters` needs neither. After editing shared SDK or converter
code, run `uv run python scripts/sync_vendor.py`; it updates every plugin that imports them (CI
checks with `--check`, including missing copies).

## Test

No Chavanni instance is needed for unit tests:

```bash
uv run --extra dev pytest --ignore=tests/test_e2e.py
```

End-to-end tests start a disposable Chavanni instance from a temporary data folder seeded with
demo data. Point them at a binary with `CHAVANNI_BIN` or at an image with `CHAVANNI_DOCKER_IMAGE`:

```bash
CHAVANNI_BIN=/path/to/chavanni uv run --extra dev pytest tests/test_e2e.py
CHAVANNI_DOCKER_IMAGE=ghcr.io/shantanugoel/chavanni:main uv run --extra dev pytest tests/test_e2e.py
```

## Docker

One root image contains all four extension commands and the SDK:

```bash
docker build -t chavanni-extensions .
docker run --rm chavanni-extensions chavanni-extensions list
docker run --rm -v "$PWD:/work:ro" chavanni-extensions chavanni-convert groww /work/report.csv
```

Each extension README shows its specific environment variables, networking, and volume mounts.

## Runner and other marketplaces

The runner lives in [Chavanni](https://github.com/shantanugoel/chavanni): see its
[Runner docs](https://github.com/shantanugoel/chavanni/blob/main/docs/runner.md) and
[Marketplace docs](https://github.com/shantanugoel/chavanni/blob/main/docs/marketplace.md).
The default official marketplace points at this repository; custom marketplaces use the same
`chavanni-marketplace/1` format and require explicit trust in the runner.

## License

MIT
