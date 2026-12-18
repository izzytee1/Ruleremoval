"""Voice agent: tool-calling orchestrator over real CRM actions (CRM 10
roadmap item).

Scope of this module, precisely: given an already-parsed structured intent
(`{"action_type": "...", "payload": {...}}`), decide whether it can run
immediately or needs human confirmation, and if approved, actually perform
it through the same real primitives the rest of the backend already uses
(no second implementation of sending SMS or placing a call — see
auto_send_cascade.py and api/router.py for the canonical ones this mirrors).

Explicitly NOT built here, and not faked: wake-word detection, speech-to-
text, natural-language intent extraction, and text-to-speech. Those need a
real local audio pipeline (openWakeWord, whisper.cpp, Kokoro) running on the
user's own machine with a microphone and speakers — nothing this backend
can run or verify from a headless sandbox. This module starts one step
after that pipeline would hand it a structured intent; wiring the actual
audio pipeline to call `dispatch_intent()` is a separate, hardware-bound
piece of work.
"""
from __future__ import annotations

from forge_backend.services.lead_access import lead_accessible
from forge_backend.services.lead_filters import LeadFilters, filtered_leads
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.core.database import as_utc
from forge_backend.api.dependencies import refresh_member_authorization, require_phone_recipient_access
from forge_backend.models import Lead, User
from forge_backend.models.lead_scoring_entities import LeadScore
from forge_backend.models.voice_agent_entities import PendingAction
from forge_backend.services.auto_send_cascade import CascadeError, is_whatsapp_linked, mobile_numbers_for_lead
from forge_backend.services.auto_send_cascade import start_cascade as start_cascade_run
from forge_backend.services.lead_identity import StatusChangeError, apply_manual_status, campaign_block_reason, normalize_phone
from forge_backend.services.lead_identity import resolve_lead as resolve_lead_by_id
from forge_backend.services.phone_engine import PhoneEngineError, phone_request
from forge_backend.services.sending_policy import record_sms_acceptance, record_whatsapp_acceptance, record_call_request
from forge_backend.services.wa_engine import WaEngineError, wa_request

__all__ = ["VoiceAgentError", "ToolSpec", "TOOL_REGISTRY", "authorize_voice_member", "dispatch_intent", "approve_pending_action", "decline_pending_action", "resolve_lead"]


CONFIRMATION_TTL = timedelta(minutes=5)


class VoiceAgentError(RuntimeError):
    pass


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    # True for anything that reaches a real lead over a real channel — these
    # always go through the pending-actions tray, no per-user override.
    requires_confirmation: bool
    handler: Callable[[AsyncSession, User, dict], Awaitable[dict]]


async def _search_leads(db: AsyncSession, user: User, payload: dict) -> dict:
    term = str(payload.get("query", "")).strip()
    if not term:
        raise VoiceAgentError("query is required")
    if len(term) > 120:
        raise VoiceAgentError("query must be at most 120 characters")
    query = filtered_leads(user, LeadFilters(q=term))
    rows = (await db.scalars(query.limit(10))).all()
    return {"leads": [{"id": row.id, "company_name": row.company_name, "contact_name": row.contact_name, "status": row.status} for row in rows]}


async def _get_lead_summary(db: AsyncSession, user: User, payload: dict) -> dict:
    lead = await resolve_lead(db, user, payload)
    score = await db.get(LeadScore, lead.id)
    return {
        "id": lead.id, "company_name": lead.company_name, "contact_name": lead.contact_name,
        "status": lead.status, "revenue_text": lead.revenue_text, "score": score.total if score else None,
        "notes": lead.notes,
    }


async def _add_note(db: AsyncSession, user: User, payload: dict) -> dict:
    text = str(payload.get("text", "")).strip()
    if not text:
        raise VoiceAgentError("text is required")
    lead = await resolve_lead(db, user, payload)
    lead.notes = f"{lead.notes}\n{text}".strip() if lead.notes else text
    await db.commit()
    return {"lead_id": lead.id, "notes": lead.notes}


async def resolve_lead(db: AsyncSession, user: User, payload: dict) -> Lead:
    """Resolve a lead by `lead_id` (internal or external id) or, for a voice
    command that only gave a name, by fuzzy `contact_name`/company match.
    Raises rather than guessing when a name is ambiguous, since a wrong
    guess here means a real send to the wrong person."""
    lead_id = str(payload.get("lead_id", "")).strip()
    if lead_id:
        lead = await resolve_lead_by_id(db, lead_id)
        if lead is None:
            raise VoiceAgentError("Lead not found")
    else:
        name = str(payload.get("contact_name", "")).strip()
        if not name:
            raise VoiceAgentError("lead_id or contact_name is required")
        if len(name) > 120:
            raise VoiceAgentError("contact_name must be at most 120 characters")
        query = filtered_leads(user, LeadFilters(q=name))
        rows = (await db.scalars(query.limit(5))).all()
        if not rows:
            raise VoiceAgentError(f'No lead found matching "{name}"')
        if len(rows) > 1:
            names = ", ".join(row.contact_name or row.company_name for row in rows)
            raise VoiceAgentError(f'Multiple leads match "{name}": {names}. Say the full name.')
        lead = rows[0]
    if not await lead_accessible(db, user, lead):
        raise VoiceAgentError("Lead not found")
    return lead


async def _lead_phone(db: AsyncSession, lead: Lead, payload: dict) -> str:
    explicit = normalize_phone(str(payload.get("phone", "")))
    if explicit:
        return explicit
    numbers = await mobile_numbers_for_lead(db, lead.id)
    if not numbers:
        raise VoiceAgentError("No phone number on file for this lead")
    return numbers[0]


async def _authorized_destination(db: AsyncSession, user: User, lead: Lead | None, phone: str) -> Lead | None:
    """Reuse the manual communication destination guard for voice actions."""
    try:
        return await require_phone_recipient_access(db, user, lead.id if lead else None, phone, validate_identity=True)
    except HTTPException as exc:
        raise VoiceAgentError(str(exc.detail)) from exc


async def _send_sms(db: AsyncSession, user: User, payload: dict) -> dict:
    message = str(payload.get("message", "")).strip()
    lead_id = str(payload.get("lead_id", "")).strip()
    contact_name = str(payload.get("contact_name", "")).strip()
    lead: Lead | None = None
    if lead_id or contact_name:
        lead = await resolve_lead(db, user, payload)
        phone = await _lead_phone(db, lead, payload)
    else:
        phone = normalize_phone(str(payload.get("phone", "")))
    if not message or not phone:
        raise VoiceAgentError("phone and message are required")
    lead = await _authorized_destination(db, user, lead, phone)
    block = await campaign_block_reason(db, lead.id if lead else None, "sms", phone)
    if block:
        raise VoiceAgentError(block)
    try:
        engine = await phone_request("POST", "/send-sms", {"phone": phone, "message": message, "deviceMode": "selected"}, user_id=user.id)
    except PhoneEngineError as exc:
        raise VoiceAgentError(str(exc)) from exc
    if engine.get("ok") is False:
        raise VoiceAgentError(str(engine.get("error") or "Phone engine rejected the message"))
    await record_sms_acceptance(db, engine=engine, user_id=user.id, destination=phone, lead=lead)
    await db.commit()
    return {"phone": phone, "sent": False, "accepted_by_phone": True, "engine": engine}


async def _place_call(db: AsyncSession, user: User, payload: dict) -> dict:
    lead = await resolve_lead(db, user, payload)
    phone = await _lead_phone(db, lead, payload)
    await _authorized_destination(db, user, lead, phone)
    block = await campaign_block_reason(db, lead.id, "call", phone)
    if block:
        raise VoiceAgentError(block)
    try:
        engine = await phone_request("POST", "/call", {"phone": phone, "deviceMode": "selected"}, user_id=user.id)
    except PhoneEngineError as exc:
        raise VoiceAgentError(str(exc)) from exc
    if engine.get("ok") is False:
        raise VoiceAgentError(str(engine.get("error") or "Phone engine rejected the call"))
    call = await record_call_request(db, user_id=user.id, destination=phone,
                                     device_id=str(engine.get("deviceId") or ""), lead=lead, dial_attempt_id=engine.get("dialAttemptId"),
                                     bridge_connection_id=engine.get("_bridge_connection_id"))
    await db.commit()
    return {"lead_id": lead.id, "phone": phone, "calling": True, "call_id": call.id,
            "state": call.state, "engine": engine}


async def _send_whatsapp(db: AsyncSession, user: User, payload: dict) -> dict:
    lead = await resolve_lead(db, user, payload)
    message = str(payload.get("message", "")).strip()
    if not message:
        raise VoiceAgentError("message is required")
    phone = await _lead_phone(db, lead, payload)
    await _authorized_destination(db, user, lead, phone)
    block = await campaign_block_reason(db, lead.id, "whatsapp", phone)
    if block:
        raise VoiceAgentError(block)
    if not await is_whatsapp_linked(phone, user_id=user.id):
        raise VoiceAgentError("This number is not on WhatsApp")
    user = await authorize_voice_member(db, user.id)
    await _authorized_destination(db, user, lead, phone)
    try:
        result = await wa_request("POST", "/send", {"to": phone, "message": message}, user_id=user.id)
    except WaEngineError as exc:
        raise VoiceAgentError(str(exc)) from exc
    await record_whatsapp_acceptance(db, engine=result, user_id=user.id, destination=phone,
                                     body=message, lead=lead)
    await db.commit()
    return {"lead_id": lead.id, "phone": phone, "sent": False, "accepted": True, "result": result}


async def _start_cascade(db: AsyncSession, user: User, payload: dict) -> dict:
    lead = await resolve_lead(db, user, payload)
    try:
        run = await start_cascade_run(db, lead, triggered_by=user)
    except CascadeError as exc:
        raise VoiceAgentError(str(exc)) from exc
    return {"lead_id": lead.id, "cascade_run_id": run.id, "state": run.state}


async def _update_lead_status(db: AsyncSession, user: User, payload: dict) -> dict:
    lead = await resolve_lead(db, user, payload)
    lead = await db.scalar(select(Lead).where(Lead.id == lead.id).with_for_update().execution_options(populate_existing=True))
    if not lead or (not await lead_accessible(db, user, lead)):
        raise VoiceAgentError("Lead not found")
    try:
        await apply_manual_status(db, lead, str(payload.get("status", "")), user.id, source="voice")
    except StatusChangeError as exc:
        raise VoiceAgentError(str(exc)) from exc
    await db.commit()
    return {"lead_id": lead.id, "status": lead.status}


TOOL_REGISTRY: dict[str, ToolSpec] = {
    "search_leads": ToolSpec("search_leads", requires_confirmation=False, handler=_search_leads),
    "get_lead_summary": ToolSpec("get_lead_summary", requires_confirmation=False, handler=_get_lead_summary),
    "add_note": ToolSpec("add_note", requires_confirmation=False, handler=_add_note),
    "update_lead_status": ToolSpec("update_lead_status", requires_confirmation=False, handler=_update_lead_status),
    "send_sms": ToolSpec("send_sms", requires_confirmation=True, handler=_send_sms),
    "place_call": ToolSpec("place_call", requires_confirmation=True, handler=_place_call),
    "send_whatsapp": ToolSpec("send_whatsapp", requires_confirmation=True, handler=_send_whatsapp),
    "start_cascade": ToolSpec("start_cascade", requires_confirmation=True, handler=_start_cascade),
}


async def authorize_voice_member(db: AsyncSession, user_id: str) -> User:
    try:
        user = await refresh_member_authorization(db, user_id)
        return user
    except HTTPException as exc:
        raise VoiceAgentError(str(exc.detail)) from exc


async def dispatch_intent(db: AsyncSession, *, user: User, action_type: str, payload: dict, moment: datetime | None = None) -> dict:
    """Runs a safe/internal action immediately and returns its result, or —
    for anything that reaches a real lead — files a PendingAction and
    returns that instead of ever touching a real channel unconfirmed."""
    tool = TOOL_REGISTRY.get(action_type)
    if tool is None:
        raise VoiceAgentError(f"Unknown action: {action_type}")
    user = await authorize_voice_member(db, user.id)
    if not tool.requires_confirmation:
        result = await tool.handler(db, user, payload)
        return {"executed": True, "result": result}

    pending = PendingAction(user_id=user.id, action_type=action_type, payload_json=payload, created_at=moment or utcnow())
    db.add(pending)
    await db.commit()
    return {"executed": False, "pending_action_id": pending.id}


async def _claim_pending(db: AsyncSession, pending: PendingAction, *, claim_status: str, actor: User, moment: datetime) -> bool:
    """Atomically flips status away from "pending" at the database level, so
    two concurrent approve/decline calls for the same action can't both see
    "pending" and both proceed -- the loser's UPDATE matches zero rows."""
    result = await db.execute(
        update(PendingAction)
        .where(PendingAction.id == pending.id, PendingAction.status == "pending")
        .values(status=claim_status, resolved_by_user_id=actor.id, resolved_at=moment)
    )
    await db.commit()
    if result.rowcount != 1:
        return False
    await db.refresh(pending)
    return True


async def approve_pending_action(db: AsyncSession, pending_id: str, *, actor: User, moment: datetime | None = None) -> PendingAction:
    moment = moment or utcnow()
    pending = await db.get(PendingAction, pending_id)
    if pending is None:
        raise VoiceAgentError("Pending action not found")
    if pending.status != "pending":
        raise VoiceAgentError("Pending action was already resolved")
    actor = await authorize_voice_member(db, actor.id)
    if pending.user_id != actor.id:
        raise VoiceAgentError("This pending action belongs to another operator")
    tool = TOOL_REGISTRY.get(pending.action_type)
    if tool is None:
        raise VoiceAgentError(f"Unknown action: {pending.action_type}")
    if pending.user_id != actor.id:
        await authorize_voice_member(db, actor.id)
    if as_utc(pending.created_at) + CONFIRMATION_TTL <= as_utc(moment):
        if await _claim_pending(db, pending, claim_status="failed", actor=actor, moment=moment):
            pending.result_json = {"error": "Voice confirmation expired"}
            await db.commit()
        raise VoiceAgentError("Voice confirmation expired; issue the command again")
    if not await _claim_pending(db, pending, claim_status="approved", actor=actor, moment=moment):
        raise VoiceAgentError("Pending action was already resolved")
    try:
        owner = await authorize_voice_member(db, pending.user_id)
        result = await tool.handler(db, owner, pending.payload_json)
    except VoiceAgentError as exc:
        pending.status = "failed"
        pending.result_json = {"error": str(exc)}
        await db.commit()
        raise
    pending.status = "executed"
    pending.result_json = result
    await db.commit()
    return pending


async def decline_pending_action(db: AsyncSession, pending_id: str, *, actor: User, moment: datetime | None = None) -> PendingAction:
    moment = moment or utcnow()
    pending = await db.get(PendingAction, pending_id)
    if pending is None:
        raise VoiceAgentError("Pending action not found")
    if pending.status != "pending":
        raise VoiceAgentError("Pending action was already resolved")
    actor = await authorize_voice_member(db, actor.id)
    if pending.user_id != actor.id:
        raise VoiceAgentError("This pending action belongs to another operator")
    if not await _claim_pending(db, pending, claim_status="declined", actor=actor, moment=moment):
        raise VoiceAgentError("Pending action was already resolved")
    return pending
