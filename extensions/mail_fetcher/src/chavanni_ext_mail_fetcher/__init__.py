"""IMAP mail fetcher extension: deliver statement attachments to Chavanni once.

Mailbox credentials stay in this extension's environment (`CHAVANNI_IMAP_USER`,
`CHAVANNI_IMAP_PASSWORD`); only non-secret settings (server, folder, senders, lookback) live in
Chavanni's extension settings.
"""

from __future__ import annotations

import argparse
import email
import email.header
import hashlib
import imaplib
import os
import re
import ssl
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr, parsedate_to_datetime
from typing import Any, Callable

from chavanni_ext.client import (
    ChavanniClient,
    ChavanniError,
    auto_check_interval_seconds,
    run_action_loop,
)

ALLOWED_SUFFIXES = (".pdf", ".csv", ".xlsx", ".xls")
ATTACHMENT_HINT = re.compile(r"cams|kfin|cas|statement|tradebook|cdsl|nsdl|holding|transaction", re.I)


@dataclass(frozen=True, slots=True)
class Attachment:
    message_key: str
    message_id: str
    sender: str
    subject: str
    filename: str
    content: bytes
    message_number: bytes
    folder: str = ""
    uidvalidity: str = ""

    @property
    def retry_key(self) -> str:
        digest = hashlib.sha256(self.content).hexdigest()
        identity = hashlib.sha256(self.message_key.encode("utf-8")).hexdigest()
        return f"imap:{identity}:{digest}"


def _settings_values(client: ChavanniClient) -> dict[str, Any]:
    # Never fall back to empty settings: that would silently drop the owner's allowlist.
    return dict(client.settings().get("values") or {})


def _imap_connect(
    host: str, port: int, username: str, password: str
) -> imaplib.IMAP4_SSL:
    conn = imaplib.IMAP4_SSL(host, int(port), ssl_context=ssl.create_default_context())
    conn.login(username, password)
    return conn


def _sender_allowed(sender: str, allowed: list[str]) -> bool:
    if not allowed:
        return True
    address = parseaddr(sender)[1].strip().lower()
    if "@" not in address:
        return False
    domain = address.rsplit("@", 1)[1]
    for item in allowed:
        needle = str(item).strip().lower()
        if not needle:
            continue
        if "@" in needle:
            if address == needle:
                return True
        elif domain == needle or domain.endswith("." + needle):
            return True
    return False


def _message_text(msg: email.message.Message, name: str) -> str:
    raw = msg.get(name)
    if raw is None:
        return ""
    try:
        return str(email.header.make_header(email.header.decode_header(raw)))
    except Exception:  # noqa: BLE001
        return str(raw)


def _attachments_in_message(
    message_uid: bytes,
    raw_message: bytes,
    *,
    folder: str = "",
    uidvalidity: str = "",
) -> list[tuple[str, str, str, bytes, str]]:
    msg = BytesParser(policy=policy.default).parsebytes(raw_message)
    sender = _message_text(msg, "From")
    subject = _message_text(msg, "Subject")
    uid_text = message_uid.decode("ascii", errors="replace")
    message_id = _message_text(msg, "Message-ID").strip() or (
        f"uid:{folder}:{uidvalidity}:{uid_text}"
    )
    out: list[tuple[str, str, str, bytes, str]] = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        filename = part.get_filename()
        if not filename:
            continue
        filename = " ".join(str(filename).split())[:255]
        if not filename.lower().endswith(ALLOWED_SUFFIXES):
            continue
        payload = part.get_payload(decode=True) or b""
        if not payload:
            continue
        out.append((message_id, sender, subject, payload, filename))
    return out


def _uidvalidity(conn: imaplib.IMAP4_SSL) -> str:
    try:
        _typ, data = conn.response("UIDVALIDITY")
    except Exception:  # noqa: BLE001 - fallback identity still carries folder + UID
        return ""
    if not data or data[0] is None:
        return ""
    match = re.search(rb"(\d+)", data[0])
    return match.group(1).decode("ascii") if match else ""


def fetch_new_attachments(
    values: dict[str, Any],
    *,
    username: str,
    password: str,
    now: datetime | None = None,
    imap_factory: Callable[[str, int, str, str], imaplib.IMAP4_SSL] | None = None,
) -> tuple[list[Attachment], imaplib.IMAP4_SSL | None, list[bytes]]:
    """Search the configured folder and return attachments waiting to be delivered."""
    server = os.environ.get("CHAVANNI_IMAP_HOST") or str(values.get("server") or "")
    if not server:
        raise ValueError("Set the IMAP server in the extension settings or CHAVANNI_IMAP_HOST.")
    port = int(os.environ.get("CHAVANNI_IMAP_PORT") or values.get("port") or 993)
    folder = str(values.get("folder") or "INBOX").strip() or "INBOX"
    lookback = int(values.get("lookback_days") or 45)
    senders = [str(s) for s in (values.get("senders") or [])]
    today = (now or datetime.now(UTC)).date()
    since = (today - timedelta(days=max(1, lookback))).strftime("%d-%b-%Y")
    connect = imap_factory or _imap_connect
    conn = connect(server, port, username, password)
    try:
        status, _data = conn.select(
            f'"{folder}"', readonly=not bool(values.get("mark_seen"))
        )
        if status != "OK":
            raise ValueError(f"Could not open IMAP folder '{folder}'.")
        uidvalidity = _uidvalidity(conn)
        status, data = conn.uid("SEARCH", None, f"(SINCE {since})")
        if status != "OK":
            raise ValueError("IMAP search failed.")
        uids = [n for n in (data[0] or b"").split() if n]
        attachments: list[Attachment] = []
        for uid in uids:
            status, msg_data = conn.uid("FETCH", uid, "(BODY.PEEK[])")
            if status != "OK" or not msg_data:
                continue
            raw = next(
                (item[1] for item in msg_data if isinstance(item, tuple) and len(item) > 1),
                None,
            )
            if raw is None:
                continue
            for message_id, sender, _subject, payload, filename in _attachments_in_message(
                uid, raw, folder=folder, uidvalidity=uidvalidity
            ):
                if not _sender_allowed(sender, senders):
                    continue
                attachments.append(
                    Attachment(
                        message_key=message_id,
                        message_id=message_id,
                        sender=sender,
                        subject=_subject,
                        filename=filename,
                        content=payload,
                        message_number=uid,
                        folder=folder,
                        uidvalidity=uidvalidity,
                    )
                )
        return attachments, conn, uids
    except Exception:
        try:
            conn.logout()
        except Exception:  # noqa: BLE001
            pass
        raise


def run_once(
    client: ChavanniClient,
    *,
    imap_factory: Callable[[str, int, str, str], imaplib.IMAP4_SSL] | None = None,
    now: datetime | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Fetch once, submit each attachment with its stable retry key, never deliver twice."""
    values = _settings_values(client)
    username = os.environ.get("CHAVANNI_IMAP_USER", "")
    password = os.environ.get("CHAVANNI_IMAP_PASSWORD", "")
    if not username or not password:
        raise ValueError(
            "Set CHAVANNI_IMAP_USER and CHAVANNI_IMAP_PASSWORD in this extension's environment. "
            "The password stays in the extension, never in Chavanni."
        )
    attachments, conn, message_numbers = fetch_new_attachments(
        values, username=username, password=password, now=now, imap_factory=imap_factory
    )
    receipts: list[dict[str, Any]] = []
    errors: list[str] = []
    delivered_keys: set[str] = set()
    try:
        for idx, attachment in enumerate(attachments, start=1):
            if progress:
                progress(f"Delivering {idx}/{len(attachments)}: {attachment.filename}")
            try:
                receipt = client.submit_file(
                    attachment.filename,
                    content=attachment.content,
                    retry_key=attachment.retry_key,
                )
                receipts.append(receipt)
                delivered_keys.add(attachment.message_key)
                if receipt.get("status") == "failed":
                    errors.append(str(receipt.get("error") or receipt.get("detail") or "failed"))
            except ChavanniError as exc:
                errors.append(str(exc))
                # Leave the mail unmarked / retry next time; the retry key keeps it idempotent.
        mark_seen = bool(values.get("mark_seen"))
        if mark_seen and conn is not None and not errors:
            for uid in sorted(
                {a.message_number for a in attachments if a.message_key in delivered_keys}
            ):
                try:
                    conn.uid("STORE", uid, "+FLAGS", "(\\Seen)")
                except Exception:  # noqa: BLE001 - marking is optional
                    pass
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:  # noqa: BLE001
                pass
    return {
        "checked": len(message_numbers) if conn is not None else len({a.message_key for a in attachments}),
        "attachments": len(attachments),
        "receipts": receipts,
        "receipt_ids": [r["id"] for r in receipts if r.get("id")],
        "errors": errors,
    }


def _handler(invocation: dict[str, Any], task: ChavanniClient) -> dict[str, Any]:
    result = run_once(
        task,
        progress=lambda message: task.progress(str(invocation["invocation_id"]), message=message),
    )
    delivered = len(result["receipts"])
    summary = f"Delivered {delivered} attachment{'' if delivered == 1 else 's'}"
    if result["errors"]:
        summary += f" with {len(result['errors'])} error(s)"
    if result["errors"]:
        return {
            "status": "failed",
            "summary": summary,
            "receipt_ids": result["receipt_ids"],
            "error": "; ".join(result["errors"])[:1000],
        }
    return {"summary": summary, "receipt_ids": result["receipt_ids"]}


def _auto_interval_seconds(client: ChavanniClient) -> float | None:
    return auto_check_interval_seconds(_settings_values(client))


def _scheduled_check(client: ChavanniClient) -> dict[str, Any]:
    result = run_once(client)
    delivered = len(result["receipts"])
    summary = f"Delivered {delivered} attachment{'' if delivered == 1 else 's'}"
    if result["errors"]:
        summary += f" with {len(result['errors'])} error(s)"
    return {"summary": summary, "receipt_ids": result["receipt_ids"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="chavanni-mail",
        description="Deliver statement attachments from an IMAP folder to Chavanni.",
    )
    parser.add_argument("--url", default=os.environ.get("CHAVANNI_URL", ""))
    parser.add_argument("--token", default=os.environ.get("CHAVANNI_TOKEN", ""))
    parser.add_argument(
        "--extension-id", default=os.environ.get("CHAVANNI_EXTENSION_ID", "mail-fetcher")
    )
    parser.add_argument(
        "--version", default=os.environ.get("CHAVANNI_EXTENSION_VERSION", "0.1.0")
    )
    parser.add_argument("--once", action="store_true", help="Check now, then exit")
    parser.add_argument(
        "--listen", action="store_true", help="Long-poll for the Check now action (default)"
    )
    parser.add_argument("--wait", type=float, default=30.0)
    args = parser.parse_args(argv)
    if not args.url or not args.token:
        print("Set CHAVANNI_URL and CHAVANNI_TOKEN first.", file=sys.stderr)
        return 1
    client = ChavanniClient(
        args.url, args.token, extension_id=args.extension_id, version=args.version
    )
    try:
        if args.once:
            result = run_once(client)
            print(
                f"Checked {result['checked']} message(s), delivered {len(result['receipts'])} "
                f"attachment(s)."
            )
            for receipt in result["receipts"]:
                print(f"  {receipt['id']}: {receipt['status']} — {receipt.get('detail', '')}")
            for error in result["errors"]:
                print(f"  error: {error}", file=sys.stderr)
            return 0 if not result["errors"] else 1
        run_action_loop(
            client,
            _handler,
            wait=args.wait,
            log=lambda m: print(m, flush=True),
            scheduled=lambda: _scheduled_check(client),
            interval_seconds=lambda: _auto_interval_seconds(client),
        )
        return 0
    except KeyboardInterrupt:
        return 0
    except (ChavanniError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
