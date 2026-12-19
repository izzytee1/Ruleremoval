"""Pulls real mail over IMAP: every folder, full history, real parsing.

This is the piece that was completely missing before — mailboxes could be
registered and sent from, but nothing ever fetched incoming mail. The
blocking IMAP calls (list_and_fetch) are meant to run in a thread pool from
an async route; sync_mailbox is the async half that writes the results to
the database using the existing mail_sync upsert helpers.
"""

from __future__ import annotations

from email.parser import BytesHeaderParser

import imaplib
import re
import ssl
from datetime import datetime, timezone
from email import message_from_bytes
from email.header import decode_header, make_header
from email.utils import getaddresses

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from forge_backend.core.bounce_detection import parse_bounce
from forge_backend.models import Mailbox
from forge_backend.services.mail_sync import retain_company_snapshot, upsert_folder, upsert_message
from forge_backend.services.mailbox_access import is_company_mailbox

CONNECT_TIMEOUT_SECONDS = 20
SYNC_BATCH_SIZE = 100
HISTORY_PAGE_SIZE = 500

__all__ = ["MailFetchError", "parse_message", "list_and_fetch", "sync_mailbox"]


class MailFetchError(RuntimeError):
    pass


class MailMoveUncertain(MailFetchError):
    """A move was attempted but its outcome or destination UID is unknown."""
    pass


def move_message(host: str, port: int, username: str, password: str,
                 source: str, destination: str, remote_uid: str) -> str:
    """Move one IMAP UID, returning the destination UIDVALIDITY:UID.

    Never use COPY plus DELETE as a fallback: an ambiguous partial operation
    must be reconciled with the provider rather than automatically retried.
    """
    match = re.fullmatch(r'([1-9][0-9]{0,9}):([1-9][0-9]{0,9})', remote_uid)
    if not match or any(int(part) > 4294967295 for part in match.groups()):
        raise MailFetchError('This message has no current IMAP identity; sync it before moving')
    quote = lambda name: '"' + name.replace('\\', '\\\\').replace('"', '\\"') + '"'
    client = None
    attempted = False
    try:
        client = imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context(), timeout=CONNECT_TIMEOUT_SECONDS)
        client.login(username, password)
        capabilities = {item.decode('ascii', errors='ignore').upper() if isinstance(item, bytes) else str(item).upper()
                        for item in client.capabilities}
        if not {'MOVE', 'UIDPLUS'} <= capabilities:
            raise MailFetchError('This mailbox does not support safe IMAP MOVE with UIDPLUS')
        status, _ = client.select(quote(source), readonly=False)
        if status != 'OK' or _uid_validity(client) != match[1]:
            raise MailFetchError('Source folder changed; sync before moving')
        attempted = True
        status, _ = client.uid('MOVE', match[2], quote(destination))
        if status != 'OK':
            raise MailMoveUncertain('Move outcome is unknown; sync and check the mailbox before trying again')
        _, values = client.response('COPYUID')
        value = values[0] if values else None
        if isinstance(value, bytes):
            value = value.decode('ascii', errors='ignore')
        copyuid = re.fullmatch(r'([1-9][0-9]{0,9})\s+([1-9][0-9]{0,9})\s+([1-9][0-9]{0,9})', str(value or '').strip())
        if not copyuid or copyuid[2] != match[2] or any(int(part) > 4294967295 for part in copyuid.groups()):
            raise MailMoveUncertain('Move outcome is unknown; sync and check the mailbox before trying again')
        return f'{copyuid[1]}:{copyuid[3]}'
    except (OSError, imaplib.IMAP4.error) as exc:
        if attempted:
            raise MailMoveUncertain('Move outcome is unknown; sync and check the mailbox before trying again') from exc
        raise MailFetchError('Could not connect to the mailbox to move this message') from exc
    finally:
        if client is not None:
            try:
                client.logout()
            except Exception:
                pass


def set_message_seen(host: str, port: int, username: str, password: str,
                     folder: str, remote_uid: str, seen: bool) -> None:
    match = re.fullmatch(r'([1-9][0-9]{0,9}):([1-9][0-9]{0,9})', remote_uid)
    if not match or any(int(part) > 4294967295 for part in match.groups()):
        raise MailFetchError('This message has no current IMAP identity; sync it first')
    client = None
    attempted = False
    try:
        client = imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context(), timeout=CONNECT_TIMEOUT_SECONDS)
        client.login(username, password)
        quoted = '"' + folder.replace('\\', '\\\\').replace('"', '\\"') + '"'
        status, _ = client.select(quoted, readonly=False)
        if status != 'OK' or _uid_validity(client) != match[1]:
            raise MailFetchError('Source folder changed; sync before updating this message')
        attempted = True
        status, values = client.uid('STORE', match[2], '+FLAGS' if seen else '-FLAGS', r'(\Seen)')
        response = b' '.join(item for item in values or [] if isinstance(item, bytes))
        uid_match = re.search(rb'\bUID\s+(\d+)\b', response, re.I)
        flag_match = re.search(rb'\bFLAGS\s*\(([^)]*)\)', response, re.I)
        has_seen = bool(flag_match and re.search(rb'(?:^|\s)\\Seen(?:\s|$)', flag_match[1], re.I))
        if status != 'OK' or not uid_match or uid_match[1].decode('ascii') != match[2] or not flag_match or has_seen != seen:
            raise MailMoveUncertain('Update outcome is unknown; sync and check the mailbox')
    except (OSError, imaplib.IMAP4.error) as exc:
        if attempted:
            raise MailMoveUncertain('Update outcome is unknown; sync and check the mailbox') from exc
        raise MailFetchError('Could not connect to the mailbox to update this message') from exc
    finally:
        if client is not None:
            try: client.logout()
            except Exception: pass


def _decode_header_value(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except (UnicodeDecodeError, LookupError, ValueError):
        return value


def _addresses(value: str | None) -> list[dict]:
    if not value:
        return []
    return [{"name": name, "address": address} for name, address in getaddresses([value]) if address]


def _decode_body(payload: bytes, charset: str | None) -> str:
    try:
        return payload.decode(charset or "utf-8", errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def _extract_body(msg) -> tuple[str, str]:
    text, html = "", ""
    if msg.is_multipart():
        for part in msg.walk():
            if "attachment" in str(part.get("Content-Disposition") or ""):
                continue
            content_type = part.get_content_type()
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            decoded = _decode_body(payload, part.get_content_charset())
            if content_type == "text/plain" and not text:
                text = decoded
            elif content_type == "text/html" and not html:
                html = decoded
    else:
        payload = msg.get_payload(decode=True) or b""
        decoded = _decode_body(payload, msg.get_content_charset())
        if msg.get_content_type() == "text/html":
            html = decoded
        else:
            text = decoded
    return text, html


def _attachments(msg) -> list[dict]:
    if not msg.is_multipart():
        return []
    items = []
    for part in msg.walk():
        if "attachment" not in str(part.get("Content-Disposition") or ""):
            continue
        payload = part.get_payload(decode=True) or b""
        items.append({
            "filename": _decode_header_value(part.get_filename()) or "attachment",
            "content_type": part.get_content_type(),
            "size": len(payload),
        })
    return items


def parse_message(raw: bytes, remote_uid: str) -> dict:
    msg = message_from_bytes(raw)
    text, html = _extract_body(msg)
    senders = _addresses(msg.get("From"))
    date_header = msg.get("Date")
    # The structured delivery-status part (if any) isn't text/plain or
    # text/html, so _extract_body never sees it — parse it here, from the
    # raw bytes, while it's still available.
    bounce = parse_bounce(raw)
    return {
        "remote_uid": remote_uid,
        "message_id": msg.get("Message-ID"),
        "in_reply_to": msg.get("In-Reply-To"),
        "references": (msg.get("References") or "").split(),
        "sender": senders[0] if senders else {},
        "recipients": {"to": _addresses(msg.get("To")), "cc": _addresses(msg.get("Cc"))},
        "subject": _decode_header_value(msg.get("Subject")),
        "body_text": text,
        "body_html": html,
        "flags": [],
        "attachments": _attachments(msg),
        "sent_at": date_header,
        "received_at": date_header,
        "bounce": {"recipient": bounce.recipient, "permanent": bounce.permanent, "status": bounce.status} if bounce else None,
    }


PRIVATE_SCHEDULE_FOLDER = "Aurora-Private-Schedules"

_LIST_LINE = re.compile(r'^\((?P<flags>[^)]*)\)\s+(?:NIL|"(?:[^"\\]|\\.)*")\s+(?P<name>.+)$', re.IGNORECASE)


def _folder_name_from_list_line(line: bytes | str) -> str | None:
    # A delimiter may be NIL, a dot, a slash or another quoted character.
    text = line.decode(errors="replace") if isinstance(line, bytes) else str(line)
    match = _LIST_LINE.fullmatch(text.strip())
    if not match:
        return None
    name = match.group("name")
    if name.startswith('"') and name.endswith('"'):
        name = re.sub(r'\\(["\\])', r'\1', name[1:-1])
    return name or None


def _uid_validity(client) -> str:
    _, values = client.response("UIDVALIDITY")
    value = values[0] if values else None
    if isinstance(value, bytes) and value.isdigit() and 0 < int(value) <= 4294967295:
        return value.decode("ascii")
    raise MailFetchError("Mail folder did not provide a valid UIDVALIDITY")


def _confirm_uid_validity(client, validity: str) -> None:
    """A second read must not call response() again; imaplib pops that value.

    NOOP asks the server whether the selected folder's UIDVALIDITY changed.
    If the server does not repeat it, the snapshot keeps the value from SELECT.
    """
    noop = getattr(client, "noop", None)
    if noop is None:
        return
    try:
        noop()
    except (OSError, imaplib.IMAP4.error) as exc:
        raise MailFetchError("Mail synchronization failed") from exc
    latest = getattr(client, "untagged_responses", {}).get("UIDVALIDITY")
    if not latest:
        return
    value = latest[-1]
    if not (isinstance(value, bytes) and value.isdigit() and 0 < int(value) <= 4294967295):
        raise MailFetchError("Mail folder did not provide a valid UIDVALIDITY")
    if value.decode("ascii") != validity:
        raise MailFetchError("Mail folder UIDVALIDITY changed during sync")
    client.untagged_responses.pop("UIDVALIDITY", None)


def _fetch_folder_batches(
    host: str, port: int, username: str, password: str,
    *, max_per_folder: int | None = None,
    offset_per_folder: int = 0,
    unselectable: list[str] | None = None,
):
    """One UID snapshot per folder, streamed in bounded batches."""
    if (max_per_folder is not None and max_per_folder < 0) or offset_per_folder < 0:
        raise ValueError("Invalid mail history page")
    try:
        client = imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context(), timeout=CONNECT_TIMEOUT_SECONDS)
    except (OSError, imaplib.IMAP4.error) as exc:
        raise MailFetchError(f"Could not connect to {host}:{port}") from exc

    try:
        try:
            client.login(username, password)
        except (OSError, imaplib.IMAP4.error) as exc:
            raise MailFetchError("Email login was refused") from exc

        status, folder_lines = client.list()
        if status != "OK" or folder_lines is None:
            raise MailFetchError("Could not list mail folders")

        for line in folder_lines:
            if line is None or not str(line.decode(errors="replace") if isinstance(line, bytes) else line).strip():
                raise MailFetchError("Mail folder list was incomplete")
            name = _folder_name_from_list_line(line)
            if not name:
                raise MailFetchError("Mail folder list was incomplete")
            if name == PRIVATE_SCHEDULE_FOLDER:
                if unselectable is not None:
                    unselectable.append(name)
                continue
            match = _LIST_LINE.fullmatch(line.decode(errors="replace") if isinstance(line, bytes) else str(line))
            flags = match.group("flags").lower().split() if match else []
            if "\\noselect" in flags:
                if unselectable is not None:
                    unselectable.append(name)
                continue
            quoted_name = '"' + name.replace('\\', '\\\\').replace('"', '\\"') + '"'
            status, _select_info = client.select(quoted_name, readonly=True)
            if status != "OK":
                raise MailFetchError("Could not select mail folder")
            validity = _uid_validity(client)
            status, search_data = client.uid("SEARCH", None, "ALL")
            if status != "OK" or not search_data:
                raise MailFetchError("Could not search mail folder")
            raw_uids = search_data[0]
            # imaplib uses None when the server reports an empty SEARCH.
            all_uids = [] if raw_uids in (None, b"") else raw_uids.split()
            end = max(0, len(all_uids) - offset_per_folder)
            start = 0 if max_per_folder is None else max(0, end - max_per_folder)
            uids = all_uids[start:end]
            special_use = next((flag for flag in flags if flag in {"\\sent", "\\drafts", "\\trash", "\\junk", "\\archive", "\\all"}), None)
            for index in range(0, max(1, len(uids)), SYNC_BATCH_SIZE):
                _confirm_uid_validity(client, validity)
                batch = uids[index:index + SYNC_BATCH_SIZE]
                messages = []
                for uid in batch:
                    if not uid.isdigit():
                        raise MailFetchError("Invalid IMAP message UID")
                    status, fetch_data = client.uid("FETCH", uid, "(UID FLAGS BODY.PEEK[])")
                    if status != "OK":
                        raise MailFetchError("Could not fetch mail message")
                    # A UID that SEARCH returned but FETCH did not is an incomplete
                    # snapshot. Do not treat it as deleted.
                    raw = next((item[1] for item in fetch_data or [] if isinstance(item, tuple)
                                and len(item) == 2 and isinstance(item[1], bytes)), None)
                    if raw is None:
                        raise MailFetchError("Mail snapshot was incomplete")
                    # Some providers also surface the dedicated queue in All Mail.
                    schedule_headers = BytesHeaderParser().parsebytes(raw)
                    if (str(schedule_headers.get("X-Aurora-Schedule", "")) == "v1"
                            and schedule_headers.get("Subject") == "Aurora private schedule record"
                            and schedule_headers.get_content_type() == "application/json"
                            and re.fullmatch(r"[0-9a-f]{64}", str(schedule_headers.get("X-Aurora-Schedule-Signature", "")))):
                        continue
                    payload = parse_message(raw, f"{validity}:{uid.decode('ascii')}")
                    header = next((item[0] for item in fetch_data or [] if isinstance(item, tuple)
                                   and len(item) == 2 and isinstance(item[0], bytes)), b'')
                    message_flags = re.search(rb'\bFLAGS\s*\(([^)]*)\)', header, re.I)
                    if message_flags is None:
                        raise MailFetchError('Mail server did not return message flags')
                    payload['flags'] = [flag.decode('ascii', errors='replace') for flag in message_flags[1].split()]
                    messages.append(payload)
                yield {"folder": name, "uid_validity": validity, "special_use": special_use, "messages": messages}
    except (OSError, imaplib.IMAP4.error) as exc:
        raise MailFetchError("Mail synchronization failed") from exc
    finally:
        try:
            client.logout()
        except Exception:
            pass


def list_and_fetch(host: str, port: int, username: str, password: str, *,
                   max_per_folder: int | None = None, offset_per_folder: int = 0) -> list[dict]:
    """Read a requested history page without a date restriction."""
    folders = {}
    for batch in _fetch_folder_batches(host, port, username, password,
                                       max_per_folder=max_per_folder, offset_per_folder=offset_per_folder):
        name = batch["folder"]
        if name in folders:
            folders[name]["messages"].extend(batch["messages"])
        else:
            folders[name] = batch
    return list(folders.values())


async def sync_mailbox(db: AsyncSession, mailbox: Mailbox, password: str) -> dict:
    if not is_company_mailbox(mailbox.email_address):
        raise MailFetchError("Private mail is provider-backed and cannot be synchronized to Aurora")
    if mailbox.send_only:
        raise MailFetchError("Send-only mailboxes are not synchronized")
    locked = await db.scalar(select(Mailbox.id).where(Mailbox.id == mailbox.id).with_for_update())
    if locked is None:
        raise MailFetchError("Mailbox is no longer available")
    unselectable: list[str] = []
    batches = _fetch_folder_batches(mailbox.imap_host, mailbox.imap_port,
                                    mailbox.login_username or mailbox.email_address, password,
                                    unselectable=unselectable)
    imported = 0
    folders = set()
    present: dict[str, set[str]] = {}
    try:
        # A failed provider fetch must not commit an incomplete sync as success.
        async with db.begin_nested():
            while (folder_data := await run_in_threadpool(next, batches, None)) is not None:
                name = folder_data["folder"]
                folder = await upsert_folder(db, mailbox, name, folder_data.get("uid_validity"), folder_data.get("special_use"))
                folders.add(name)
                await db.flush()
                seen = present.setdefault(folder.id, set())
                for payload in folder_data["messages"]:
                    _row, created = await upsert_message(db, mailbox, folder, payload)
                    seen.add(str(payload["remote_uid"]))
                    if created:
                        imported += 1
                await db.flush()
            await retain_company_snapshot(db, mailbox, present, withheld_names=set(unselectable))
    finally:
        await run_in_threadpool(batches.close)
    mailbox.sync_state = "connected"
    mailbox.last_sync_at = datetime.now(timezone.utc)
    mailbox.last_sync_error = None
    return {"folders_synced": len(folders), "messages_imported": imported}
