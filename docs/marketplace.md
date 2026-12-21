# Marketplaces and plugins

The runner ships a bundled first-party marketplace from the package resources. You can add custom marketplaces by local folder or git URL, refresh their catalogue, and install individual plugins. Standing instructions for third-party marketplaces never auto-install or auto-apply anything.

## Catalogue file

A marketplace is a directory containing `chavanni-marketplace.json`:

```json
{
  "schema": "chavanni-marketplace/1",
  "id": "my-marketplace",
  "name": "My marketplace",
  "description": "Internal extensions",
  "plugins": [
    {
      "id": "demo-ext",
      "name": "Demo extension",
      "version": "0.1.0",
      "description": "What it does",
      "path": "extensions/demo"
    }
  ]
}
```

Each `path` is relative to the marketplace root, must stay inside it, and must be a real directory. Plugin `id` values are unique across all marketplaces, including installed plugin IDs. Duplicate IDs are rejected. Only regular files and directories are copied: symlinks, special files and path traversal are rejected, while `.git`, cache directories and `.pyc` files are skipped and never copied.

## Plugin folder

A plugin folder keeps its extension self-contained:

```text
chavanni-marketplace.json
extensions/demo/
  chavanni-extension.toml   # chavanni/1 manifest (id, version, scopes, settings, actions)
  runner.json               # how the runner launches it locally
  src/...                   # extension code / SDK import
  tests/...
  README.md
```

`runner.json` uses schema `chavanni-runner-plugin/1`:

```json
{
  "schema": "chavanni-runner-plugin/1",
  "mode": "service",
  "command": ["chavanni-mail", "--listen"],
  "env": ["CHAVANNI_IMAP_HOST", "CHAVANNI_IMAP_USER", "CHAVANNI_IMAP_PASSWORD"],
  "usage": "chavanni-mail --listen"
}
```

- `mode`: `service` (long-running, supervised and restarted with backoff) or `tool` (one-shot, requires `usage`).
- `command`: non-empty array of strings; executed directly with `shell=False`, never through a shell. Service commands run with cwd set to the plugin snapshot; tool commands run in the instance's working folder (default home). Use an installed console command or a script inside the snapshot (for example `./tool.py` or `["python3", "tool.py"]`, which the runner resolves inside the snapshot and rejects if missing or escaping). Interpreter commands must run a snapshot script; inline/module code forms (`-c`, `-m`, `-e`, `--eval`), options that load extra code/config files (`--require`, `-r`, `-I`), and other unsupported interpreter options are rejected. The runner supplies an allowlisted environment plus the instance's `CHAVANNI_URL`, `CHAVANNI_TOKEN`, `CHAVANNI_EXTENSION_ID` and `CHAVANNI_EXTENSION_VERSION`.
- `env`: names of additional local secret environment variables the UI may ask for. Values stay in the runner's private instance file. Names that could alter interpreter/runtime/linker behaviour (`LD_*`, `DYLD_*`, `PYTHON*`, `PATH`, `HOME`, and similar) and core-reserved `CHAVANNI_*` names are rejected.
- `usage`: required for tool plugins; shown in the UI and `plugin list`.
- The manifest ID must match the entry's `id` and the manifest contract must be `chavanni/1`. The plugin's manifest version is the catalogue version.

Plugins must still be installed in Chavanni **Settings → Connections** (using the manifest, paste or copy from the runner) to get a token and approve scopes. The runner never talks to a marketplace on Chavanni's behalf and never writes the ledger.

## Adding a marketplace

From the **Marketplaces** tab, or the CLI:

- **Local folder**: select the folder containing `chavanni-marketplace.json`; the absolute path is stored. Re-run **Update** after changing it.
- **Git URL**: `https://`, `ssh://`, `git@` style URL; the runner clones with batch mode and no prompts, strips `.git`, validates the full tree, then keeps a private copy. Do not put credentials in the URL.

Git operations use `git` on `PATH`; add `https://` or `ssh://` URLs only from sources you trust. A failed clone/validation leaves the previous marketplace unchanged. Updating a marketplace refreshes only its catalogue listing; installed snapshots are not changed until you explicitly **Install** or **Upgrade** a plugin (and endpoints that run code still need `--trust` or the UI trust confirmation for external marketplaces).

Removing a marketplace removes its catalogue. It refuses while an installed plugin still belongs to it; uninstall those plugins first. Installed plugin snapshots remain immutable until upgraded or uninstalled.

## Authoring checklist

1. Keep one plugin per folder under `extensions/<name>/`, with `chavanni-extension.toml`, `runner.json`, README and tests.
2. Declare every secret environment variable in `runner.json` `env`; never put secrets in settings or the manifest.
3. Use `chavanni-extensions validate` to validate the bundled marketplace, manifests and runner metadata.
4. Use `chavanni-extensions manifest <id>` to print a manifest for Connections.
5. Follow the same `chavanni/1` scope and review rules as first-party extensions: files and proposed changes land in Inbox → To review, and automatic checks default to 0 (off).
