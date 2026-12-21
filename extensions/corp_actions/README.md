# Rule-based corporate-action proposer

No AI and no paid feeds. It reads only held instruments (no quantities), stored bhavcopy prices and reconcile ratios, then:

- **Clean overnight price break with a new ISIN** → proposes a `SPLIT` change set with the exact ratio and ex-date.
- **Clean overnight price break with the same ISIN** → proposes a change set that asks the owner to choose **Split** or **Bonus**; ratios are adjusted per choice.
- **Reconcile ratio only** (statement 48 vs ledger 24) → publishes a dismissible holding **card** only, never a change set.

Every proposal includes evidence rows (the two bhavcopy prices). The core checks evidence word for word, refuses duplicates of actions already recorded, warns on hand-entered quantities, and applies or undoes the change as one unit.

## Setup (3 minutes)

1. In Chavanni **Settings → Connections**, add `chavanni-extension.toml` from this folder and approve the scopes.
2. Set `CHAVANNI_URL` and `CHAVANNI_TOKEN`.
3. In **Settings → Connections** set `auto_check_minutes` (0 = off by default) if this listener should also check automatically. Run once or listen for the **Check now** button:

```bash
uv run chavanni-corp-actions --once
uv run chavanni-corp-actions --listen
```

When using the optional runner, install the **Corporate actions** plugin, create a service instance for each Chavanni connection and start it; keep `auto_check_minutes` at 0 unless that instance should schedule its own checks. See [Runner docs](https://github.com/shantanugoel/chavanni/blob/main/docs/runner.md).

With **Trust: Review everything** (default), proposals wait in **Inbox → To review**; cards appear on the holding in Holdings and in `/api/extension-cards`. A running `--listen` process handles both scheduled checks (when enabled) and **Check now**; `--once` remains for cron.

## Docker

```bash
docker build -f extensions/corp_actions/Dockerfile -t chavanni-corp-actions .
docker run --rm --network host -e CHAVANNI_URL=http://127.0.0.1:8765 -e CHAVANNI_TOKEN \
  chavanni-corp-actions --listen
```

Use `--add-host=host.docker.internal:host-gateway` and `CHAVANNI_URL=http://host.docker.internal:8765` if you are not using Linux host networking.
