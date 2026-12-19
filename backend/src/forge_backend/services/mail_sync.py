from __future__ import annotations

from html import escape
from html.parser import HTMLParser
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.models import MailFolder, MailMessage, Mailbox
from forge_backend.services.mailbox_access import is_company_mailbox


def require_company_storage(mailbox: Mailbox) -> None:
    if not is_company_mailbox(mailbox.email_address):
        raise ValueError("Private mail cannot be stored in Aurora")


def addresses(value: Any) -> list[str]:
    """Return only actual address fields; never confuse display names with addresses."""
    if isinstance(value, str):
        return [value.strip()] if value.strip() and "@" in value else []
    if isinstance(value, dict):
        for key in ("address", "email", "value"):
            if key in value:
                return addresses(value[key])
        return list(dict.fromkeys(address for key in ("to", "cc", "bcc") for address in addresses(value.get(key))))
    if isinstance(value, list):
        return list(dict.fromkeys(address for item in value for address in addresses(item)))
    return []


def mail_folder_kind(folder: MailFolder | None, *, unknown: str = "other") -> str:
    """Canonical provider/local folder classification for storage, replies and UI."""
    if folder is None:
        return unknown
    aliases = {
        "inbox": "inbox", "sent": "sent", "sent items": "sent", "sent mail": "sent",
        "drafts": "drafts", "junk": "spam", "spam": "spam", "junk email": "spam",
        "junk e-mail": "spam", "trash": "trash", "deleted": "trash", "deleted items": "trash",
        "deleted messages": "trash", "bin": "trash", "archive": "archive", "all": "archive",
    }
    for value in (folder.special_use, folder.display_name, folder.remote_name):
        key = (value or "").strip().lower().lstrip("\\")
        for prefix in ("[gmail]/", "[google mail]/"):
            if key.startswith(prefix):
                key = key[len(prefix):]
        if key in aliases:
            return aliases[key]
    return unknown

# Incoming mail must not cause network requests. Reconstruct an inert subset
# rather than trying to remove selected dangerous attributes from arbitrary HTML.
class _SafeMailHTML(HTMLParser):
    _allowed = frozenset({
        "div", "span", "p", "br", "hr", "b", "strong", "i", "em", "u",
        "s", "del", "sub", "sup", "blockquote", "pre", "code", "ul", "ol",
        "li", "table", "thead", "tbody", "tfoot", "tr", "td", "th",
        "h1", "h2", "h3", "h4", "h5", "h6",
    })
    _void = frozenset({"br", "hr"})
    _discard_content = frozenset({"script", "style", "iframe", "object", "svg", "math", "template", "head", "title", "noscript"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.open_tags: list[str] = []
        self.discard: list[str] = []
        self.blocked = 0

    def handle_starttag(self, tag, attrs):
        if self.discard:
            if tag in self._discard_content:
                self.discard.append(tag)
            return
        if tag in self._discard_content:
            self.discard.append(tag)
            return
        if tag == "img":
            self.blocked += 1
            self.parts.append('<span data-forge-remote-image-blocked="true">Remote image blocked</span>')
            return
        if tag not in self._allowed:
            return  # including links: preserve their text, not active URLs
        # No sender-supplied attributes, CSS, resource URLs or event handlers.
        self.parts.append(f"<{tag}>")
        if tag not in self._void:
            self.open_tags.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.discard:
            if self.discard[-1] == tag:
                self.discard.pop()
            return
        if tag in self.open_tags:
            while self.open_tags:
                current = self.open_tags.pop()
                self.parts.append(f"</{current}>")
                if current == tag:
                    break

    def handle_data(self, data):
        if not self.discard:
            self.parts.append(escape(data, quote=False))

    def result(self) -> tuple[str, int]:
        self.parts.extend(f"</{tag}>" for tag in reversed(self.open_tags))
        self.open_tags.clear()
        return "".join(self.parts), self.blocked


def sanitize_incoming_html(value: str | None) -> tuple[str, int]:
    parser = _SafeMailHTML()
    try:
        parser.feed(str(value or ""))
        parser.close()
        return parser.result()
    except (ValueError, AssertionError):
        # Fail closed; the separately stored plain-text body remains available.
        return "", 0


def parse_mail_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        result = parsedate_to_datetime(value)
        return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        try:
            result = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result.astimezone(timezone.utc)
        except (AttributeError, TypeError, ValueError, OverflowError):
            return None


async def upsert_folder(
    db: AsyncSession,
    mailbox: Mailbox,
    remote_name: str,
    uid_validity: str | None,
    special_use: str | None = None,
) -> MailFolder:
    require_company_storage(mailbox)
    row = await db.scalar(
        select(MailFolder).where(
            MailFolder.mailbox_id == mailbox.id,
            MailFolder.remote_name == remote_name,
        )
    )
    if row is None:
        row = MailFolder(
            mailbox_id=mailbox.id,
            remote_name=remote_name,
            display_name=remote_name.rsplit("/", 1)[-1],
            uid_validity=uid_validity,
            special_use=special_use,
        )
        db.add(row)
    else:
        row.uid_validity = uid_validity
        row.special_use = special_use
    return row


async def upsert_message(
    db: AsyncSession,
    mailbox: Mailbox,
    folder: MailFolder,
    payload: dict,
) -> tuple[MailMessage, bool]:
    require_company_storage(mailbox)
    remote_uid = str(payload["remote_uid"])
    row = await db.scalar(
        select(MailMessage).where(
            MailMessage.folder_id == folder.id,
            MailMessage.remote_uid == remote_uid,
        )
    )
    message_id = payload.get("message_id")
    prior_copy = None
    if row is None and message_id:
        new_validity, new_sep, _new_uid = remote_uid.partition(":")
        # Only a validity-prefixed UID can be a renumber of an older generation.
        # Bare UIDs, including copies stored in another folder, stay independent.
        if new_sep and new_validity.isdigit():
            same_folder = (await db.scalars(select(MailMessage).where(
                MailMessage.folder_id == folder.id,
                MailMessage.message_id == message_id,
            ))).all()
            rebound = [item for item in same_folder if not _local_draft_uid(item.remote_uid)]
            # Rebind the one matching message only when its validity prefix
            # changed, so two copies in the same generation are not collapsed.
            if len(rebound) == 1:
                old_validity, old_sep, _old_uid = str(rebound[0].remote_uid).partition(":")
                if old_sep and old_validity.isdigit() and old_validity != new_validity:
                    row = rebound[0]
                    row.remote_uid = remote_uid
    if row is None and message_id:
        # A Message-ID can exist in more than one IMAP folder at once. Moving
        # the existing row loses the original folder's copy and makes it jump
        # between folders on every sync. Keep each folder/UID independently.
        prior_copy = await db.scalar(
            select(MailMessage).where(
                MailMessage.mailbox_id == mailbox.id,
                MailMessage.message_id == message_id,
            )
        )
    created = row is None
    if created:
        row = MailMessage(
            mailbox_id=mailbox.id,
            folder_id=folder.id,
            remote_uid=remote_uid,
        )
        if prior_copy is not None:
            # The first copy owns inbound reply/bounce processing, even if it
            # has not been processed yet. Never process the same mail twice.
            row.inbound_processed_at = datetime.now(timezone.utc)
            row.lead_id = prior_copy.lead_id
        db.add(row)

    sanitized_html, blocked = sanitize_incoming_html(payload.get("body_html"))
    row.message_id = payload.get("message_id")
    row.in_reply_to = payload.get("in_reply_to")
    row.references_json = payload.get("references", [])
    row.sender_json = payload.get("sender", {})
    row.recipients_json = payload.get("recipients", {})
    row.subject = payload.get("subject", "")
    row.body_text = payload.get("body_text", "")
    row.body_html = sanitized_html
    row.tracking_pixels_blocked = blocked
    row.flags_json = payload.get("flags", [])
    row.attachments_json = payload.get("attachments", [])
    row.sent_at = parse_mail_timestamp(payload.get("sent_at"))
    row.received_at = parse_mail_timestamp(payload.get("received_at"))
    row.bounce_json = payload.get("bounce")
    return row, created


LOCAL_DRAFT_UID_PREFIX = "local-draft-"
LOCAL_DRAFT_FOLDER_PREFIX = "local-drafts-"
SNAPSHOT_DELETE_CHUNK = 500


def _local_draft_uid(remote_uid: str) -> bool:
    return str(remote_uid or "").startswith(LOCAL_DRAFT_UID_PREFIX)


def _local_draft_folder(folder: MailFolder) -> bool:
    return str(folder.remote_name or "").startswith(LOCAL_DRAFT_FOLDER_PREFIX)


def _uid_validity_prefix(remote_uid: str) -> str | None:
    validity, sep, _uid = str(remote_uid or "").partition(":")
    if not sep or not validity.isdigit():
        return None
    return validity


async def retain_company_snapshot(
    db: AsyncSession,
    mailbox: Mailbox,
    present: dict[str, set[str]],
    withheld_names: set[str] | None = None,
) -> None:
    """Drop provider mail a completed snapshot no longer lists.

    CRM-only drafts (`local-draft-*` rows and `local-drafts-*` folders) stay,
    including when they live in a provider folder. Folders that were listed but
    not read, such as \\Noselect, are left untouched. Deletes are chunked so a
    large mailbox never becomes one unbounded NOT IN list. A failed fetch must
    roll back the surrounding savepoint instead of calling this.
    """
    require_company_storage(mailbox)
    withheld = withheld_names or set()
    folders = (await db.scalars(select(MailFolder).where(MailFolder.mailbox_id == mailbox.id))).all()
    for folder in folders:
        if _local_draft_folder(folder) or folder.remote_name in withheld:
            continue
        uids = present.get(folder.id)
        rows = (await db.execute(
            select(MailMessage.id, MailMessage.remote_uid).where(MailMessage.folder_id == folder.id)
        )).all()
        kept_local = False
        stale_ids = []
        for message_id, remote_uid in rows:
            if _local_draft_uid(remote_uid):
                kept_local = True
                continue
            # A new UIDVALIDITY generation invalidates old UIDs. Rows that were
            # not uniquely rebound still hold CRM state the new snapshot cannot
            # prove is gone, so they stay. Same-generation absence is a real delete.
            prefix = _uid_validity_prefix(remote_uid)
            if (uids is not None and prefix is not None and folder.uid_validity
                    and prefix != str(folder.uid_validity)):
                continue
            if uids is not None and remote_uid in uids:
                continue
            stale_ids.append(message_id)
        for offset in range(0, len(stale_ids), SNAPSHOT_DELETE_CHUNK):
            chunk = stale_ids[offset:offset + SNAPSHOT_DELETE_CHUNK]
            await db.execute(delete(MailMessage).where(MailMessage.id.in_(chunk)))
        if uids is None and not kept_local:
            await db.flush()
            await db.delete(folder)
