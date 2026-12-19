"""Display-only Aurora bridge history for an already authorized CRM lead."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from hashlib import sha256
import re
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.models import Lead, LeadContactIdentity, PhoneCallLog, PhoneMessage, User
from forge_backend.services.inbound_sync import INBOUND_FOLDERS, _parse_engine_timestamp
from forge_backend.services.lead_identity import normalize_phone
from forge_backend.services.phone_engine import PhoneEngineError, phone_request

_CHANNELS = {"messages": "/messages", "calls": "/calls"}
_OUTBOUND_FOLDERS = {"sent", "sent items", "sentitems"}
_CACHE_TIMEOUT = 3.0
_UI_LIMIT = 500


def _normalized_number(value: object) -> str:
    if not isinstance(value, str):
        return ""
    raw = value.strip()
    if raw[:4].lower() == "tel:":
        raw = raw[4:]
    if not re.fullmatch(r"\+?[0-9(). \-]+", raw):
        return ""
    result = normalize_phone(raw)
    return result if 10 <= len(result.lstrip("+")) <= 15 else ""


def _timestamp(value: object) -> str:
    parsed = _parse_engine_timestamp(value)
    if parsed is None and isinstance(value, str):
        for pattern in ("%m/%d/%Y %I:%M:%S %p", "%m/%d/%Y %I:%M %p"):
            try:
                parsed = datetime.strptime(value, pattern).replace(tzinfo=timezone.utc)
                break
            except ValueError:
                continue
    return parsed.astimezone(timezone.utc).isoformat() if parsed is not None else ""


def _row_id(kind: str, device_id: str, key: str) -> str:
    key_hash = sha256(f"{device_id}\x00{key}".encode("utf-8")).hexdigest()[:32]
    return f"cached-{kind}:{key_hash}"


async def _lead_numbers(db: AsyncSession, lead: Lead) -> set[str]:
    # Start with the tenant's indexed, normalized identity table and refuse a
    # number if more than one lead owns it in this tenant.
    kind = LeadContactIdentity.kind
    value = LeadContactIdentity.normalized_value
    own = select(value).where(kind == "phone", LeadContactIdentity.lead_id == lead.id)
    rows = await db.scalars(
        select(value).where(kind == "phone", value.in_(own)).group_by(value)
        .having(func.count(func.distinct(LeadContactIdentity.lead_id)) == 1)
    )
    return {value for number in rows if (value := _normalized_number(number))}


def _map_cached(
    kind: Literal["messages", "calls"], lead_id: str, device_id: str, numbers: set[str],
    rows: list, stored: list[PhoneMessage] | list[PhoneCallLog],
) -> list[dict]:
    existing_keys: set[str] = set()
    fingerprints: set[tuple] = set()
    for row in stored:
        if row.device_id != device_id:
            continue
        phone = _normalized_number(row.phone_number)
        if kind == "messages":
            existing_keys.add(row.remote_handle)
            fingerprints.add((phone, row.direction, _timestamp(row.occurred_at), row.body))
        else:
            existing_keys.add(row.call_key)
            fingerprints.add((phone, row.direction, _timestamp(row.occurred_at)))
    matched = []
    for row in rows:
        if not isinstance(row, dict) or row.get("deviceId") != device_id:
            continue
        if kind == "messages":
            folder = str(row.get("folder") or "").strip()
            if folder.lower() in INBOUND_FOLDERS:
                direction, counterparty = "inbound", row.get("from")
            elif folder.lower() in _OUTBOUND_FOLDERS:
                direction, counterparty = "outbound", row.get("to")
            else:
                continue
            phone = _normalized_number(counterparty)
            timestamp = _timestamp(row.get("date"))
            key, body = row.get("handle"), row.get("body")
            if not isinstance(key, str) or not isinstance(body, str):
                continue
            fingerprint = (phone, direction, timestamp, body)
            item = {"channel": "sms", "body": body, "createdAt": timestamp, "status": folder}
        else:
            direction = {"incoming": "inbound", "outgoing": "outbound", "missed": "missed"}.get(str(row.get("type") or "").lower(), "unknown")
            raw = row.get("phone")
            phone = _normalized_number(raw)
            timestamp = _timestamp(row.get("timestamp"))
            key = f"{raw}|{row.get('timestamp')}"
            fingerprint = (phone, direction, timestamp)
            # A phonebook's private nickname isn't needed by the lead pane.
            item = {"startedAt": timestamp, "status": direction}
        if not key or key in existing_keys or fingerprint in fingerprints or phone not in numbers or not timestamp:
            continue
        existing_keys.add(key)
        fingerprints.add(fingerprint)
        matched.append({"id": _row_id(kind, device_id, key), "leadId": lead_id, "phone": phone, "direction": direction, **item})
    return matched


async def cached_selected_lead_history(
    db: AsyncSession, user: User, lead: Lead, selected_phone_id: str | None,
    kind: Literal["messages", "calls"], stored: list[PhoneMessage] | list[PhoneCallLog],
) -> list[dict]:
    if not selected_phone_id:
        return []
    from forge_backend.services.lead_access import lead_accessible
    if not await lead_accessible(db, user, lead):
        return []
    numbers = await _lead_numbers(db, lead)
    if not numbers:
        return []
    try:
        async with asyncio.timeout(_CACHE_TIMEOUT):
            from forge_backend.services.campaign_engine import get_phone_devices, sender_devices
            device = next((row for row in sender_devices(await get_phone_devices(), user.id)
                           if row["id"] == selected_phone_id), None)
            if device is None:
                return []
            # Name the selected handset on the bridge read. An unqualified
            # listing returns the whole-PC cache, so a busy second phone can
            # crowd the selected handset out of the UI limit.
            query = {"device": "device:" + selected_phone_id}
            if kind == "messages":
                query["limit"] = _UI_LIMIT
            listing = await phone_request("GET", _CHANNELS[kind], query=query, user_id=user.id,
                connection_id=device.get("bridge_connection_id"))
    except (PhoneEngineError, TimeoutError, UnicodeError):
        return []
    rows = listing.get(kind)
    if listing.get("ok") is not True or not isinstance(rows, list):
        return []
    listed_device = listing.get("deviceId")
    if listed_device not in (None, selected_phone_id):
        return []
    return _map_cached(kind, lead.external_id, selected_phone_id, numbers, rows, stored)


def merge_cached_history(persisted: list[dict], cached: list[dict], timestamp_key: str) -> list[dict]:
    if not cached:
        return persisted
    available = max(0, _UI_LIMIT - len(persisted))
    recent = sorted(cached, key=lambda row: _timestamp(row.get(timestamp_key)), reverse=True)[:available]
    return sorted(
        [*persisted, *recent], key=lambda row: _timestamp(row.get(timestamp_key)), reverse=True,
    )


