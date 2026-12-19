"""Connects incoming messages to leads, for both texts and email.

Before this, the phone engine could pull texts off a phone and the mail
sync could pull email into the database, but nothing ever looked at what
arrived: a lead could reply "yes, call me" and the CRM would never notice.

Both halves work the same way:

  store the message -> find the lead it came from -> let lead_identity
  update that lead's status -> tell the rep who owns the lead

The status change itself is not decided here. lead_identity.mark_inbound_response
already owns those rules (a reply moves a lead to Engaging; a stop word moves
it to Ignore and adds the number or address to the opt-out list), and this
module just makes sure it actually gets called.

Every message is marked processed once handled, so running the poll twice —
or restarting mid-run — never re-files the same reply.
"""

from __future__ import annotations

import asyncio
import logging
import re
from hashlib import sha256
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, update, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import IntegrityError

from forge_backend.core.crypto import decrypt_secret
from forge_backend.core.database import as_utc
from forge_backend.models import CallSession, Lead, Mailbox, MailFolder, MailMessage, PhoneCallLog, PhoneMessage, WaEngineState
from forge_backend.services.live_events import publish_missed_call, publish_text
from forge_backend.services.lead_identity import (
    mark_email_invalid,
    mark_inbound_response,
    normalize_phone, normalize_email,
    resolve_lead_by_contact,
)
from forge_backend.services.mail_fetch import MailFetchError, sync_mailbox
from forge_backend.services.mailbox_access import company_mailbox_scope
from forge_backend.services.mail_sync import mail_folder_kind, addresses
from forge_backend.services.notifications import notify
from forge_backend.services.phone_engine import PhoneEngineError, phone_request
from forge_backend.services.phone_history_identity import call_history_direction, call_history_key
from forge_backend.services.sending_policy import CALL_REQUEST_TIMEOUT, expire_call_request, observe_crm_call, reconcile_sms_sent
from forge_backend.services.wa_engine import WaEngineError, wa_request

log = logging.getLogger(__name__)

MESSAGE_FETCH_LIMIT = 250
MAIL_SYNC_TIMEOUT_SECONDS = 90.0
INBOUND_FOLDERS = {"inbox", "received"}
_MAILBOX_SYNC_LOCKS: dict[str, asyncio.Lock] = {}
_MAILBOX_SYNC_USERS: dict[str, int] = {}


def _mailbox_sync_lock(mailbox_id: str) -> asyncio.Lock:
    lock = _MAILBOX_SYNC_LOCKS.get(mailbox_id)
    if lock is None:
        lock = asyncio.Lock()
        _MAILBOX_SYNC_LOCKS[mailbox_id] = lock
    _MAILBOX_SYNC_USERS[mailbox_id] = _MAILBOX_SYNC_USERS.get(mailbox_id, 0) + 1
    return lock


def _release_mailbox_sync_lock(mailbox_id: str, lock: asyncio.Lock) -> None:
    remaining = _MAILBOX_SYNC_USERS.get(mailbox_id, 1) - 1
    if remaining > 0:
        _MAILBOX_SYNC_USERS[mailbox_id] = remaining
        return
    _MAILBOX_SYNC_USERS.pop(mailbox_id, None)
    current = _MAILBOX_SYNC_LOCKS.get(mailbox_id)
    if current is lock and not lock.locked():
        _MAILBOX_SYNC_LOCKS.pop(mailbox_id, None)

__all__ = [
    "store_phone_messages",
    "process_phone_messages",
    "sync_inbound_sms",
    "store_phone_calls",
    "process_phone_calls",
    "sync_inbound_calls",
    "process_mail_messages",
    "sync_inbound_email",
    "sync_inbound_whatsapp",
    "run_inbound_cycle",
]


def _value(row: dict, *names: str) -> Any:
    for name in names:
        if name in row and row[name] not in (None, ""):
            return row[name]
    return None


def _parse_engine_timestamp(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    # The engine hands back whatever the phone reported. ISO is the common
    # case; the MAP basic format (20260914T120000Z) is the other one.
    for parse in (
        lambda v: datetime.fromisoformat(v.replace("Z", "+00:00")),
        lambda v: datetime.strptime(v, "%Y%m%dT%H%M%S%z"),
        lambda v: datetime.strptime(v, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc),
        lambda v: datetime.strptime(v, "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc),
    ):
        try:
            parsed = parse(text)
        except (ValueError, TypeError):
            continue
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


async def _insert_history_row(db: AsyncSession, row, existing_query) -> bool:
    """A simultaneous bridge event/poll may import the same provider identity.

    Keep the other history rows and transaction intact if that identity won
    the race; unexpected integrity failures still propagate.
    """
    try:
        async with db.begin_nested():
            db.add(row)
            await db.flush()
    except IntegrityError:
        if await db.scalar(existing_query) is not None:
            return False
        raise
    return True


async def store_phone_messages(db: AsyncSession, messages: list[dict]) -> list[PhoneMessage]:
    """Save texts pulled off a phone, skipping any already stored."""
    stored = []
    for message in sorted(messages, key=lambda item: (str(_value(item, "deviceId", "DeviceId", "device_id") or ""), str(_value(item, "handle", "Handle") or ""))):
        handle = str(_value(message, "handle", "Handle") or "").strip()
        device_id = str(_value(message, "deviceId", "DeviceId", "device_id") or "").strip()
        if not handle or not device_id or handle.lower().startswith("local-sent-"):
            continue
        folder = str(_value(message, "folder", "Folder") or "Inbox")
        direction = "inbound" if folder.strip().lower() in INBOUND_FOLDERS else "outbound"
        counterparty = _value(message, "from", "From") if direction == "inbound" else _value(message, "to", "To")
        phone_number = normalize_phone(str(counterparty or "")) or str(counterparty or "").strip()
        if not phone_number:
            continue
        occurred_at = _parse_engine_timestamp(_value(message, "date", "Date"))
        sent_evidence_actor_id = None
        if folder.strip().lower() == "sent" and occurred_at and re.fullmatch(r"[0-9a-fA-F]{16}", handle):
            sent_evidence_actor_id = message.get("_authenticated_bridge_user")
            await reconcile_sms_sent(db, device_id=device_id, handle=handle, destination=phone_number,
                                     occurred_at=occurred_at, bridge_user_id=sent_evidence_actor_id)
        identity = select(PhoneMessage).where(
            PhoneMessage.device_id == device_id, PhoneMessage.remote_handle == handle)
        existing = await db.scalar(identity)
        lead = None
        if direction == "outbound" and (existing is None or existing.lead_id is None):
            lead = await resolve_lead_by_contact(db, "phone", phone_number)
        if existing is not None:
            if lead and existing.direction == "outbound":
                existing.lead_id = lead.id
            continue
        row = PhoneMessage(
            device_id=device_id, remote_handle=handle, folder=folder, direction=direction,
            phone_number=phone_number, body=str(_value(message, "body", "Body") or ""),
            occurred_at=occurred_at, sent_evidence_actor_id=sent_evidence_actor_id,
            lead_id=lead.id if lead else None,
        )
        if await _insert_history_row(db, row, identity):
            stored.append(row)
    return stored


# WhatsApp messages share phone_messages with texts (no migration runner
# exists to add a table) under this pseudo device id; the dock tells them
# apart by it. They're stamped processed on insert so the SMS reply pass,
# which only picks rows with no inbound_processed_at, never refiles them.
WA_DEVICE_ID = "whatsapp"


async def store_whatsapp_message(
    db: AsyncSession, *, wa_id: str | None, direction: str, phone_number: str, body: str,
    occurred_at: datetime | None = None, lead_id: str | None = None,
) -> tuple[PhoneMessage | None, bool]:
    moment = occurred_at or datetime.now(timezone.utc)
    if not isinstance(wa_id, str) or not wa_id.strip() or len(wa_id) > 256:
        raise WaEngineError("WhatsApp message identity unavailable")
    handle = wa_id
    identity = select(PhoneMessage).where(
        PhoneMessage.device_id == WA_DEVICE_ID, PhoneMessage.remote_handle == handle)
    existing = await db.scalar(identity)
    if existing is not None:
        return existing, False
    row = PhoneMessage(
        device_id=WA_DEVICE_ID, remote_handle=handle, folder="WhatsApp", direction=direction,
        phone_number=phone_number[:32], body=body or "", occurred_at=moment, lead_id=lead_id,
        inbound_processed_at=datetime.now(timezone.utc),
    )
    if await _insert_history_row(db, row, identity):
        return row, True
    return await db.scalar(identity), False


async def _file_against_lead(
    db: AsyncSession, *, contact_kind: str, contact: str, body: str, channel: str, mailbox_id: str | None = None,
) -> tuple[str | None, str | None, str | None]:
    """Find the lead, move its status, and say whose lead it is.

    Returns (lead_id, owner_user_id, new_status) — all None when no lead
    matches the number or address the message came from.
    """
    lead = await resolve_lead_by_contact(db, contact_kind, contact)
    if lead is None:
        return None, None, None
    # The lead's owner is the actor: an incoming reply is not any one rep's
    # action, and the owner is who the activity belongs to.
    status = await mark_inbound_response(db, lead, lead.owner_user_id, channel, body, mailbox_id=mailbox_id)
    return lead.id, lead.owner_user_id, status


async def store_phone_calls(db: AsyncSession, calls: list[dict]) -> list[PhoneCallLog]:
    """Import each handset-reported occurrence without replaying prior rows."""
    stored = []
    seen = set()
    for call in sorted(calls, key=lambda item: (str(_value(item, "deviceId", "DeviceId", "device_id") or ""), str(_value(item, "phone", "Phone") or ""), str(_value(item, "timestamp", "Timestamp") or ""), str(_value(item, "type", "Type") or ""), str(_value(item, "occurrence", "Occurrence") or ""))):
        device_id = str(_value(call, "deviceId", "DeviceId", "device_id") or "").strip()
        raw_phone = str(_value(call, "phone", "Phone") or "").strip()
        raw_timestamp = str(_value(call, "timestamp", "Timestamp") or "").strip()
        if not device_id or not raw_phone or not raw_timestamp:
            continue
        phone_number = normalize_phone(raw_phone) or raw_phone
        direction = call_history_direction(_value(call, "type", "Type"))
        occurrence = _value(call, "occurrence", "Occurrence")
        call_key = call_history_key(raw_phone, raw_timestamp, direction, occurrence)
        if call_key is None or (device_id, call_key) in seen:
            continue
        seen.add((device_id, call_key))
        identity = PhoneCallLog.call_key == call_key
        if occurrence in (None, 1):
            # Preserve earlier imports without counting the first call twice.
            # A legacy row is evidence for its recorded direction only.
            identity = or_(identity, (PhoneCallLog.call_key == f"{raw_phone}|{raw_timestamp}")
                           & (PhoneCallLog.direction == direction))
        identity_query = select(PhoneCallLog.id).where(PhoneCallLog.device_id == device_id, identity).limit(1)
        existing = await db.scalar(identity_query)
        if existing is not None:
            continue
        row = PhoneCallLog(
            device_id=device_id, call_key=call_key, direction=direction,
            phone_number=phone_number, remote_name=str(_value(call, "name", "Name") or ""),
            occurred_at=_parse_engine_timestamp(raw_timestamp),
        )
        if await _insert_history_row(db, row, identity_query):
            stored.append(row)
    return stored


async def process_phone_calls(db: AsyncSession, *, limit: int = MESSAGE_FETCH_LIMIT) -> dict:
    """Match stored calls to leads and notify the owning rep. Missed calls
    are the ones worth a nudge; outbound calls already have their own
    real-time flow through CallSession, and inbound-answered calls don't
    need a second notification beyond the missed-call case."""
    rows = (await db.scalars(
        select(PhoneCallLog)
        .where(PhoneCallLog.inbound_processed_at.is_(None))
        .order_by(PhoneCallLog.imported_at, PhoneCallLog.id)
        .limit(limit).with_for_update(skip_locked=True)
    )).all()
    matched = 0
    for row in rows:
        lead = await resolve_lead_by_contact(db, "phone", row.phone_number)
        row.lead_id = lead.id if lead else None
        row.inbound_processed_at = datetime.now(timezone.utc)
        publish_missed_call(row, lead)
        if lead and lead.owner_user_id:
            matched += 1
            if row.direction == "missed":
                label = row.remote_name or row.phone_number
                await notify(db, user_id=lead.owner_user_id, kind="missed_call", channel="call", lead_id=lead.id,
                             title=f"Missed call from {label}", body="",
                             metadata={"phone_number": row.phone_number})
    return {"processed": len(rows), "matched": matched}


def phone_history_rows(listing: dict, field: str) -> list[dict]:
    """Do not report an engine error as a successful empty history."""
    if listing.get("ok") is not True or not isinstance(listing.get(field), list):
        raise PhoneEngineError(str(listing.get("error") or f"Phone {field} history unavailable"))
    return [item for item in listing[field] if isinstance(item, dict)]


async def _pull_from_phone_bridges(fetch) -> tuple[list[dict], str | None]:
    """Run the fetch against each authenticated phone bridge."""
    from forge_backend.services.bridge_registry import phone_bridges

    routes = [
        {"user_id": relay.owner_user_id, "connection_id": relay.connection_id}
        for relay in phone_bridges.connected_relays()]
    if not routes:
        return [], "No phone bridge is connected for this organization"
    async def read(route):
        try:
            return await fetch(route)
        except PhoneEngineError as exc:
            return [], str(exc)

    # Distinct PCs have independent transports. Keep the device-level
    # refreshes serialized within each PC, but don't queue other PCs behind
    # an offline relay. Database imports still run in one transaction below.
    results = await asyncio.gather(*(read(route) for route in routes))
    items = []
    errors = []
    for rows, warning in results:
        items.extend(rows)
        if warning:
            errors.append(warning)
    return items, "; ".join(dict.fromkeys(errors)) if errors else None


async def _refresh_connected_phones_with_ids(
    route: dict, path: str, *, limit: int | None = None,
) -> tuple[list[str], str | None]:
    """Refresh each connected phone on this bridge and return the handsets that refreshed."""
    inventory = await phone_request("GET", "/devices", **route)
    rows = inventory.get("devices")
    if inventory.get("ok") is not True or not isinstance(rows, list):
        raise PhoneEngineError("Phone inventory is unavailable")
    device_ids = [device_id for row in rows if isinstance(row, dict)
                  and str(row.get("bluetoothConnectionStatus") or row.get("BluetoothConnectionStatus") or "").strip().lower() == "connected"
                  if isinstance(device_id := row.get("id") or row.get("Id"), str) and device_id]
    refreshed: list[str] = []
    failures = 0
    attempted = 0
    for device_id in dict.fromkeys(device_ids):
        attempted += 1
        query = {"device": "device:" + device_id}
        if limit is not None:
            query["limit"] = limit
        try:
            result = await phone_request("POST", path, None, query, **route)
            if result.get("ok") is True:
                refreshed.append(device_id)
            else:
                failures += 1
        except PhoneEngineError:
            failures += 1
    if not attempted:
        raise PhoneEngineError("No connected handset is available to refresh history")
    if failures == attempted:
        raise PhoneEngineError("Connected phones could not refresh their history")
    warning = "Some connected phones could not refresh their history" if failures else None
    return refreshed, warning


async def _refresh_connected_phones(route: dict, path: str, *, limit: int | None = None) -> str | None:
    """Refresh each connected phone on this bridge, not only its selection."""
    _, warning = await _refresh_connected_phones_with_ids(route, path, limit=limit)
    return warning


async def sync_inbound_calls(db: AsyncSession, *, limit: int = MESSAGE_FETCH_LIMIT) -> dict:
    """Pull call history off connected phones and expire unconfirmed requests."""
    moment = datetime.now(timezone.utc)
    # Calls made by the voice agent or a cascade may have no open browser tab.
    # Reuse the exact-evidence path from the browser, with a bounded batch.
    observational = (await db.scalars(select(CallSession).where(
        CallSession.native_dial_attempt_id.is_not(None),
        or_(CallSession.state == "active",
            (CallSession.state == "requested") & (CallSession.started_at >= moment - CALL_REQUEST_TIMEOUT)),
    ).order_by(CallSession.started_at.desc(), CallSession.id).limit(3))).all()
    for call in observational:
        await observe_crm_call(db, call)
    stale = (await db.scalars(select(CallSession).where(CallSession.state == "requested",
        CallSession.started_at <= moment - CALL_REQUEST_TIMEOUT).with_for_update(skip_locked=True))).all()
    for call in stale:
        expire_call_request(call, moment)
    async def fetch(route: dict) -> tuple[list[dict], str | None]:
        warning = await _refresh_connected_phones(route, "/refresh-calls")
        listing = await phone_request("GET", "/calls", **route)
        return phone_history_rows(listing, "calls"), warning

    calls, error = await _pull_from_phone_bridges(fetch)
    stored = await store_phone_calls(db, calls)
    result = await process_phone_calls(db, limit=limit)
    return {"ok": error is None, "stored": len(stored), **result, **({"error": error} if error else {})}


async def process_phone_messages(db: AsyncSession, *, limit: int = MESSAGE_FETCH_LIMIT) -> dict:
    """Match stored inbound texts to leads and update their status."""
    rows = (await db.scalars(
        select(PhoneMessage)
        .where(PhoneMessage.inbound_processed_at.is_(None), PhoneMessage.direction == "inbound")
        .order_by(PhoneMessage.imported_at, PhoneMessage.id)
        .limit(limit).with_for_update(skip_locked=True)
    )).all()
    matched = 0
    for row in rows:
        lead_id, owner_user_id, status = await _file_against_lead(
            db, contact_kind="phone", contact=row.phone_number, body=row.body, channel="sms")
        row.lead_id = lead_id
        row.inbound_processed_at = datetime.now(timezone.utc)
        publish_text(row, await db.get(Lead, lead_id) if lead_id else None)
        if lead_id and owner_user_id:
            matched += 1
            preview = row.body[:160]
            await notify(db, user_id=owner_user_id, kind="sms_reply", channel="sms", lead_id=lead_id,
                         title=f"Text reply from {row.phone_number}", body=preview,
                         metadata={"status": status, "phone_number": row.phone_number})
    return {"processed": len(rows), "matched": matched}


async def sync_inbound_sms(db: AsyncSession, *, limit: int = MESSAGE_FETCH_LIMIT) -> dict:
    """Pull texts per connected handset so one busy phone cannot crowd out others, then file against leads."""
    async def fetch(route: dict) -> tuple[list[dict], str | None]:
        refreshed_ids, warning = await _refresh_connected_phones_with_ids(route, "/refresh-inbox", limit=limit)
        rows: list[dict] = []
        list_errors: list[str] = []
        for device_id in refreshed_ids:
            query = {"limit": limit, "device": "device:" + device_id}
            try:
                listing = await phone_request("GET", "/messages", None, query, **route)
                handset_rows = phone_history_rows(listing, "messages")
            except PhoneEngineError as exc:
                list_errors.append(str(exc))
                continue
            for item in handset_rows:
                item_device = str(_value(item, "deviceId", "DeviceId", "device_id") or "").strip()
                if item_device and item_device != device_id:
                    continue
                stamped = {**item, "_authenticated_bridge_user": route.get("user_id")}
                if not item_device:
                    stamped["deviceId"] = device_id
                rows.append(stamped)
        if list_errors and len(list_errors) == len(refreshed_ids):
            raise PhoneEngineError("; ".join(dict.fromkeys(list_errors)))
        warnings = [w for w in (warning, *list_errors) if w]
        return rows, ("; ".join(dict.fromkeys(warnings)) if warnings else None)

    messages, error = await _pull_from_phone_bridges(fetch)
    stored = await store_phone_messages(db, messages)
    result = await process_phone_messages(db, limit=limit)
    return {"ok": error is None, "stored": len(stored), **result, **({"error": error} if error else {})}


async def link_mail_copies(db: AsyncSession, row: MailMessage) -> None:
    if row.message_id and row.lead_id:
        # Folder copies already marked processed inherit the association;
        # do not replay any business reply/bounce action.
        await db.execute(update(MailMessage).where(
            MailMessage.mailbox_id == row.mailbox_id,
            MailMessage.message_id == row.message_id,
            MailMessage.id != row.id,
            MailMessage.inbound_processed_at.is_not(None),
            MailMessage.lead_id.is_(None),
        ).values(lead_id=row.lead_id))


async def process_mail_messages(db: AsyncSession, *, limit: int = MESSAGE_FETCH_LIMIT) -> dict:
    """Match newly synced email to leads, update status, and flag hard bounces."""
    rows = (await db.execute(
        select(MailMessage, MailFolder, Mailbox.email_address)
        .join(MailFolder, MailFolder.id == MailMessage.folder_id)
        .join(Mailbox, Mailbox.id == MailMessage.mailbox_id)
        .where(MailMessage.inbound_processed_at.is_(None), company_mailbox_scope(),
               MailFolder.mailbox_id == MailMessage.mailbox_id)
        .order_by(MailMessage.imported_at, MailMessage.id)
        .limit(limit).with_for_update(of=MailMessage, skip_locked=True)
    )).all()
    matched, bounced = 0, 0
    for row, folder, mailbox_address in rows:
        senders = addresses(row.sender_json)
        sender = senders[0] if senders else ""
        # Drafts and outgoing mail are not inbound replies, even when a
        # subject/body contains an opt-out phrase. Attach sent history only
        # when its actual recipient addresses resolve to one lead.
        kind = mail_folder_kind(folder)
        if kind == "drafts" or row.remote_uid.startswith("local-draft-"):
            row.inbound_processed_at = datetime.now(timezone.utc)
            continue
        if kind == "sent" or (sender and normalize_email(sender) == normalize_email(mailbox_address)):
            lead_ids = set()
            for address in addresses(row.recipients_json):
                lead = await resolve_lead_by_contact(db, "email", normalize_email(address))
                if lead:
                    lead_ids.add(lead.id)
            if len(lead_ids) == 1:
                row.lead_id = next(iter(lead_ids))
            row.inbound_processed_at = datetime.now(timezone.utc)
            await link_mail_copies(db, row)
            continue
        lead_id, owner_user_id, status = (None, None, None)
        if sender:
            lead_id, owner_user_id, status = await _file_against_lead(
                db, contact_kind="email", contact=sender, body=row.body_text or "", channel="email", mailbox_id=row.mailbox_id)
        row.lead_id = lead_id

        # A bounce comes from the mail server (mailer-daemon, postmaster —
        # never the lead), so it never matches above; check it separately,
        # against the address the delivery report actually names.
        bounce = row.bounce_json or {}
        if bounce.get("permanent") and str(bounce.get("status") or "").strip() == "5.1.1":
            outcome = await mark_email_invalid(
                db, bounce.get("recipient"),
                f"Bounced: {bounce.get('status') or 'delivery failed'}",
            )
            if outcome:
                identity, bounced_lead = outcome
                row.lead_id = row.lead_id or identity.lead_id
                bounced += 1
                if bounced_lead and bounced_lead.owner_user_id:
                    await notify(
                        db, user_id=bounced_lead.owner_user_id, kind="email_invalid", channel="email",
                        lead_id=identity.lead_id, title=f"{identity.display_value} bounced",
                        body="This address failed permanently and was marked invalid.",
                        metadata={"status": bounce.get("status"), "identity_id": identity.id, "mailbox_id": row.mailbox_id},
                    )

        row.inbound_processed_at = datetime.now(timezone.utc)
        await link_mail_copies(db, row)
        if lead_id and owner_user_id:
            matched += 1
            await notify(db, user_id=owner_user_id, kind="email_reply", channel="email", lead_id=lead_id,
                         title=f"Email reply from {sender}", body=(row.subject or "")[:200],
                         metadata={"status": status, "sender": sender, "mailbox_id": row.mailbox_id})
    return {"processed": len(rows), "matched": matched, "bounced": bounced}


async def sync_inbound_email(db: AsyncSession, *, limit: int = MESSAGE_FETCH_LIMIT) -> dict:
    """Refresh every connected company mailbox with per-mailbox isolation, then file arrivals against leads."""
    mailboxes = (await db.scalars(
        select(Mailbox).where(
            Mailbox.enabled.is_(True),
            company_mailbox_scope(),
            Mailbox.send_only.is_(False),
            Mailbox.imap_host != "",
            Mailbox.password_encrypted != "",
        ).order_by(Mailbox.id)
    )).all()
    synced, failed, skipped = 0, 0, 0
    for mailbox in mailboxes:
        password = decrypt_secret(mailbox.password_encrypted)
        if not password:
            continue
        lock = _mailbox_sync_lock(mailbox.id)
        try:
            if lock.locked():
                skipped += 1
                continue
            async with lock:
                try:
                    async with db.begin_nested():
                        await asyncio.wait_for(
                            sync_mailbox(db, mailbox, password),
                            timeout=MAIL_SYNC_TIMEOUT_SECONDS,
                        )
                    if mailbox.sync_state == "error" or mailbox.last_sync_error:
                        mailbox.sync_state = "ok"
                        mailbox.last_sync_error = None
                    synced += 1
                except asyncio.CancelledError:
                    raise
                except asyncio.TimeoutError:
                    mailbox.sync_state = "error"
                    mailbox.last_sync_error = "Mailbox sync timed out"
                    failed += 1
                    log.warning("inbound mail sync timed out for mailbox %s", mailbox.id)
                except MailFetchError as exc:
                    mailbox.sync_state = "error"
                    mailbox.last_sync_error = str(exc)[:500]
                    failed += 1
                    log.warning("inbound mail sync failed for mailbox %s: %s", mailbox.id, exc)
                except Exception:
                    mailbox.sync_state = "error"
                    mailbox.last_sync_error = "Unexpected mailbox sync error"
                    failed += 1
                    log.warning("inbound mail sync hit an unexpected error for mailbox %s", mailbox.id, exc_info=True)
        finally:
            _release_mailbox_sync_lock(mailbox.id, lock)
    result = await process_mail_messages(db, limit=limit)
    summary = {"mailboxes_synced": synced, "mailboxes_failed": failed, **result}
    if skipped:
        summary["mailboxes_skipped"] = skipped
    return summary


async def sync_inbound_whatsapp(db: AsyncSession, *, actor_user_id: str | None = None) -> dict:
    """Pulls new WhatsApp messages from wa-engine and files each one against
    the lead that number belongs to, same as an inbound SMS reply -- and,
    same as SMS, tells the owning rep. Previously this only ran when a human
    hit POST /wa/refresh-inbound by hand and never notified anyone; this is
    now also called every inbound cycle, same as SMS/calls/email.

    The bridge supplies a verified phone alias or an empty sender for privacy
    LIDs. Unknown senders remain unmatched; never derive a phone from a LID."""
    from forge_backend.services.bridge_registry import wa_bridges

    routes = [
        (relay.owner_user_id, relay.connection_id) for relay in wa_bridges.connected_relays(user_id=actor_user_id)]
    if not routes:
        return {"ok": False, "error": "No WhatsApp bridge is connected for this organization", "received": 0, "matched": 0}
    received = matched = 0
    errors: list[str] = []
    for owner, connection_id in routes:
        try:
            got, hit = await _sync_whatsapp_bridge(db, owner, connection_id=connection_id)
        except WaEngineError as exc:
            errors.append(str(exc))
            continue
        received += got
        matched += hit
    return {"ok": not errors, "received": received, "matched": matched,
            **({"error": "; ".join(dict.fromkeys(errors))} if errors else {})}


async def _sync_whatsapp_bridge(db: AsyncSession, owner: str, *,
                                connection_id: str | None = None) -> tuple[int, int]:
    """Poll the selected live engine with a separate cursor per linked provider account."""
    route = {"user_id": owner, "connection_id": connection_id}
    identity = await wa_request("GET", "/provider-identity", **route)
    account = identity.get("account")
    if not isinstance(account, str) or not account.strip():
        raise WaEngineError("Linked provider identity unavailable")
    state_id = sha256(f"{owner}:{account}".encode()).hexdigest()[:36]
    actor_user_id = owner
    # Serialize polls of the same linked account, including its first poll.
    # The savepoint handles a concurrent first insertion without losing
    # unrelated provider history already imported in this transaction.
    state_query = select(WaEngineState).where(WaEngineState.id == state_id)
    state = await db.scalar(state_query.with_for_update())
    if state is None:
        initial = WaEngineState(id=state_id, last_polled_at=datetime(1970, 1, 1, tzinfo=timezone.utc))
        await _insert_history_row(db, initial, state_query)
        state = await db.scalar(state_query.with_for_update())
    since = as_utc(state.last_polled_at)
    # WhatsApp timestamps have millisecond precision. A later message may
    # share the previous cursor's timestamp; replay a short window and let
    # the stored message ID suppress already filed replies.
    since_ms = max(0, int(since.timestamp() * 1000) - 1000)
    result = await wa_request("GET", f"/messages?since={since_ms}", **route)
    messages = result.get("messages")
    if result.get("ok") is False or not isinstance(messages, list):
        raise WaEngineError("WhatsApp history unavailable")
    # Never invent IDs from timestamp/phone: two real messages can share
    # those values. Do not advance the account cursor past an invalid batch.
    if any(not isinstance(item, dict) or not isinstance(item.get("id"), str)
           or not item["id"].strip() or len(item["id"]) > 256
           or type(item.get("timestamp")) not in (int, float)
           or not 0 < item["timestamp"] <= datetime.now(timezone.utc).timestamp() * 1000 + 60000
           for item in messages):
        raise WaEngineError("WhatsApp history contains malformed message evidence")
    matched = received = 0
    latest = since
    for item in messages:
        sender = str(item.get("from") or "").strip()
        phone = normalize_phone(sender) if sender and "@" not in sender else None
        lead = await resolve_lead_by_contact(db, "phone", phone) if phone else None
        item_time = datetime.fromtimestamp(item.get("timestamp", 0) / 1000, tz=timezone.utc)
        # Dedup before mutating anything: wa-engine's `since` cursor isn't
        # guaranteed strictly exclusive, and a retry after a mid-cycle
        # failure re-fetches the same window. Storage-level dedup alone used
        # to run AFTER mark_inbound_response/notify already fired again for a
        # message seen on a prior pass.
        _row, is_new = await store_whatsapp_message(
            db, wa_id=item.get("id"), direction="inbound", phone_number=phone or "",
            body=item.get("text") or "", occurred_at=item_time, lead_id=lead.id if lead else None)
        received += int(is_new)
        if is_new and lead:
            # same rule as SMS/email: an incoming reply is the lead owner's
            # activity, not any particular rep's -- but an unassigned lead
            # has no owner, so the manual /wa/refresh-inbound endpoint passes
            # the calling Owner as a fallback actor (the background poller has
            # no caller to fall back to, same as the SMS/email pollers).
            status = await mark_inbound_response(db, lead, lead.owner_user_id or actor_user_id, "whatsapp", item.get("text"))
            matched += 1
            if lead.owner_user_id:
                preview = (item.get("text") or "")[:160]
                await notify(db, user_id=lead.owner_user_id, kind="whatsapp_reply", channel="whatsapp", lead_id=lead.id,
                             title=f"WhatsApp reply from {phone}", body=preview,
                             metadata={"status": status, "phone_number": phone})
        if item_time > latest:
            latest = item_time
    state.last_polled_at = latest
    return received, matched


async def run_inbound_cycle(db: AsyncSession) -> dict:
    """One pass of every channel, for the background poller.

    Each channel commits its own work and is isolated from the others: a
    mailbox erroring out (a concurrent-sync IntegrityError, a bad row) used
    to propagate past sync_inbound_email's own per-mailbox handling and abort
    the whole cycle before the caller's single end-of-cycle commit ever ran,
    silently rolling back whatever SMS/call/WhatsApp work that same cycle had
    already done. Now one channel failing only loses that channel's tick."""
    results: dict[str, dict] = {}
    for name, channel in (
        ("sms", sync_inbound_sms), ("calls", sync_inbound_calls),
        ("email", sync_inbound_email), ("whatsapp", sync_inbound_whatsapp),
    ):
        try:
            results[name] = await channel(db)
            await db.commit()
        except asyncio.CancelledError:
            raise
        except Exception:
            await db.rollback()
            log.warning("inbound cycle: %s channel failed", name, exc_info=True)
            results[name] = {"ok": False, "error": "channel failed, see logs"}
    return results
