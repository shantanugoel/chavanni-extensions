# Chavanni Runner

`chavanni-runner` is an optional local companion for people who want extensions to run in the background and be managed from one place. It is a separate Python process: nothing is spawned by Chavanni, nothing imports Chavanni code, and every extension still works on its own with environment variables and a `chavanni/1` token.

Use the runner when you want:

- a local UI at `http://127.0.0.1:4310` instead of managing shell processes by hand;
- several independent connections (instances) of the same extension, each with its own token, scopes, settings and local secrets;
- automatic restarts after a crash, bounded redacted logs, and a local plugin/marketplace browser;
- extension-owned `auto_check_minutes` schedules without cron, while extensions remain independently runnable.

**Connections in Chavanni stays authoritative.** You still add the manifest or instance, approve scopes, choose trust, set non-secret settings and PAN limits, and approve anything in **Inbox → To review**. The runner only stores the local Chavanni URL/token, the extension's own secret environment variables, installed plugin snapshots and process state.

## Start

```bash
uv sync --python 3.12
uv run chavanni-runner serve
```

The command prints an authorized local UI URL (the token is in the URL fragment, never in server logs or page HTML) and the token file path, default `~/.config/chavanni-runner/api_token`. Open the URL, or paste the token into the UI. Only one runner can use a runner home at a time.

Runner options:

```bash
chavanni-runner --home ~/.config/chavanni-runner --port 4310 serve
```

`--port` or `CHAVANNI_RUNNER_PORT` changes the port. The HTTP server binds loopback only (`127.0.0.1`); API calls require `Authorization: Bearer <token>`, a loopback `Host`, and same-origin `Origin` for mutations. Do not put the runner API behind a reverse proxy or expose it to a network.

## First setup (about 3 minutes)

1. Start the runner and open its authorized URL.
2. Open **Plugins** and install **Mail fetcher**, **Corporate actions**, **Broker converters** or **Push CLI**. Bundled first-party plugins need no extra trust step. A plugin from a custom marketplace asks you to confirm trust because it runs code from that marketplace.
3. In Chavanni **Settings → Connections**, open **Add extension**, paste the manifest (use **Copy manifest** in the runner's **Add instance** wizard), and approve the scopes you expect. Copy the extension ID and the one-time token.
4. Back in **Instances → Add instance**, choose the installed plugin, enter the instance name, Chavanni URL (`http://127.0.0.1:8765` by default), extension ID and token, and fill any secret environment variables the plugin declares (for example IMAP host/user/password or Groww account ID). Save and start it.
5. For an extension with automatic checks, set `auto_check_minutes` in **Connections** for that instance. It is 0 (off) by default. The running extension owns its loop; the runner only supervises the process. `Check now` works whenever the instance is running.

To connect a second independent account, repeat **Add instance** with a second connection from Chavanni. Each runner instance keeps its own extension ID, token, secret environment and logs.

## Service and tool plugins

- **Service** plugins start a long-running process (Mail fetcher and Corporate actions run with `--listen`) and are restarted with backoff if they exit unexpectedly. A crash loop stops automatic restarts and says so in the logs; after fixing the problem use **Start**.
- **Tool** plugins are one-shot commands (Push CLI and converters). Their `usage` line is shown in the UI. Create an instance to keep its Chavanni URL/token and environment secrets; optionally set **Working folder** (an absolute existing directory; it defaults to your home directory). Type arguments in the instance's **Run arguments** field (quoted shell-style, without invoking a shell), and click **Run once**. Relative file paths resolve from the working folder; absolute paths work as-is. With the CLI, repeat `--arg` after `instance start <id>` and pass one argument per flag; use `--workdir <path>` on `instance add` or `instance update`.

Installing a plugin copies an immutable snapshot. Upgrading it replaces the snapshot and restarts running service instances; if a restart fails, the API and CLI report which instance failed. It stays failed and follows the normal restart backoff/crash-loop protection; check its logs and fix or stop it.

## CLI

The CLI talks to the running runner daemon through the same authenticated loopback API:

```bash
chavanni-runner status
chavanni-runner marketplace list
chavanni-runner marketplace add my-marketplaces https://example.com/my-marketplaces.git
chavanni-runner marketplace update my-marketplaces
chavanni-runner plugin list
chavanni-runner plugin install mail-fetcher
chavanni-runner plugin install demo-ext --marketplace my-marketplaces --trust
chavanni-runner plugin upgrade mail-fetcher
chavanni-runner instance list
chavanni-runner instance add "Gmail statements" --plugin mail-fetcher \
  --url http://127.0.0.1:8765 --extension-id mail-fetcher \
  --token chv_... --env CHAVANNI_IMAP_HOST=imap.gmail.com \
  --env CHAVANNI_IMAP_USER=you@example.com --env CHAVANNI_IMAP_PASSWORD=app-password \
  --start
chavanni-runner instance logs gmail-statements
chavanni-runner instance stop gmail-statements
chavanni-runner instance remove gmail-statements
chavanni-runner plugin uninstall mail-fetcher
```

For a tool instance, pass arguments after `start`:

```bash
chavanni-runner instance start push-cli --arg statement.pdf
chavanni-runner instance start converters --arg groww --arg groww_stocks_pnl_report.csv
```

Relative tool arguments resolve from the instance's working folder (home by default); set it with `instance add ... --workdir /path/to/statements` or `instance update <id> --workdir /path/to/statements`.

External marketplace plugins require `--trust` on install/upgrade. `plugin install` and `plugin upgrade` return a non-zero exit code if an upgrade could not restart a running service instance.

## Files, backups and security

The runner home (default `~/.config/chavanni-runner`, or `CHAVANNI_RUNNER_HOME` / `--home`) is private (0700 directories, 0600 files):

- `state.json` — instances, marketplaces, plugin snapshots metadata and desired state;
- `api_token` — local runner API token;
- `instances/<id>.env.json` — that instance's Chavanni token and declared secret environment variables;
- `logs/<id>.log` and `.log.1` — redacted, bounded logs (512 KB per file, rotated once);
- `plugins/` — immutable installed plugin snapshots;
- `marketplaces/` — copied marketplace catalogue snapshots.

Secrets are never returned by the API, and secret fields start blank in the UI; editing shows whether a value is currently set, and leaving it blank keeps it. Logs redact the instance token and declared secret values, but logs can still contain other output from a plugin, so treat the runner home as private.

Chavanni backups do not include the runner home. Back it up separately if you want to keep local secrets and process settings, or recreate instances from Chavanni Connections after restoring core. Uninstalling a plugin requires removing its instances first. Deleting an instance removes its local secret file and logs.

## Docker / Compose

The repository root `Dockerfile` builds one image containing the bundled extensions and runner. The runner still binds loopback only, so the example `compose.yaml` uses host networking (Linux, or Docker Desktop with host networking enabled) to make `http://127.0.0.1:4310` reachable from the host without exposing it on a LAN interface:

```bash
docker compose up -d --build
docker compose logs -f runner
```

The container stores runner state in the named volume `runner-data` mounted at `/data`. The image includes `git`/`ssh` for custom Git marketplaces. For one-off commands (build it first with `docker build -t chavanni-extensions:local .`; use `--network host` on Linux so the container can reach your loopback Chavanni, or set `CHAVANNI_URL=http://host.docker.internal:8765` with `--add-host=host.docker.internal:host-gateway` on Docker Desktop):

```bash
docker run --rm chavanni-extensions:local chavanni-extensions list
docker run --rm --network host -e CHAVANNI_URL=http://127.0.0.1:8765 -e CHAVANNI_TOKEN \
  -v "$PWD/statements:/statements" chavanni-extensions:local chavanni-push /statements/statement.pdf
```

For tool instances inside the runner container, mount the folder into the container and set the instance's working folder (or pass an absolute container path in **Run arguments**).

See [Marketplaces](marketplace.md) for the catalogue and plugin format.
