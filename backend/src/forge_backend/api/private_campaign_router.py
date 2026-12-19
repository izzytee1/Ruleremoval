"""Private scheduled campaigns. The mail provider is the only job store."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.api.dependencies import current_user, require_lead_access
from forge_backend.core.database import db_session
from forge_backend.models import LeadContactIdentity, Mailbox, User
from forge_backend.services.lead_identity import campaign_block_reason, normalize_email
from forge_backend.services.mailbox_access import company_mailbox_scope, personal_email_scope
from forge_backend.services.private_campaigns import (locked_private_mailbox, save_private_schedule, scheduled_view, verify_schedule_fence)
from forge_backend.services.private_schedule_store import get_private_schedule, list_private_schedules

router = APIRouter(prefix="/api/v1/mailboxes", tags=["private-campaigns"])


class PrivateScheduleGroup(BaseModel):
    lead_id: str = Field(min_length=1, max_length=128)
    addresses: list[str] = Field(min_length=1)


class PrivateScheduleIn(BaseModel):
    request_id: UUID
    groups: list[PrivateScheduleGroup] = Field(min_length=1)
    subject: str = Field(min_length=1, max_length=998)
    body: str = Field(min_length=1)
    start_at: datetime
    interval_seconds: int = Field(default=0, ge=0, le=2147483647)


class PrivateScheduleAction(BaseModel):
    action: str


class PrivateAccountOut(BaseModel):
    id: str
    label: str


class PrivateScheduleOut(BaseModel):
    id: str
    state: str
    next_at: str | None = None
    groups: int
    attempted: int
    accepted: int
    partial: int
    uncertain: int
    failed: int


async def _lead_targets(db: AsyncSession, user: User, group: PrivateScheduleGroup) -> dict:
    lead = await require_lead_access(db, user, group.lead_id)
    if lead is None:
        raise HTTPException(404, "Lead not found")
    identities = (await db.scalars(select(LeadContactIdentity).where(
        LeadContactIdentity.lead_id == lead.id, LeadContactIdentity.kind == "email",
    ).order_by(LeadContactIdentity.is_primary.desc(), LeadContactIdentity.id))).all()
    selected = {normalize_email(address) for address in group.addresses}
    if not selected or not all(selected):
        raise HTTPException(422, "Choose valid lead email addresses")
    if not selected.issubset({normalize_email(row.normalized_value) for row in identities}):
        raise HTTPException(422, "Choose email addresses belonging to the selected lead")
    addresses = []
    for row in identities:
        email = normalize_email(row.normalized_value)
        if email in selected and email not in addresses and not await campaign_block_reason(db, lead.id, "email", email):
            addresses.append(email)
    if not addresses:
        raise HTTPException(422, "A selected lead has no eligible email addresses")
    return {"lead_id": lead.id, "addresses": addresses}


@router.get("/private-schedules/accounts", response_model=list[PrivateAccountOut])
async def connected_private_accounts(response: Response, user: User = Depends(current_user),
                                     db: AsyncSession = Depends(db_session)):
    response.headers["Cache-Control"] = "no-store"
    if getattr(user, "_forge_work_actor_id", None):
        return []
    rows = (await db.scalars(select(Mailbox).where(
        ~company_mailbox_scope(), Mailbox.owner_user_id == user.id, Mailbox.enabled.is_(True),
        Mailbox.imap_host != "", Mailbox.imap_use_ssl.is_(True), Mailbox.send_only.is_(False),
        Mailbox.smtp_host != "", or_(Mailbox.smtp_port == 465, Mailbox.smtp_use_tls.is_(True)),
        personal_email_scope(user),
    ).order_by(Mailbox.display_name))).all()
    return [{"id": m.id, "label": m.display_name or m.email_address} for m in rows]


@router.post("/{mailbox_id}/private-schedules", response_model=PrivateScheduleOut)
async def create_private_schedule(mailbox_id: str, data: PrivateScheduleIn, response: Response,
                                  user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    response.headers["Cache-Control"] = "no-store"
    mailbox = await locked_private_mailbox(db, user, mailbox_id)
    if data.start_at.tzinfo is None or data.start_at.utcoffset() is None:
        raise HTTPException(422, "Include a time zone for the start time")
    if any(ch in data.subject for ch in "\r\n\x00") or not data.subject.strip() or not data.body.strip():
        raise HTTPException(422, "Enter a valid subject and message")
    job_id = str(data.request_id)
    fingerprint = sha256(json.dumps(data.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    existing = await get_private_schedule(mailbox, user, job_id)
    if existing is not None:
        await verify_schedule_fence(db, mailbox, user, existing)
        if existing["payload"].get("request_digest") != fingerprint:
            raise HTTPException(409, "This scheduling request already exists; review its status before creating another")
        return scheduled_view(existing)
    if data.start_at <= datetime.now(timezone.utc):
        raise HTTPException(422, "Choose a future start time")
    subject = data.subject.strip()
    group_rows = []
    seen = set()
    for group in data.groups:
        targets = await _lead_targets(db, user, group)
        if targets["lead_id"] in seen:
            raise HTTPException(422, "Select each lead only once")
        seen.add(targets["lead_id"])
        try:
            due = data.start_at.astimezone(timezone.utc) + timedelta(seconds=len(group_rows) * data.interval_seconds)
        except (OverflowError, ValueError):
            raise HTTPException(422, "The campaign time is out of range") from None
        group_rows.append({**targets, "due": due.isoformat(), "status": "pending"})
    record = await save_private_schedule(db, mailbox, user, job_id, {
        "state": "scheduled", "request_digest": fingerprint, "subject": subject, "body": data.body,
        "interval_seconds": data.interval_seconds, "groups": group_rows,
    }, expected_revision=None)
    mailbox.private_schedule_enabled = True
    await db.commit()
    return scheduled_view(record)


@router.get("/{mailbox_id}/private-schedules", response_model=list[PrivateScheduleOut])
async def get_private_schedules(mailbox_id: str, response: Response,
                                user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    response.headers["Cache-Control"] = "no-store"
    mailbox = await locked_private_mailbox(db, user, mailbox_id)
    result = []
    for row in await list_private_schedules(mailbox, user):
        view = scheduled_view(row)
        try:
            await verify_schedule_fence(db, mailbox, user, row)
        except HTTPException:
            view["state"] = "unavailable"
        result.append(view)
    return result


@router.post("/{mailbox_id}/private-schedules/{job_id}/state", response_model=PrivateScheduleOut)
async def change_private_schedule(mailbox_id: str, job_id: str, data: PrivateScheduleAction, response: Response,
                                  user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    response.headers["Cache-Control"] = "no-store"
    mailbox = await locked_private_mailbox(db, user, mailbox_id)
    record = await get_private_schedule(mailbox, user, job_id)
    if not record:
        raise HTTPException(404, "Scheduled campaign not found")
    state = record["payload"]["state"]
    transitions = {("scheduled", "pause"): "paused", ("paused", "resume"): "scheduled",
                   ("scheduled", "stop"): "cancelled", ("paused", "stop"): "cancelled"}
    next_state = transitions.get((state, data.action))
    if not next_state:
        raise HTTPException(409, "This campaign cannot make that change")
    payload = {**record["payload"], "state": next_state}
    if next_state == "cancelled":
        payload["groups"] = [{**group, "status": "cancelled" if group["status"] == "pending" else group["status"]}
                             for group in payload["groups"]]
    changed = await save_private_schedule(db, mailbox, user, record["id"], payload, expected_revision=record["revision"])
    if next_state == "scheduled":
        mailbox.private_schedule_enabled = True
    await db.commit()
    return scheduled_view(changed)
