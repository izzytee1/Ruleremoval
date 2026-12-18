from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from forge_backend.models import ActivityEvent, CallSession, Lead, PhoneMessage, SendLog, SmsCampaignRecipient
from forge_backend.models.cascade_entities import CascadeAttempt
from forge_backend.core.database import as_utc


async def record_send(
    db: AsyncSession, *, channel: str, user_id: str, destination: str,
    lead: Lead | None = None, device_id: str | None = None,
    mailbox_id: str | None = None, is_blast: bool = False, moment: datetime | None = None,
) -> SendLog:
    row = SendLog(
        channel=channel, user_id=user_id, lead_id=lead.id if lead else None,
        destination=destination[:320], device_id=device_id, mailbox_id=mailbox_id,
        is_blast=is_blast, sent_at=moment or datetime.now(timezone.utc),
    )
    db.add(row)
    return row


async def record_sms_acceptance(db: AsyncSession, *, engine: dict, user_id: str,
                                destination: str, lead: Lead | None, device_id: str | None = None,
                                campaign_recipient_id: str | None = None,
                                cascade_attempt_id: str | None = None,
                                moment: datetime | None = None, bridge_user_id: str | None = None) -> None:
    """Phone acceptance is an attempt, not a confirmed send or delivery."""
    from forge_backend.services.lead_identity import mark_outbound_attempt, normalize_phone
    bridge_user_id = bridge_user_id or user_id
    handle = str(engine.get("providerHandle") or "").lower()
    evidence_device = str(engine.get("deviceId") or device_id or "")
    normalized_destination = normalize_phone(destination)
    db.add(ActivityEvent(actor_user_id=user_id, event_type="sms_accepted_by_phone",
        summary="SMS accepted by phone; sent-folder confirmation pending",
        lead_id=(lead.external_id or lead.id) if lead else None, occurred_at=moment or datetime.now(timezone.utc),
        metadata_json={"device_id": evidence_device, "bridge_user_id": bridge_user_id,
                       "provider_handle": handle if re.fullmatch(r"[0-9a-f]{16}", handle) else None,
                       "destination": normalized_destination,
                       "campaign_recipient_id": campaign_recipient_id,
                       "cascade_attempt_id": cascade_attempt_id}))
    await mark_outbound_attempt(db, lead, user_id, "sms")
    if evidence_device and normalized_destination and re.fullmatch(r"[0-9a-f]{16}", handle):
        receipts = (await db.scalars(select(PhoneMessage).where(
            PhoneMessage.device_id == evidence_device,
            func.lower(PhoneMessage.remote_handle) == handle,
            PhoneMessage.direction == "outbound",
            PhoneMessage.phone_number == normalized_destination,
            PhoneMessage.sent_evidence_actor_id == bridge_user_id,
        ).limit(2))).all()
        if len(receipts) == 1 and receipts[0].occurred_at is not None:
            await db.flush()
            await reconcile_sms_sent(
                db, device_id=evidence_device, handle=handle,
                destination=normalized_destination, occurred_at=receipts[0].occurred_at,
                bridge_user_id=bridge_user_id,
            )


async def record_whatsapp_acceptance(db: AsyncSession, *, engine: dict, user_id: str,
                                     destination: str, body: str, lead: Lead | None,
                                     campaign_recipient_id: str | None = None,
                                     cascade_attempt_id: str | None = None,
                                     connection_id: str | None = None,
                                     moment: datetime | None = None,
                                     bridge_user_id: str | None = None) -> None:
    """Record the acknowledged operation, not a confirmed server receipt or delivery."""
    from forge_backend.services.inbound_sync import store_whatsapp_message
    from forge_backend.services.lead_identity import mark_outbound_attempt
    from forge_backend.services.wa_engine import validate_wa_response
    validate_wa_response("POST", "/send", engine)
    accepted_at = moment or datetime.now(timezone.utc)
    await store_whatsapp_message(db, wa_id=engine["id"], direction="outbound",
                                 phone_number=destination, body=body,
                                 occurred_at=accepted_at, lead_id=lead.id if lead else None)
    await mark_outbound_attempt(db, lead, user_id, "whatsapp")
    db.add(ActivityEvent(actor_user_id=user_id, event_type="whatsapp_accepted",
        summary="WhatsApp send accepted; server receipt not confirmed",
        lead_id=(lead.external_id or lead.id) if lead else None, occurred_at=accepted_at,
        metadata_json={"wa_message_id": engine["id"], "destination": destination,
                       "connection_id": connection_id, "bridge_user_id": bridge_user_id or user_id,
                       "campaign_recipient_id": campaign_recipient_id,
                       "cascade_attempt_id": cascade_attempt_id}))


async def reconcile_sms_sent(db: AsyncSession, *, device_id: str, handle: str,
                             destination: str, occurred_at: datetime | None,
                             bridge_user_id: str | None) -> None:
    """Only an authenticated sender's actual MAP sent-folder handle is evidence.

    No body/time guessing, no replay, and no cross-user or legacy-house matching.
    Ambiguous or missing provider handles remain unconfirmed.
    """
    from forge_backend.services.lead_identity import normalize_phone, resolve_lead
    handle = handle.lower()
    number = normalize_phone(destination)
    if not bridge_user_id or not device_id or not number or not occurred_at or not re.fullmatch(r"[0-9a-f]{16}", handle):
        return
    rows = list((await db.scalars(select(ActivityEvent).where(
        func.coalesce(ActivityEvent.metadata_json["bridge_user_id"].as_string(), ActivityEvent.actor_user_id) == bridge_user_id,
        ActivityEvent.event_type.in_(("sms_accepted_by_phone", "sms_confirmed_sent")),
        ActivityEvent.metadata_json["device_id"].as_string() == device_id,
        ActivityEvent.metadata_json["provider_handle"].as_string() == handle,
        ActivityEvent.metadata_json["destination"].as_string() == number,
    ).with_for_update())).all())
    if len(rows) != 1 or rows[0].event_type != "sms_accepted_by_phone":
        return
    event = rows[0]
    if as_utc(occurred_at) < as_utc(event.occurred_at) - timedelta(minutes=2):
        return
    meta = event.metadata_json
    campaign_id = meta.get("campaign_recipient_id")
    cascade_id = meta.get("cascade_attempt_id")
    if campaign_id and cascade_id:
        return
    if campaign_id:
        recipient = await db.get(SmsCampaignRecipient, campaign_id, with_for_update=True)
        if (recipient is None or recipient.status != "accepted" or recipient.device_id != device_id
                or normalize_phone(recipient.phone_number) != number):
            return
        recipient.status = "sent"
        recipient.sent_at = occurred_at
    if cascade_id:
        attempt = await db.get(CascadeAttempt, cascade_id, with_for_update=True)
        if (attempt is None or attempt.channel != "sms" or attempt.status != "accepted"
                or normalize_phone(attempt.target) != number):
            return
        attempt.status = "sent"
        attempt.reason = None
    lead = await resolve_lead(db, event.lead_id)
    sent_log = await record_send(db, channel="sms", user_id=event.actor_user_id, destination=destination,
                                 lead=lead, device_id=device_id, is_blast=bool(campaign_id), moment=occurred_at)
    sent_log.id = event.id
    event.event_type = "sms_confirmed_sent"
    event.summary = "SMS confirmed in phone sent folder; delivery not confirmed"
    event.metadata_json = {**meta, "confirmed_at": as_utc(occurred_at).isoformat()}


async def record_call_request(db: AsyncSession, *, user_id: str, destination: str,
                              device_id: str, lead: Lead | None,
                              moment: datetime | None = None, dial_attempt_id: object = None,
                              bridge_connection_id: str | None = None) -> CallSession:
    """A dial acknowledgment creates a request, never a connected call."""
    from forge_backend.services.lead_identity import mark_outbound_attempt
    now = moment or datetime.now(timezone.utc)
    reference = (lead.external_id or lead.id) if lead else None
    call = CallSession(user_id=user_id, device_id=device_id, lead_id=reference,
                       remote_number=destination, state="requested", started_at=now,
                       native_bridge_connection_id=bridge_connection_id,
                       native_dial_attempt_id=dial_attempt_id if isinstance(dial_attempt_id, str)
                       and re.fullmatch(r"[0-9a-f]{32}", dial_attempt_id) else None)
    db.add(call)
    await record_send(db, channel="call", user_id=user_id, destination=destination,
                      lead=lead, device_id=device_id, moment=now)
    await mark_outbound_attempt(db, lead, user_id, "call")
    db.add(ActivityEvent(actor_user_id=user_id, event_type="call_requested",
                         summary="Dial accepted; connection not confirmed", lead_id=reference,
                         occurred_at=now, metadata_json={"device_id": device_id}))
    await db.flush()
    return call


def call_control_route(call: CallSession) -> dict:
    """Only the originator may control a call (checked by its API route).
    A shared phone remains bound to the exact authenticated connection used
    for that call; a lost connection is never replaced by a different handset.
    """
    from forge_backend.services.bridge_registry import phone_bridges
    from forge_backend.services.phone_engine import PhoneRouteUnavailable
    binding = call.native_bridge_connection_id
    if not binding:
        return {"user_id": call.user_id}
    relay = phone_bridges.relay_for_connection(binding)
    if relay is None:
        raise PhoneRouteUnavailable("The original call connection is disconnected")
    return {"user_id": relay.owner_user_id, "connection_id": binding}


CALL_REQUEST_TIMEOUT = timedelta(minutes=2)

def expire_call_request(call: CallSession, moment: datetime) -> bool:
    if call.state == "requested" and as_utc(call.started_at) <= moment - CALL_REQUEST_TIMEOUT:
        call.state = "unknown"
        call.ended_at = moment
        return True
    return False


async def observe_crm_call(db: AsyncSession, call: CallSession) -> str:
    """Persist only a uniquely correlated, outgoing handset observation.

    A native call index is bound while the selected handset is dialing or
    ringing the same number. Idle is meaningful only on that same relay,
    after a binding. Neither idle nor an expired request proves no answer.
    """
    import asyncio

    from forge_backend.services.bridge_registry import phone_bridges
    from forge_backend.services.campaign_engine import get_phone_devices
    from forge_backend.services.lead_identity import normalize_phone
    from forge_backend.services.phone_engine import PhoneEngineError, phone_request

    if not call.device_id or not call.native_dial_attempt_id or call.state not in {"requested", "active"}:
        return "unknown"
    call_id, owner, device_id = call.id, call.user_id, call.device_id
    binding = call.native_bridge_connection_id
    dial_attempt_id = call.native_dial_attempt_id
    try:
        async with asyncio.timeout(8):
            if binding:
                relay = phone_bridges.relay_for_connection(binding)
                if relay is None:
                    return "unknown"
                connection_id = binding
                bridge_user = relay.owner_user_id
            else:
                bridge_user = owner
                devices = [row for row in await get_phone_devices()
                           if row.get("id") == device_id and row.get("connected") and row.get("owner_user_id") == owner]
                if len(devices) != 1:
                    return "unknown"
                connection_id = devices[0].get("bridge_connection_id")
                if not connection_id:
                    return "unknown"
            observed_at = datetime.now(timezone.utc)
            report = await phone_request("GET", "/handset-call-state",
                query={"deviceId": device_id}, user_id=bridge_user, connection_id=connection_id)
    except (PhoneEngineError, TimeoutError):
        return "unknown"
    if (report.get("ok") is not True or report.get("deviceId") != device_id
            or report.get("dialAttemptId") != dial_attempt_id):
        return "unknown"
    state = report.get("state")
    if state not in {"dialing", "outgoing_ringing", "active", "held", "idle"}:
        return "unknown"
    # Load the row after the provider lookup, under lock, to guard concurrent
    # browser requests, scheduler reads and explicit operator hangups.
    current = await db.scalar(select(CallSession).where(
        CallSession.id == call_id, CallSession.user_id == owner, CallSession.device_id == device_id,
    ).with_for_update().execution_options(populate_existing=True))
    if (current is None or current.state not in {"requested", "active"}
            or current.native_dial_attempt_id != dial_attempt_id):
        return "unknown"
    if current.native_observed_at and as_utc(current.native_observed_at) >= observed_at:
        return "unknown"
    if current.native_bridge_connection_id and current.native_bridge_connection_id != connection_id:
        return "unknown"
    if state == "idle":
        if not current.native_call_id or current.native_bridge_connection_id != connection_id:
            return "unknown"
        current.native_observed_at = observed_at
        current.state = "ended" if current.connected_at else "unknown"
        current.ended_at = observed_at
        if current.connected_at:
            current.connected_duration_seconds = max(0, int((observed_at - as_utc(current.connected_at)).total_seconds()))
        return state
    number, native_id = report.get("number"), report.get("observedCallId")
    if (report.get("outgoing") is not True or not isinstance(number, str)
            or not isinstance(native_id, str) or not re.fullmatch(r"[1-9][0-9]{0,7}", native_id)
            or not normalize_phone(number) or normalize_phone(number) != normalize_phone(current.remote_number)):
        return "unknown"
    if current.native_call_id:
        if current.native_call_id != native_id:
            return "unknown"
    else:
        if (state not in {"dialing", "outgoing_ringing"} or current.state != "requested"
                or as_utc(current.started_at) < observed_at - timedelta(seconds=30)):
            return "unknown"
        candidates = (await db.scalars(select(CallSession.id).where(
            CallSession.user_id == owner, CallSession.device_id == device_id,
            CallSession.state.in_(("requested", "active")),
        ).limit(2))).all()
        if list(candidates) != [call_id]:
            return "unknown"
        current.native_call_id = native_id
        current.native_bridge_connection_id = connection_id
    current.native_observed_at = observed_at
    if state in {"active", "held"} and current.state == "requested":
        current.state = "active"
        current.connected_at = observed_at
        # A connected handset does not distinguish a human from voicemail.
        # Never substitute it for the operator's business disposition.
    return state
