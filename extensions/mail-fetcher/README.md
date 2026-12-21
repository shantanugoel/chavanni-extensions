# Mail fetcher

Reads one IMAP folder (Gmail labels are IMAP folders) and delivers statement attachments (PDF, CSV, XLSX, XLS) to Chavanni. It never deletes mail, and only marks mail seen when you turn that setting on.

## Setup (3 minutes)

1. Create an app password with your mail provider (for Gmail: Account → Security → App passwords).
2. In Chavanni **Settings → Connections**, add `chavanni-extension.toml` from this folder.
3. In the extension settings set `server`, `folder` (for example `[Gmail]/All Mail` or a label), optional `senders`, `lookback_days`, `mark_seen` and `auto_check_minutes` (0 = off by default). `CHAVANNI_IMAP_HOST` and `CHAVANNI_IMAP_PORT` in the environment override the `server` and `port` settings when set (the runner exposes them as plugin env fields).
4. Keep the mailbox credentials in this extension's environment, never in Chavanni (`CHAVANNI_IMAP_USER` and `CHAVANNI_IMAP_PASSWORD` are environment-only):

```bash
export CHAVANNI_URL="http://localhost:8765"
export CHAVANNI_TOKEN="chv_..."
export CHAVANNI_IMAP_USER="you@example.com"
export CHAVANNI_IMAP_PASSWORD="your-app-password"
uv run chavanni-mail --listen
```

While it runs it polls for the **Check now** button in Connections; clicking it checks the folder immediately. If `auto_check_minutes` is above 0, the same process also runs scheduled checks at that interval; enabling or changing the value later takes effect without a restart. Run `uv run chavanni-mail --once` from cron instead if you do not want a long-running process.

When using the optional runner, install the **Mail fetcher** plugin, create a service instance with the IMAP variables above and start it; logs and automatic restarts are managed there. See [Runner docs](https://github.com/shantanugoel/chavanni/blob/main/docs/runner.md).

The retry key hashes the message ID (or the folder + UIDVALIDITY + UID when a mail has no Message-ID) plus the attachment hash. UID search/fetch/store is used so mail is matched safely even if the mailbox renumbers, and re-running after a partial failure returns the same receipts for already-delivered attachments and delivers the rest. With **Auto-apply clean files** enabled on this extension in Connections, clean CAS/statement attachments commit without a click; locked, conflicting or unknown files wait in **Inbox → To review**.

## Docker

```bash
docker build -t chavanni-extensions .
docker run --rm --network host -e CHAVANNI_URL=http://127.0.0.1:8765 -e CHAVANNI_TOKEN \
  -e CHAVANNI_IMAP_HOST=imap.gmail.com -e CHAVANNI_IMAP_USER=you@example.com \
  -e CHAVANNI_IMAP_PASSWORD=app-password chavanni-extensions chavanni-mail --listen
```

Use `--add-host=host.docker.internal:host-gateway` and `CHAVANNI_URL=http://host.docker.internal:8765` if you are not using Linux host networking.
