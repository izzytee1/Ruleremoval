"""The browser side of instant phone events (see services/live_events.py).

GET /live/stream is a server-sent-events stream: the frontend opens it with
fetch() so it can send the same Authorization header as every other call
(EventSource cannot set headers, and a token in the URL would end up in
proxy logs). The user is checked once, up front, and the database session is
released before streaming.

The incoming-call controls live here too: they act on whatever is ringing
on a phone, not on a CallSession the CRM placed.
"""

from __future__ import annotations

from forge_backend.services.lead_access import lead_accessible
import asyncio
import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.api.dependencies import current_user, refresh_member_authorization, require_lead_access
from forge_backend.core.database import as_utc, db_session, get_session_factory, set_request_context
from forge_backend.core.tenant_context import current_organization_id
from forge_backend.models import ActivityEvent, CallSession, CrmSession, ScanJob, User
from forge_backend.services.lead_identity import normalize_phone, resolve_lead_by_contact
from forge_backend.services.live_events import lead_summary, live_hub
from forge_backend.services.phone_engine import PhoneEngineError, phone_request

router = APIRouter(prefix="/api/v1", tags=["live"])

KEEPALIVE_SECONDS = 15


def _frame(event: dict) -> str:
    return f"data: {json.dumps(event, separators=(',', ':'))}\n\n"


@router.get("/live/stream")
async def live_stream(request: Request, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    # same sign-in check as every route; `db` is the session current_user
    # just used (dependencies are cached per request). Closing it here hands
    # its connection back before the stream starts -- a stream stays open for
    # hours and must not pin a database connection.
    user_id, role = user.id, user.role
    version = user.token_version or 0
    session = getattr(user, "_forge_session", None)
    session_id = session.id if session else None
    work_actor_id = getattr(user, "_forge_work_actor_id", None)
    work_actor_version = getattr(user, "_forge_work_actor_version", None)
    await db.close()
    organization_id = current_organization_id.get() or "__legacy__"
    subscriber = live_hub.subscribe(user_id, role, organization_id)

    async def authorized_event(event):
        async with get_session_factory()() as check_db:
            await set_request_context(check_db, organization_id=organization_id, user_id=work_actor_id or user_id)
            if work_actor_id:
                try:
                    owner = await refresh_member_authorization(check_db, work_actor_id)
                except HTTPException:
                    return False, False
                if owner.role != "owner" or (owner.token_version or 0) != work_actor_version:
                    return False, False
            if session_id:
                saved = await check_db.get(CrmSession, session_id)
                now = datetime.now(timezone.utc)
                if not saved or saved.user_id != (work_actor_id or user_id) or saved.revoked_at or as_utc(saved.expires_at) <= now:
                    return False, False
            if work_actor_id:
                await set_request_context(check_db, user_id=user_id, work_account_actor_id=work_actor_id)
            try:
                active = await refresh_member_authorization(check_db, user_id)
            except HTTPException:
                return False, False
            if (active.token_version or 0) != version or (work_actor_id and active.role != "rep"):
                return False, False
            if event.get("type") == "scanner.job":
                from forge_backend.services.scanner_authorization import require_scan_job_access
                job = await check_db.get(ScanJob, event.get("job_id"))
                if not job:
                    return True, False
                try:
                    await require_scan_job_access(check_db, job, active)
                except HTTPException:
                    return True, False
            reference = event.get("_lead_reference") or (event.get("lead") or {}).get("id")
            if reference:
                try:
                    visible = await require_lead_access(check_db, active, reference)
                except HTTPException:
                    return True, False
                if visible is None:
                    return True, False
            number = event.get("phone_number")
            if number:
                from forge_backend.services.lead_access import hidden_phone_numbers
                from forge_backend.services.lead_identity import normalize_phone
                if normalize_phone(number) in await hidden_phone_numbers(check_db, active):
                    return True, False
            return True, True

    async def events():
        try:
            yield "retry: 3000\n\n"
            from forge_backend.services.bridge_registry import phone_bridges
            yield _frame({"type": "hello", "phone_bridge": bool(phone_bridges.connected_relays(organization_id))})
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(subscriber.queue.get(), timeout=KEEPALIVE_SECONDS)
                except asyncio.TimeoutError:
                    # Keeps proxies (Render, Vercel) from closing an idle
                    # stream and lets the browser notice a dead one.
                    valid, _ = await authorized_event({})
                    if not valid:
                        break
                    yield ": ping\n\n"
                    continue
                valid, visible = await authorized_event(event)
                if not valid:
                    break
                if visible:
                    yield _frame({k: v for k, v in event.items() if k != "_lead_reference"})
        finally:
            live_hub.unsubscribe(subscriber)

    return StreamingResponse(events(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no", "Connection": "keep-alive",
    })


class IncomingCallIn(BaseModel):
    device_id: str = Field(min_length=1, max_length=256)
    phone_number: str = Field(default="", max_length=64)
    call_id: str = Field(default="", max_length=8)


def _phone_key(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    normalized = normalize_phone(value)
    digits = "".join(ch for ch in normalized if ch.isdigit())
    return digits[1:] if len(digits) == 11 and digits.startswith("1") else digits


def _native_call_id(value: object) -> str | None:
    if isinstance(value, str) and value.isdigit() and 1 <= len(value) <= 8:
        return value
    return None


async def _incoming_call_action(path: str, data: IncomingCallIn, user: User) -> dict:
    payload: dict[str, str] = {"deviceId": data.device_id}
    expected_number = data.phone_number.strip()
    expected_call_id = data.call_id.strip()
    if expected_number:
        payload["expectedNumber"] = expected_number
    if expected_call_id:
        payload["observedCallId"] = expected_call_id
    try:
        # Exact shared-handset routing: a ringing work phone may be hosted by
        # another authenticated PC in the same tenant.
        engine = await phone_request("POST", path, payload, user_id=user.id, shared_device=True)
    except PhoneEngineError as exc:
        raise HTTPException(503, str(exc)) from exc
    if engine.get("ok") is False:
        raise HTTPException(502, engine.get("error") or "The phone did not accept the command")
    if engine.get("deviceId") != data.device_id:
        raise HTTPException(502, "The requested handset did not acknowledge the incoming-call command")
    if expected_number:
        observed_number = engine.get("number")
        if not _phone_key(expected_number) or _phone_key(observed_number) != _phone_key(expected_number):
            raise HTTPException(502, "The ringing caller could not be confirmed for this handset")
    if expected_call_id and str(engine.get("observedCallId") or "") != expected_call_id:
        raise HTTPException(502, "The ringing handset call could not be confirmed")
    return engine


@router.post("/communications/calls/incoming/decline")
async def incoming_call_decline(data: IncomingCallIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    from forge_backend.api.dependencies import require_phone_recipient_access
    await require_phone_recipient_access(db, user, None, data.phone_number)
    return {"ok": True, "engine": await _incoming_call_action("/decline", data, user)}


@router.post("/communications/calls/incoming/answer")
async def incoming_call_answer(data: IncomingCallIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    """Answers on the phone, then opens a CRM call for it -- the same record
    an outgoing call gets -- so the dialer's Hold, Keypad and End act on the
    answered call through the existing /communications/calls/{id}/... routes."""
    from forge_backend.api.dependencies import require_phone_recipient_access
    lead = await require_phone_recipient_access(db, user, None, data.phone_number)
    engine = await _incoming_call_action("/answer", data, user)
    now = datetime.now(timezone.utc)
    native_call_id = _native_call_id(engine.get("observedCallId") or data.call_id)
    remote_number = (data.phone_number or str(engine.get("number") or ""))[:32]
    call = CallSession(user_id=user.id, device_id=data.device_id, lead_id=lead.external_id if lead else None,
                       remote_number=remote_number, state="active", connected_at=now,
                       native_call_id=native_call_id, native_observed_at=now,
                       native_bridge_connection_id=engine.get("_bridge_connection_id"))
    db.add(call)
    db.add(ActivityEvent(actor_user_id=user.id, event_type="call_answered", summary="Incoming call answered",
                         lead_id=lead.external_id if lead else None,
                         metadata_json={"device_id": data.device_id, "native_call_id": native_call_id,
                                        "phone_number": remote_number}))
    await db.commit()
    engine = {k: v for k, v in engine.items() if k not in {"_bridge_user_id", "_bridge_connection_id"}}
    return {"ok": True, "call_id": call.id, "state": call.state, "lead": lead_summary(lead), "engine": engine}
