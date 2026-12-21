# Push CLI & folder watcher

Delivers statements from a folder, script, phone sync or Syncthing to Chavanni. Uses only `submit:files` (and `submit:statements` when converting).

## Setup (2 minutes)

1. In Chavanni **Settings → Connections**, add `chavanni-extension.toml` from this folder and approve the scopes.
2. Set `CHAVANNI_URL` and `CHAVANNI_TOKEN`.
3. Push a file or watch a folder:

```bash
uv run chavanni-push statement.pdf
uv run chavanni-push --watch ~/Dropbox/statements --interval 5
```

Delivered files move to `done/<name>` with `<name>.receipt.json` beside them. Files with a failed or rejected receipt move to `failed/`. If Chavanni is unreachable the file stays in the folder and is retried later; its retry key is the file hash, so it is never delivered twice. `--watch` waits for one unchanged poll (size and modification time) before reading a new file, so a copy still in progress is not submitted early. `--convert groww` uses `CHAVANNI_GROWW_ACCOUNT_ID` when set.

Use `--convert zerodha` or `--convert groww` to convert matching files to the standard statement JSON first (requires `submit:statements`). Re-pushing a file already uploaded manually returns a duplicate receipt and adds nothing.

When using the optional runner, install the **Push CLI & folder watcher** plugin, create a tool instance with your Chavanni URL/token (and `CHAVANNI_GROWW_ACCOUNT_ID` if converting), enter the file/folder arguments in **Run arguments** and click **Run once** (or use `chavanni-runner instance start <id> --arg ...`). See [Runner docs](https://github.com/shantanugoel/chavanni/blob/main/docs/runner.md).

## Docker

```bash
docker build -t chavanni-extensions .
docker run --rm --network host -e CHAVANNI_URL -e CHAVANNI_TOKEN -v "$HOME/statements:/watch" \
  chavanni-extensions chavanni-push --watch /watch
```

Use `--add-host=host.docker.internal:host-gateway` and `CHAVANNI_URL=http://host.docker.internal:8765` if you are not using Linux host networking.
