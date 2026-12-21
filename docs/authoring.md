# Build an extension or marketplace

This is the short path from using the SDK to a runner-installable extension and a Git marketplace.
For the full contract and runner behavior see Chavanni's
[Extensions](https://github.com/shantanugoel/chavanni/blob/main/docs/extensions.md),
[Runner](https://github.com/shantanugoel/chavanni/blob/main/docs/runner.md) and
[Marketplace](https://github.com/shantanugoel/chavanni/blob/main/docs/marketplace.md) docs.

## 1. Use the SDK

With this checkout installed (`uv sync --python 3.12`), create a connection in Chavanni
**Settings → Connections** and set `CHAVANNI_URL` and `CHAVANNI_TOKEN`. The SDK talks only to the
public HTTP API:

```python
import os
from pathlib import Path

from chavanni_ext import ChavanniClient, file_retry_key

path = Path("statement.csv")
data = path.read_bytes()
with ChavanniClient(
    os.environ["CHAVANNI_URL"],
    os.environ["CHAVANNI_TOKEN"],
    extension_id="demo-upload",
    version="0.1.0",
) as client:
    client.ensure_compatible()
    print(client.submit_file(path.name, content=data, retry_key=file_retry_key(data)))
```

`ensure_compatible(requires=())` checks the contract and any feature tokens from `/api/ext/connection`.
An older Chavanni that returns 404 is treated as base `chavanni/1` with no advertised features, so
extensions that require feature tokens fail clearly while plain `chavanni/1` extensions continue to
work. Pass tokens only when the extension genuinely needs that behavior; additive API changes do not
require bumping `contract = "chavanni/1"`.

## 2. Make it an extension

One folder per extension, named by its manifest ID:

```text
extensions/demo-upload/
  chavanni-extension.toml
  runner.json
  run.py
  src/demo_upload/__init__.py
  vendor/chavanni_ext/        # copy of src/chavanni_ext for isolated runner snapshots
  tests/test_demo_upload.py
```

`chavanni-extension.toml` declares identity, scopes, optional settings/actions and limits:

```toml
id = "demo-upload"
version = "0.1.0"
contract = "chavanni/1"

[scopes]
submit = ["files"]
```

Put the example above in `main()` (accepting a file argument with `argparse`) inside
`src/demo_upload/__init__.py`. Never put passwords or tokens in settings or the manifest; secrets
belong in environment variables managed by the user or runner.

## 3. Make it runner-installable

The runner copies this folder verbatim into an immutable snapshot and runs the command from
`runner.json` with no shell and no install-time `pip`:

```json
{
  "schema": "chavanni-runner-plugin/1",
  "mode": "tool",
  "command": ["python3", "run.py"],
  "env": [],
  "usage": "demo-upload <file>"
}
```

Use `"mode": "service"` for a long-running `--listen` process and `"mode": "tool"` for one-shot
commands (tools require `usage` and run in the instance's working folder). The snapshot-local
`run.py` adds its own `src/` and `vendor/` to `sys.path`:

```python
#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
for entry in (ROOT / "src", ROOT / "vendor"):
    if entry.is_dir():
        sys.path.insert(0, str(entry))

if __name__ == "__main__":
    from demo_upload import main

    raise SystemExit(main())
```

The runner's Python provides `httpx` and `openpyxl`; vendor any additional dependency or code the
plugin imports inside its own folder. This repository keeps canonical SDK/converters under `src/`
and `extensions/*/src/`. `uv run python scripts/sync_vendor.py` finds plugins that import the SDK or
converters and refreshes their `vendor/` copies (and `--check` fails if a needed copy is missing or
stale). Other third-party dependencies must be copied into `vendor/` manually. Symlinks are rejected
by both the runner and `chavanni-extensions validate`.

## 4. Test it

- Unit-test the extension package directly (fixtures and fake clients need no Chavanni).
- Smoke-test a copied folder from another working directory in an isolated environment that has
  only the runtime dependencies (`httpx`, `openpyxl`), not this checkout installed; otherwise the
  checkout's SDK can hide a missing `vendor/` copy:

  ```bash
  python3 -m venv /tmp/demo-check-venv
  /tmp/demo-check-venv/bin/pip install httpx openpyxl
  cp -r extensions/demo-upload /tmp/demo-upload
  (cd /tmp && /tmp/demo-check-venv/bin/python /tmp/demo-upload/run.py --help)
  ```
- Run `uv run chavanni-extensions validate` to check this repository's index, manifests, runner
  metadata, referenced launchers and symlink/special-file safety. It is a metadata check, not a
  runtime test: it does not verify that every imported module is present in `src/` or `vendor/`.
- For a service plugin, also test `--listen`; the mail fetcher is a complete first-party example.

To expose a command for standalone use in this repo, add its package to
`[tool.hatch.build.targets.wheel].packages`, add the command to `[project.scripts]` in
`pyproject.toml`, and add its manifest/runner/launcher/source/vendor files to the wheel
`force-include` mappings so installed bundled snapshots stay complete. An independent marketplace
does not need any of those packaging entries; its plugin folder still needs the manifest,
`run.py`, `runner.json`, code and vendored runtime dependencies.

## 5. Publish a marketplace

A marketplace is any Git repository or local directory containing `chavanni-marketplace.json` and
the referenced plugin folders:

```json
{
  "schema": "chavanni-marketplace/1",
  "id": "my-marketplace",
  "name": "My marketplace",
  "description": "Personal Chavanni extensions.",
  "plugins": [
    {
      "id": "demo-upload",
      "name": "Demo upload",
      "version": "0.1.0",
      "description": "Upload a statement file.",
      "path": "extensions/demo-upload"
    }
  ]
}
```

Plugin IDs must be unique across configured marketplaces and match the manifest `id` and version;
paths are relative to the marketplace root and must contain the complete self-contained snapshot.
Commit every file the plugin needs. Validate with
`chavanni-extensions validate /path/to/marketplace` (metadata and path/link checks only), then add it in the runner
(**Marketplaces → Add custom marketplace**, or `chavanni-runner marketplace add my-marketplace <path-or-git-url>`).
External marketplaces are untrusted until you explicitly confirm trust; refresh is catalogue-only
and plugin code changes only on explicit install/upgrade/rollback. Updating a plugin that changes
its manifest may wait for the owner to update the connection manifest in Chavanni Connections.
