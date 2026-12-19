"""Validate work-mail Sent-folder evidence without contacting or resending to a provider."""
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.core.database import as_utc
from forge_backend.models import Mailbox, MailFolder, MailMessage, User
from forge_backend.services.lead_identity import normalize_email
from forge_backend.services.mailbox_access import is_company_mailbox, mailbox_accessible


async def require_provider_sent_evidence(
    db: AsyncSession, user: User, *, mailbox_id: str, message_id: str, recipient_address: str,
    reserved_at: datetime | None, envelope_addresses: set[str] | None = None,
) -> datetime:
    mailbox = await db.get(Mailbox, mailbox_id)
    if not mailbox or not is_company_mailbox(mailbox.email_address) or not await mailbox_accessible(db, user, mailbox):
        raise HTTPException(409, "The original work mailbox is unavailable for reconciliation")
    records = (await db.execute(select(MailMessage.sent_at, MailMessage.sender_json, MailMessage.recipients_json)
        .join(MailFolder, MailFolder.id == MailMessage.folder_id)
        .where(MailMessage.mailbox_id == mailbox_id, MailFolder.mailbox_id == mailbox_id,
               func.lower(MailFolder.special_use) == "\\sent", MailMessage.message_id == message_id)
        .limit(2))).all()
    if len(records) != 1:
        raise HTTPException(409, "A unique provider Sent-folder record is required; outcome remains unknown")
    sent_at, sender, addresses = records[0]
    sender_address = sender.get("address") if isinstance(sender, dict) else None
    addresses = addresses if isinstance(addresses, dict) else {}
    visible = {normalize_email(entry["address"])
               for kind in ("to", "cc")
               for entry in (addresses.get(kind) if isinstance(addresses.get(kind), list) else [])
               if isinstance(entry, dict) and isinstance(entry.get("address"), str)}
    # BCC stays off the provider headers. A recipient is identified when the Sent
    # copy shows a visible envelope member and this address was on that same
    # accepted SMTP envelope. Header text alone is never the BCC proof.
    envelope = {normalize_email(address) for address in (envelope_addresses or set()) if address}
    recipient_key = normalize_email(recipient_address)
    identified = recipient_key in visible or (recipient_key in envelope and bool(visible & envelope))
    if (sent_at is None or reserved_at is None
            or as_utc(sent_at) < as_utc(reserved_at) - timedelta(minutes=2)
            or as_utc(sent_at) > datetime.now(timezone.utc) + timedelta(minutes=2)
            or not isinstance(sender_address, str)
            or normalize_email(sender_address) != normalize_email(mailbox.email_address)
            or not identified):
        raise HTTPException(409, "Sent-folder evidence does not identify this recipient; outcome remains unknown")
    return sent_at
