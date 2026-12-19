"""Auto-send cascade routes: per-rep defaults, per-lead overrides, sender
identities, and starting/inspecting a run. Own router file — cascade never
touches api/router.py."""
from __future__ import annotations

from forge_backend.services.lead_access import require_visible_lead_id
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.core.database import db_session
from forge_backend.models import Lead, User
from forge_backend.models.cascade_entities import CascadeAttempt, CascadeRun, LeadCascadeSettings, SenderIdentity
from forge_backend.services.auto_send_cascade import (
    CascadeError,
    advance_cascade,
    cascade_state,
    get_or_create_lead_settings,
    get_or_create_user_settings,
    start_cascade,
    update_lead_settings,
    update_user_settings,
)
from forge_backend.models.outbound_entities import OutboundReservation
from forge_backend.services.email_sent_evidence import require_provider_sent_evidence
from forge_backend.services.outbound_reservations import operation_key, organization_for, record_outbound_send
from forge_backend.services.sending_policy import record_send
from .dependencies import current_user

router = APIRouter(prefix="/api/v1/cascade", tags=["cascade"])


class CascadeUserSettingsOut(BaseModel):
    user_id: str
    default_call_enabled: bool | None = None
    default_sms_enabled: bool | None = None
    default_whatsapp_enabled: bool | None = None
    default_email_enabled: bool | None = None
    after_call_disposition_enabled: bool | None = None


class CascadeLeadSettingsOut(BaseModel):
    lead_id: str
    enabled: bool
    call_enabled: bool
    sms_enabled: bool
    whatsapp_enabled: bool
    email_enabled: bool


class CascadeAttemptOut(BaseModel):
    channel: str
    target: str
    status: str
    reason: str | None = None
    attempted_at: str


class CascadeRunOut(BaseModel):
    id: str
    lead_id: str
    state: str
    outcome: str | None = None
    started_at: str
    completed_at: str | None = None
    attempts: list[CascadeAttemptOut]


class CascadeReconcileOut(BaseModel):
    id: str
    status: str
    sent_at: str | None = None


class SenderIdentityOut(BaseModel):
    id: str
    email_address: str
    display_name: str
    is_primary: bool


class OkOut(BaseModel):
    ok: bool


def user_settings_payload(row) -> dict:
    return {
        "user_id": row.user_id, "default_call_enabled": row.default_call_enabled,
        "default_sms_enabled": row.default_sms_enabled, "default_whatsapp_enabled": row.default_whatsapp_enabled,
        "default_email_enabled": row.default_email_enabled,
        "after_call_disposition_enabled": row.after_call_disposition_enabled,
    }


def lead_settings_payload(row: LeadCascadeSettings) -> dict:
    return {
        "lead_id": row.lead_id, "enabled": row.enabled, "call_enabled": row.call_enabled,
        "sms_enabled": row.sms_enabled, "whatsapp_enabled": row.whatsapp_enabled, "email_enabled": row.email_enabled,
    }



class UserSettingsIn(BaseModel):
    default_call_enabled: bool | None = None
    default_sms_enabled: bool | None = None
    default_whatsapp_enabled: bool | None = None
    default_email_enabled: bool | None = None
    after_call_disposition_enabled: bool | None = None


@router.get("/settings/me", response_model=CascadeUserSettingsOut, response_model_exclude_none=True)
async def read_my_settings(user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    return user_settings_payload(await get_or_create_user_settings(db, user.id))


@router.put("/settings/me", response_model=CascadeUserSettingsOut, response_model_exclude_none=True)
async def write_my_settings(data: UserSettingsIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    changes = data.model_dump(exclude_none=True)
    return user_settings_payload(await update_user_settings(db, user.id, **changes))


class LeadSettingsIn(BaseModel):
    enabled: bool | None = None
    call_enabled: bool | None = None
    sms_enabled: bool | None = None
    whatsapp_enabled: bool | None = None
    email_enabled: bool | None = None


@router.get("/leads/{lead_id}/settings", response_model=CascadeLeadSettingsOut)
async def read_lead_settings(lead_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    lead = await require_visible_lead_id(db, user, lead_id)
    return lead_settings_payload(await get_or_create_lead_settings(db, lead))


@router.put("/leads/{lead_id}/settings", response_model=CascadeLeadSettingsOut)
async def write_lead_settings(lead_id: str, data: LeadSettingsIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    lead = await require_visible_lead_id(db, user, lead_id)
    # Guarantees the settings row exists, so update_lead_settings below
    # (which only ever raises CascadeError for a missing row) cannot fail.
    await get_or_create_lead_settings(db, lead)
    changes = data.model_dump(exclude_none=True)
    row = await update_lead_settings(db, lead_id, **changes)
    return lead_settings_payload(row)


@router.post("/leads/{lead_id}/start", response_model=CascadeRunOut)
async def trigger_cascade(
    lead_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session),
    acting_for_user_id: str | None = Query(default=None),
):
    lead = await require_visible_lead_id(db, user, lead_id)
    acting_for = None
    if acting_for_user_id:
        acting_for = await db.get(User, acting_for_user_id)
        if not acting_for:
            raise HTTPException(422, "Acting-for user not found")
    try:
        run = await start_cascade(db, lead, user, acting_for=acting_for)
    except CascadeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return await cascade_state(db, run.id)


@router.get("/runs/{run_id}", response_model=CascadeRunOut)
async def read_run(run_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    run = await db.get(CascadeRun, run_id)
    if not run:
        raise HTTPException(404, "Cascade run not found")
    await require_visible_lead_id(db, user, run.lead_id)
    return await cascade_state(db, run_id)


@router.post("/runs/{run_id}/advance", response_model=CascadeRunOut)
async def advance_run(run_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    """Steps the run once immediately, instead of waiting for the periodic
    scheduler — useful for ops/testing, harmless in production since the
    scheduler's own tick is just this same call on a timer."""
    # Locked (not db.get()) so a concurrent trigger on the same run -- a
    # double-click, a retry, or the periodic scheduler's own tick landing at
    # the same moment -- waits for this one to finish and commit instead of
    # both reading the same pre-advance state and both really sending.
    run = await db.scalar(select(CascadeRun).where(CascadeRun.id == run_id).with_for_update())
    if not run:
        raise HTTPException(404, "Cascade run not found")
    await require_visible_lead_id(db, user, run.lead_id)
    result = await advance_cascade(db, run)
    if result.get("reason") == "permission_denied":
        raise HTTPException(403, result["detail"])
    return await cascade_state(db, run_id)


@router.post("/runs/{run_id}/attempts/{attempt_id}/reconcile-email", response_model=CascadeReconcileOut)
async def reconcile_cascade_email(run_id: str, attempt_id: str, user: User = Depends(current_user),
                                  db: AsyncSession = Depends(db_session)):
    run = await db.scalar(select(CascadeRun).where(CascadeRun.id == run_id).with_for_update())
    if not run or (user.role != "owner" and user.id not in {run.triggered_by_user_id, run.acting_for_user_id}):
        raise HTTPException(404, "Cascade run not found")
    lead = await require_visible_lead_id(db, user, run.lead_id)
    attempt = await db.scalar(select(CascadeAttempt).where(
        CascadeAttempt.id == attempt_id, CascadeAttempt.run_id == run_id,
        CascadeAttempt.channel == "email").with_for_update())
    if attempt is None:
        raise HTTPException(404, "Email attempt not found")
    if attempt.status not in {"accepted", "uncertain"}:
        raise HTTPException(409, "Email attempt is not awaiting reconciliation")
    key = operation_key("cascade", run.id, "email", "primary-email")
    reservation = await db.get(OutboundReservation, (organization_for(db), key))
    if (reservation is None or reservation.scope != "cascade" or reservation.channel != "email"
            or reservation.parent_id != run.id or reservation.item_id != run.id
            or not reservation.sender_user_id or not reservation.sender_mailbox_id
            or not reservation.provider_message_id):
        raise HTTPException(409, "The original email reservation is unavailable; outcome was not changed")
    sent_at = await require_provider_sent_evidence(
        db, user, mailbox_id=reservation.sender_mailbox_id, message_id=reservation.provider_message_id,
        recipient_address=attempt.target, reserved_at=reservation.created_at)
    # Confirm only the individually visible recipient, never sibling BCCs.
    await record_send(db, channel="email", user_id=reservation.sender_user_id,
                      destination=attempt.target, lead=lead, mailbox_id=reservation.sender_mailbox_id,
                      moment=sent_at)
    attempt.status = "sent"
    attempt.reason = None
    await record_outbound_send(db, key=reservation.operation_key)
    await db.commit()
    return {"id": attempt.id, "status": attempt.status, "sent_at": sent_at}


class SenderIdentityIn(BaseModel):
    email_address: str = Field(min_length=3, max_length=320)
    display_name: str = Field(default="", max_length=160)
    is_primary: bool = False


@router.get("/identities", response_model=list[SenderIdentityOut])
async def list_identities(user: User = Depends(current_user), db: AsyncSession = Depends(db_session), user_id: str | None = None):
    target = user.id
    if user_id and user_id != user.id:
        raise HTTPException(404, "Identity not found")
    rows = (await db.scalars(select(SenderIdentity).where(SenderIdentity.user_id == target).order_by(SenderIdentity.created_at))).all()
    return [{"id": r.id, "email_address": r.email_address, "display_name": r.display_name, "is_primary": r.is_primary} for r in rows]


@router.post("/identities", response_model=SenderIdentityOut)
async def add_identity(data: SenderIdentityIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session), user_id: str | None = None):
    target = user.id
    if user_id and user_id != user.id:
        raise HTTPException(404, "Identity not found")
    existing = await db.scalar(select(SenderIdentity).where(SenderIdentity.user_id == target, SenderIdentity.email_address == data.email_address.strip().lower()))
    if existing:
        raise HTTPException(409, "This identity is already added")
    if data.is_primary:
        for row in (await db.scalars(select(SenderIdentity).where(SenderIdentity.user_id == target))).all():
            row.is_primary = False
    row = SenderIdentity(user_id=target, email_address=data.email_address.strip().lower(), display_name=data.display_name.strip(), is_primary=data.is_primary)
    db.add(row)
    await db.commit()
    return {"id": row.id, "email_address": row.email_address, "display_name": row.display_name, "is_primary": row.is_primary}


@router.delete("/identities/{identity_id}", response_model=OkOut)
async def delete_identity(identity_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    row = await db.get(SenderIdentity, identity_id)
    if not row or row.user_id != user.id:
        raise HTTPException(404, "Identity not found")
    await db.delete(row)
    await db.commit()
    return {"ok": True}
