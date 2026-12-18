from __future__ import annotations

import asyncio
from datetime import datetime, time, timedelta, timezone
from random import SystemRandom
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.api.dependencies import refresh_member_authorization, require_phone_recipient_access
from forge_backend.core.database import as_utc
from forge_backend.models import SmsCampaign, SmsCampaignRecipient
from forge_backend.services.lead_identity import campaign_block_reason, resolve_lead
from forge_backend.services.phone_engine import PhoneEngineError, PhoneRouteUnavailable, phone_request, require_phone_acknowledgment
from forge_backend.services.outbound_reservations import UNCERTAIN_REASON, operation_key, reserve_outbound_send, record_outbound_send, park_uncertain_campaign_jobs
from forge_backend.services.sending_policy import record_sms_acceptance, record_whatsapp_acceptance

_rng = SystemRandom()
FINAL_RECIPIENT_STATES = {"accepted", "sent", "failed", "cancelled", "skipped", "uncertain"}


def local_day_bounds(campaign: SmsCampaign, moment: datetime) -> tuple[datetime, datetime]:
    zone = ZoneInfo(campaign.timezone)
    local = moment.astimezone(zone)
    start_local = datetime.combine(local.date(), time.min, tzinfo=zone)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def next_delay_seconds(campaign: SmsCampaign) -> int:
    return _rng.randint(campaign.min_delay_seconds, campaign.max_delay_seconds)


def _value(row: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in row:
            return row[key]
    return None


def normalize_engine_device(row: dict[str, Any]) -> dict[str, Any] | None:
    device_id = _value(row, "id", "Id")
    if not isinstance(device_id, str) or not device_id.strip():
        return None
    device_id = device_id.strip()
    status = _value(row, "bluetoothConnectionStatus", "BluetoothConnectionStatus")
    raw_count = _value(row, "sendCount", "SendCount")
    try:
        # The optional usage counter cannot make a connected phone disappear.
        send_count = int(raw_count) if isinstance(raw_count, (int, str)) and not isinstance(raw_count, bool) else 0
    except (TypeError, ValueError, OverflowError):
        send_count = 0
    if send_count < 0:
        send_count = 0
    name = _value(row, "name", "Name")
    address = _value(row, "bluetoothAddress", "BluetoothAddress")
    return {
        "id": device_id,
        "name": name.strip() if isinstance(name, str) and name.strip() else device_id,
        "connected": isinstance(status, str) and status.strip().lower() == "connected",
        "selected": _value(row, "selected", "Selected") is True,
        "send_count": send_count,
        "bluetooth_address": address if isinstance(address, str) else "",
        "paired": _value(row, "effectiveIsPaired", "EffectiveIsPaired") is True,
    }


async def _bridge_devices(owner: str, *, refresh: bool, connection_id: str | None = None) -> list[dict[str, Any]]:
    path = "/refresh-devices" if refresh else "/devices"
    method = "POST" if refresh else "GET"
    route = {"connection_id": connection_id} if connection_id else {}
    result = await phone_request(method, path, user_id=owner, **route)
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise PhoneEngineError(str(result.get("error") or "Phone engine device request failed") if isinstance(result, dict) else "Phone engine device request failed")
    rows = result.get("devices")
    if not isinstance(rows, list):
        raise PhoneEngineError("Phone engine inventory is unavailable")
    devices = [device for item in rows if isinstance(item, dict) and (device := normalize_engine_device(item)) is not None]
    for device in devices:
        device["owner_user_id"] = owner
        if connection_id:
            device["bridge_connection_id"] = connection_id
    return devices


def unique_phone_inventory(devices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Do not route an ambiguous identifier to whichever bridge replied last."""
    by_id: dict[str, list[dict[str, Any]]] = {}
    for device in devices:
        by_id.setdefault(device["id"], []).append(device)
    unique = []
    for rows in by_id.values():
        online = [row for row in rows if row["connected"]]
        row = dict((online or rows)[0])
        # Duplicate reports by one bridge are harmless. Two online bridges
        # claiming the same ID are not safe to route without a unique identity.
        if len({(item.get("owner_user_id"), item.get("bridge_connection_id")) for item in online}) > 1:
            row.update(connected=False, unavailable_reason="ambiguous_device_id")
        unique.append(row)
    by_address: dict[str, list[dict[str, Any]]] = {}
    for row in unique:
        address = row.get("bluetooth_address", "").lower().replace(":", "").replace("-", "")
        if row["connected"] and len(address) == 12 and all(c in "0123456789abcdef" for c in address):
            by_address.setdefault(address, []).append(row)
    for rows in by_address.values():
        if len(rows) > 1:
            for row in rows:
                row.update(connected=False, unavailable_reason="ambiguous_bluetooth_address")
    return unique


async def get_phone_devices(*, refresh: bool = False) -> list[dict[str, Any]]:
    """Read current phone inventory from each reachable organization bridge."""
    from forge_backend.services.bridge_registry import phone_bridges

    relays = phone_bridges.connected_relays()
    async def read_relay(relay):
        try:
            return await _bridge_devices(relay.owner_user_id, refresh=refresh, connection_id=relay.connection_id)
        except PhoneEngineError:
            return None
    # One stale PC must not serialize timeouts for every reachable device.
    groups = await asyncio.gather(*(read_relay(relay) for relay in relays))
    reachable = [group for group in groups if group is not None]
    if relays and not reachable:
        raise PhoneEngineError("Phone engine inventory is unavailable")
    return unique_phone_inventory([device for group in reachable for device in group])


def sender_devices(devices, sender_id: str):
    """Use the same device scope for draft validation and dispatch."""
    return [device for device in devices if device.get("connected") and
            device.get("owner_user_id") == sender_id]


async def choose_device(db: AsyncSession, campaign: SmsCampaign, day_start: datetime, day_end: datetime) -> dict[str, Any] | None:
    try:
        devices = await get_phone_devices()
    except PhoneEngineError:
        return None
    sender_id = getattr(campaign, "sender_user_id", None) or getattr(campaign, "owner_user_id", None)
    devices = sender_devices(devices, sender_id)
    pool = getattr(campaign, "phone_pool_json", None) or []
    if pool:
        devices = [device for device in devices if device["id"] in pool]
    if not devices:
        return None
    if campaign.routing_mode == "fixed":
        return next((device for device in devices if device["id"] == campaign.fixed_device_id), None)
    if campaign.routing_mode == "primary_fallback":
        return next((device for device in devices if device["selected"]), devices[0])
    if campaign.routing_mode == "round_robin":
        # Last successful route is stored with the campaign transaction.
        # Sorting makes the next choice deterministic across restarts.
        ordered = sorted(devices, key=lambda device: device["id"])
        last = getattr(campaign, "rotation_device_id", None)
        return next((device for device in ordered if last is None or device["id"] > last), ordered[0])

    # This is phone workload for routing, not a confirmed-send count.
    route_activity_at = func.coalesce(SmsCampaignRecipient.sent_at, SmsCampaignRecipient.accepted_at)
    usage_rows = (
        await db.execute(
            select(SmsCampaignRecipient.device_id, func.count(SmsCampaignRecipient.id))
            .where(
                SmsCampaignRecipient.device_id.in_([device["id"] for device in devices]),
                SmsCampaignRecipient.status.in_(("accepted", "sent")),
                route_activity_at >= day_start,
                route_activity_at < day_end,
            )
            .group_by(SmsCampaignRecipient.device_id)
        )
    ).all()
    usage = dict(usage_rows)
    return min(devices, key=lambda device: (usage.get(device["id"], 0), device["send_count"], device["id"]))


async def schedule_next_pending(db: AsyncSession, campaign, moment: datetime, *, recipient_model=SmsCampaignRecipient) -> int | None:
    """Apply the campaign interval to every unfinished recipient.

    Delaying only the first row allows a later, unscheduled row to bypass
    the delay when the next scheduler tick filters by scheduled_for.
    """
    recipient = await db.scalar(
        select(recipient_model)
        .where(recipient_model.campaign_id == campaign.id, recipient_model.status.in_(("pending",)))
        .order_by(recipient_model.scheduled_for.nullsfirst(), recipient_model.id)
        .limit(1).with_for_update(skip_locked=True)
    )
    if not recipient:
        return None
    delay = next_delay_seconds(campaign)
    due = moment + timedelta(seconds=delay)
    if recipient.scheduled_for is None or as_utc(recipient.scheduled_for) < due:
        recipient.scheduled_for = due
    await db.execute(update(recipient_model).where(
        recipient_model.campaign_id == campaign.id,
        recipient_model.status.in_(("pending",)),
        or_(recipient_model.scheduled_for.is_(None), recipient_model.scheduled_for < due),
    ).values(scheduled_for=due))
    return delay


async def _record_failure(db: AsyncSession, campaign: SmsCampaign, recipient: SmsCampaignRecipient, reason: str, moment: datetime) -> dict:
    recipient.attempt_count += 1
    recipient.failure_reason = reason[:500]
    recipient.status = "failed"
    recipient.scheduled_for = None
    await schedule_next_pending(db, campaign, moment)
    return {"sent": False, "reason": "send_failed", "recipient_id": recipient.id}


async def _uncertain_recipient(db: AsyncSession, campaign: SmsCampaign, recipient: SmsCampaignRecipient, moment: datetime, *, attempted: bool) -> dict:
    if attempted:
        recipient.attempt_count += 1
    recipient.status = "uncertain"
    recipient.failure_reason = UNCERTAIN_REASON
    recipient.scheduled_for = None
    await schedule_next_pending(db, campaign, moment)
    return {"sent": False, "reason": "send_outcome_uncertain", "recipient_id": recipient.id}


def _recipient_key(recipient: SmsCampaignRecipient, channel: str) -> str:
    return operation_key("campaign", recipient.id, channel)


async def _reserve_recipient(db: AsyncSession, campaign: SmsCampaign, recipient: SmsCampaignRecipient, channel: str) -> bool:
    return await reserve_outbound_send(db, key=_recipient_key(recipient, channel), channel=channel,
        scope="campaign", parent_id=campaign.id, item_id=recipient.id)


async def authorize_campaign_recipient(db: AsyncSession, campaign: SmsCampaign, recipient: SmsCampaignRecipient, channel: str):
    """Both manual and scheduled dispatch use current campaign-owner grants."""
    owner = await refresh_member_authorization(db, campaign.owner_user_id)
    sender_id = getattr(campaign, "sender_user_id", None) or campaign.owner_user_id
    sender = await refresh_member_authorization(db, sender_id) if sender_id != owner.id else owner
    lead = await require_phone_recipient_access(db, owner, recipient.lead_id, recipient.phone_number, validate_identity=True)
    if lead is None or lead.id != recipient.lead_id:
        raise HTTPException(404, "Lead not found")
    return owner, sender


async def _skip_unavailable_recipient(db, campaign, recipient, moment):
    recipient.status = "skipped"
    recipient.failure_reason = "Lead or recipient no longer accessible"
    recipient.scheduled_for = None
    await schedule_next_pending(db, campaign, moment)
    return {"sent": False, "reason": "recipient_unavailable", "recipient_id": recipient.id}


async def _send_whatsapp_recipient(db: AsyncSession, campaign: SmsCampaign, recipient: SmsCampaignRecipient, moment: datetime, *, sender) -> dict:
    """Dispatch using the authorized sender bridge; keep disconnected recipients pending."""
    from forge_backend.services.wa_engine import WaEngineError, wa_request

    route = {"user_id": sender.id, "connection_id": campaign.fixed_device_id if campaign.routing_mode == "fixed" else None}
    try:
        health = await wa_request("GET", "/health", **route)
    except WaEngineError:
        health = {}
    if not health.get("connected"):
        return {"sent": False, "reason": "whatsapp_not_connected"}

    lead = await resolve_lead(db, recipient.lead_id)

    digits = recipient.phone_number.lstrip("+")
    try:
        check = await wa_request("GET", f"/check/{digits}", **route)
    except WaEngineError as exc:
        return await _record_failure(db, campaign, recipient, str(exc), moment)
    if not check.get("exists"):
        recipient.status = "skipped"
        recipient.failure_reason = "Not on WhatsApp"
        return {"sent": False, "reason": "not_on_whatsapp", "recipient_id": recipient.id}

    try:
        owner, sender = await authorize_campaign_recipient(db, campaign, recipient, "whatsapp")
    except HTTPException as exc:
        if exc.status_code in {404, 422}:
            return await _skip_unavailable_recipient(db, campaign, recipient, moment)
        return {"sent": False, "reason": "permission_denied", "detail": str(exc.detail)}
    if not await _reserve_recipient(db, campaign, recipient, "whatsapp"):
        return await _uncertain_recipient(db, campaign, recipient, moment, attempted=False)
    try:
        result = await wa_request("POST", "/send", {"to": recipient.phone_number, "message": recipient.rendered_message}, **route)
    except WaEngineError:
        return await _uncertain_recipient(db, campaign, recipient, moment, attempted=True)

    recipient.attempt_count += 1
    recipient.status = "accepted"
    recipient.accepted_at = datetime.now(timezone.utc)
    recipient.sent_at = None
    recipient.failure_reason = None
    recipient.scheduled_for = None
    recipient.device_id = f"wa:{sender.id}"
    await record_whatsapp_acceptance(db, engine=result, user_id=owner.id, bridge_user_id=sender.id, destination=recipient.phone_number,
                                     body=recipient.rendered_message, lead=lead, campaign_recipient_id=recipient.id,
                                     connection_id=route.get("connection_id"), moment=recipient.accepted_at)
    await schedule_next_pending(db, campaign, moment)
    await record_outbound_send(db, key=_recipient_key(recipient, "whatsapp"))
    return {"sent": False, "accepted": True, "recipient_id": recipient.id, "channel": "whatsapp", "engine": result}


async def enqueue_next_recipient(db: AsyncSession, campaign: SmsCampaign, moment: datetime | None = None) -> dict:
    moment = moment or datetime.now(timezone.utc)
    if campaign.state != "running":
        return {"sent": False, "reason": "campaign_not_running"}
    await park_uncertain_campaign_jobs(db, campaign.id, SmsCampaignRecipient)
    if campaign.start_at and as_utc(campaign.start_at) > moment:
        return {"sent": False, "reason": "campaign_not_started"}

    day_start, day_end = local_day_bounds(campaign, moment)
    recipient = await db.scalar(
        select(SmsCampaignRecipient)
        .where(
            SmsCampaignRecipient.campaign_id == campaign.id,
            SmsCampaignRecipient.status == "pending",
            or_(SmsCampaignRecipient.scheduled_for.is_(None), SmsCampaignRecipient.scheduled_for <= moment),
        )
        .order_by(SmsCampaignRecipient.scheduled_for.nullsfirst(), SmsCampaignRecipient.id)
        .with_for_update(skip_locked=True)
    )
    if recipient is None:
        pending = await db.scalar(select(func.count(SmsCampaignRecipient.id)).where(SmsCampaignRecipient.campaign_id == campaign.id, SmsCampaignRecipient.status == "pending"))
        if pending:
            return {"sent": False, "reason": "recipient_not_due"}
        unfinished = await db.scalar(select(func.count(SmsCampaignRecipient.id)).where(SmsCampaignRecipient.campaign_id == campaign.id, SmsCampaignRecipient.status.not_in(FINAL_RECIPIENT_STATES)))
        if not unfinished:
            campaign.state = "completed"
            campaign.completed_at = moment
        return {"sent": False, "reason": "no_pending_recipient"}

    channel = getattr(campaign, "channel", None) or "sms"
    try:
        owner, sender = await authorize_campaign_recipient(db, campaign, recipient, channel)
    except HTTPException as exc:
        if exc.status_code in {404, 422}:
            return await _skip_unavailable_recipient(db, campaign, recipient, moment)
        return {"sent": False, "reason": "permission_denied", "detail": str(exc.detail)}
    block_reason = await campaign_block_reason(db, recipient.lead_id, channel, recipient.phone_number)
    if block_reason:
        recipient.status = "skipped"
        recipient.failure_reason = block_reason
        return {"sent": False, "reason": "recipient_suppressed", "recipient_id": recipient.id}

    if channel == "whatsapp":
        return await _send_whatsapp_recipient(db, campaign, recipient, moment, sender=sender)

    device = await choose_device(db, campaign, day_start, day_end)
    if device is None:
        return {"sent": False, "reason": "no_eligible_connected_device"}

    lead = await resolve_lead(db, recipient.lead_id)

    try:
        _owner, sender = await authorize_campaign_recipient(db, campaign, recipient, "sms")
    except HTTPException as exc:
        if exc.status_code in {404, 422}:
            return await _skip_unavailable_recipient(db, campaign, recipient, moment)
        return {"sent": False, "reason": "permission_denied", "detail": str(exc.detail)}
    recipient.device_id = device["id"]
    if not await _reserve_recipient(db, campaign, recipient, "sms"):
        return await _uncertain_recipient(db, campaign, recipient, moment, attempted=False)
    try:
        result = await phone_request("POST", "/send-sms", {
            "phone": recipient.phone_number,
            "message": recipient.rendered_message,
            "deviceMode": f"device:{device['id']}",
        }, user_id=sender.id,
            connection_id=device.get("bridge_connection_id"))
        if result.get("ok") is False or result.get("acceptedByPhone") is False:
            await record_outbound_send(db, key=_recipient_key(recipient, "sms"))
            return await _record_failure(db, campaign, recipient, str(result.get("error") or "Phone rejected SMS"), moment)
        require_phone_acknowledgment(result, "send-sms")
    except PhoneRouteUnavailable as exc:
        await record_outbound_send(db, key=_recipient_key(recipient, "sms"))
        return await _record_failure(db, campaign, recipient, str(exc), moment)
    except PhoneEngineError:
        return await _uncertain_recipient(db, campaign, recipient, moment, attempted=True)

    recipient.attempt_count += 1
    recipient.status = "accepted"
    recipient.accepted_at = datetime.now(timezone.utc)
    recipient.sent_at = None
    recipient.failure_reason = None
    recipient.scheduled_for = None
    if campaign.routing_mode == "round_robin":
        campaign.rotation_device_id = device["id"]
    await record_sms_acceptance(db, engine=result, user_id=owner.id, bridge_user_id=sender.id, destination=recipient.phone_number,
                                lead=lead, device_id=device["id"], campaign_recipient_id=recipient.id, moment=recipient.accepted_at)
    await schedule_next_pending(db, campaign, moment)
    await record_outbound_send(db, key=_recipient_key(recipient, "sms"))
    return {"sent": False, "accepted_by_phone": True, "recipient_id": recipient.id, "device_id": device["id"], "engine": result}
