"""Instant phone events for the CRM: a call ringing right now, a text that
just arrived, a call that was just missed.

Before this, the CRM only learned about phone activity by polling (the
browser every 30 s, the backend's inbound scheduler every 30 s), so a
ringing call was over long before anyone saw it. Now the phone engine pushes
an event frame up the relay socket it already holds open -- a frame with an
"event" key and no request "id", so phone_relay tells it apart from command
replies -- and this module turns it into a CRM event matched to the lead
that owns the number. Every signed-in browser with a live stream open
(GET /api/v1/live/stream, server-sent events) gets it within a second.

Texts and missed calls are also published from the ordinary inbound
processing (process_phone_messages / process_phone_calls), so the scheduler
path and the push path both raise exactly one event per stored row -- a row
is only ever processed once.

The phone's call indicators (answered, ended by anyone, held) arrive the same
way as "call.state", so the CRM dialer follows the real call.

Tenant events are queued for active team members. Each browser stream checks current membership and lead visibility before delivery.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable


from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.core.database import as_utc, get_session_factory, set_request_context
from forge_backend.core.tenant_context import current_organization_id
from forge_backend.models import Lead
from forge_backend.services.lead_identity import resolve_lead_by_contact
from forge_backend.services.phone_engine import PhoneEngineError, phone_request

log = logging.getLogger(__name__)

# A row stored now but dated before this is backlog (the first sync of a
# phone pulls hundreds of old texts) -- never a pop-up.
RECENT_WINDOW = timedelta(minutes=10)
QUEUE_LIMIT = 200


@dataclass(eq=False)
class Subscriber:
    organization_id: str
    user_id: str
    role: str
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=QUEUE_LIMIT))


class LiveHub:
    """Fan-out of CRM events to the open browser streams, in-process.

    A personal deployment runs one backend process, the same assumption
    phone_relay already makes about its single bridge socket."""

    def __init__(self) -> None:
        self._subscribers: set[Subscriber] = set()

    def subscribe(self, user_id: str, role: str, organization_id: str = "__legacy__") -> Subscriber:
        subscriber = Subscriber(organization_id=organization_id, user_id=user_id, role=role)
        self._subscribers.add(subscriber)
        return subscriber

    def unsubscribe(self, subscriber: Subscriber) -> None:
        self._subscribers.discard(subscriber)

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def publish(self, event: dict[str, Any], owner_user_id: str | None) -> int:
        organization_id = current_organization_id.get() or "__legacy__"
        delivered = 0
        for subscriber in list(self._subscribers):
            if subscriber.organization_id != organization_id:
                continue
            try:
                subscriber.queue.put_nowait(event)
                delivered += 1
            except asyncio.QueueFull:
                # A tab that stopped reading (asleep, frozen) must not grow
                # without bound; it resyncs from the normal poll anyway.
                pass
        return delivered


live_hub = LiveHub()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def is_recent(moment: datetime | None) -> bool:
    return moment is not None and as_utc(moment) >= _now() - RECENT_WINDOW


def lead_summary(lead: Lead | None) -> dict[str, Any] | None:
    if lead is None:
        return None
    return {"id": lead.external_id, "company": lead.company_name or "", "contact": lead.contact_name or ""}


def publish_text(row: Any, lead: Lead | None) -> None:
    """One newly stored inbound text (a PhoneMessage row)."""
    if row.direction != "inbound" or not is_recent(row.occurred_at):
        return
    live_hub.publish({
        "type": "sms.new", "id": row.id, "device_id": row.device_id, "phone_number": row.phone_number,
        "body": (row.body or "")[:500], "occurred_at": as_utc(row.occurred_at).isoformat(),
        "lead": lead_summary(lead),
    }, lead.owner_user_id if lead else None)


def publish_missed_call(row: Any, lead: Lead | None) -> None:
    """One newly stored missed call (a PhoneCallLog row)."""
    if row.direction != "missed" or not is_recent(row.occurred_at):
        return
    live_hub.publish({
        "type": "call.missed", "id": row.id, "device_id": row.device_id, "phone_number": row.phone_number,
        "name": row.remote_name or "", "occurred_at": as_utc(row.occurred_at).isoformat(),
        "lead": lead_summary(lead),
    }, lead.owner_user_id if lead else None)


# ---- Events pushed by the phone engine ------------------------------------

SessionFactory = Callable[[], Any]
_sms_lock = asyncio.Lock()
_background: set[asyncio.Task] = set()


def _session_factory() -> SessionFactory:
    return get_session_factory()


def _event_call_id(data: dict[str, Any]) -> str:
    value = str(data.get("callId") or data.get("observedCallId") or "").strip()
    return value if value.isdigit() and 1 <= len(value) <= 8 else ""


async def _incoming_call(db: AsyncSession, data: dict[str, Any], bridge_user_id: str | None = None) -> None:
    device_id = str(data.get("deviceId") or "").strip()
    if not device_id:
        return
    number = str(data.get("number") or "").strip()
    lead = await resolve_lead_by_contact(db, "phone", number) if number else None
    ringing = bool(data.get("ringing"))
    native_call_id = _event_call_id(data)
    # A call the lead owns always goes to its owner. Otherwise, a rep's own
    # PC bridge reported this -- it's ringing on that rep's own phone, not
    # the house's, so it should reach them (same rule call.state already
    # follows), not only Owner. A genuinely unattributed ring (the house
    # bridge, bridge_user_id None) keeps going to Owner by default.
    owner = lead.owner_user_id if lead else bridge_user_id
    live_hub.publish({
        "type": "call.incoming" if ringing else "call.ended",
        "device_id": device_id, "device_name": str(data.get("deviceName") or ""),
        "phone_number": number, "name": str(data.get("name") or ""), "ringing": ringing,
        "native_call_id": native_call_id, "occurred_at": _now().isoformat(), "lead": lead_summary(lead),
    }, owner)


def _call_state(data: dict[str, Any], bridge_user_id: str | None = None) -> None:
    """Device-wide indicators are transient, not evidence for a CRM call."""
    device_id = str(data.get("deviceId") or "").strip()
    if not bridge_user_id or not device_id:
        return
    active, held, setup = bool(data.get("active")), bool(data.get("held")), int(data.get("setup") or 0)
    number = str(data.get("number") or "").strip()
    live_hub.publish({
        "type": "call.state", "device_id": device_id, "device_name": str(data.get("deviceName") or ""),
        "call_id": None, "native_call_id": _event_call_id(data), "phone_number": number,
        "active": active, "held": held, "setup": setup,
        "ended": not active and setup == 0, "occurred_at": _now().isoformat(),
    }, bridge_user_id)


async def _pull_new_texts(db: AsyncSession, bridge_user_id: str | None = None, connection_id: str | None = None,
                          device_id: str | None = None) -> dict:
    """The engine just finished its own delta sync after a MAP NewMessage
    event, so its message list already holds the new text: read that list
    (no second Bluetooth read) and store/file what is new. Storing publishes
    through process_phone_messages."""
    # Local import: inbound_sync imports this module for its publish hooks.
    from forge_backend.services.inbound_sync import phone_history_rows, process_phone_messages, store_phone_messages

    async with _sms_lock:
        try:
            # Scope the read to the handset that reported the new inbox rows, so a
            # busy second phone on the same PC cannot push them past the limit.
            query: dict[str, Any] = {"limit": 50}
            if device_id:
                query["device"] = "device:" + device_id
            listing = await phone_request("GET", "/messages", None, query, user_id=bridge_user_id, connection_id=connection_id)
            messages = phone_history_rows(listing, "messages")
            if device_id:
                messages = [item for item in messages if item.get("deviceId") == device_id]
        except PhoneEngineError as exc:
            return {"ok": False, "error": str(exc)}
        stored = await store_phone_messages(db, [{**item, "_authenticated_bridge_user": bridge_user_id}
                                                for item in messages])
        result = await process_phone_messages(db)
        return {"ok": True, "stored": len(stored), **result}


async def _pull_calls_after_ring(db: AsyncSession) -> dict:
    from forge_backend.services.inbound_sync import sync_inbound_calls

    return await sync_inbound_calls(db)


async def handle_engine_event(message: dict[str, Any], session_factory: SessionFactory | None = None) -> None:
    kind = str(message.get("event") or "")
    data = message.get("data") if isinstance(message.get("data"), dict) else {}
    factory = session_factory or _session_factory()
    try:
        async with factory() as db:
            organization_id = current_organization_id.get()
            if organization_id:
                await set_request_context(db, organization_id=organization_id)
            if kind == "call.incoming":
                await _incoming_call(db, data, str(message.get("bridge_user_id") or "") or None)
                if not data.get("ringing"):
                    # The ring stopped: answered, declined or missed. The
                    # phone's own call log says which; give it a moment to
                    # write the entry, then file it (a missed call publishes).
                    await db.commit()
                    await asyncio.sleep(4)
                    await _pull_calls_after_ring(db)
            elif kind == "call.state":
                _call_state(data, str(message.get("bridge_user_id") or "") or None)
            elif kind == "sms.synced":
                # A rep's own PC bridge tags its events; read that bridge back.
                event_device = str(data.get("deviceId") or "").strip() or None
                await _pull_new_texts(db, message.get("bridge_user_id"), message.get("bridge_connection_id"), event_device)
            elif kind == "phone.changed":
                live_hub.publish({"type": "phone.changed", "occurred_at": _now().isoformat()}, None)
            else:
                return
            await db.commit()
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("Live phone event %s could not be handled", kind)


def schedule_engine_event(message: dict[str, Any]) -> None:
    """Called from the relay socket's receive loop: never block it."""
    task = asyncio.get_running_loop().create_task(handle_engine_event(message))
    _background.add(task)
    task.add_done_callback(_background.discard)
