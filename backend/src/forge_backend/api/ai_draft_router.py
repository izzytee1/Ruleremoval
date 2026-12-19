"""Auto-reply AI draft routes: per-user autonomy mode, generating a draft
for an inbound message, and approving/editing/rejecting it."""
from __future__ import annotations

from forge_backend.services.lead_access import lead_accessible, lead_scope
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.core.database import db_session
from forge_backend.models import Lead, User
from forge_backend.models.ai_draft_entities import MODES, AiDraft
from forge_backend.services.auto_reply_drafts import DraftError, ProviderError, generate_draft, generate_preview, get_or_create_settings, resolve_draft, set_mode
from .dependencies import current_user

router = APIRouter(prefix="/api/v1/ai-drafts", tags=["ai-drafts"])


class DraftModeOut(BaseModel):
    user_id: str
    mode: str | None = None


class DraftPreviewOut(BaseModel):
    body: str
    subject: str


class DraftOut(BaseModel):
    id: str
    lead_id: str
    channel: str
    inbound_excerpt: str | None = None
    draft_body: str | None = None
    final_body: str | None = None
    provider: str | None = None
    status: str
    recommended_action: str | None = None
    created_at: str
    resolved_at: str | None = None


def draft_payload(draft: AiDraft) -> dict:
    return {
        "id": draft.id, "lead_id": draft.lead_id, "channel": draft.channel,
        "inbound_excerpt": draft.inbound_excerpt, "draft_body": draft.draft_body,
        "final_body": draft.final_body, "provider": draft.provider, "status": draft.status,
        "recommended_action": draft.recommended_action, "created_at": draft.created_at.isoformat(),
        "resolved_at": draft.resolved_at.isoformat() if draft.resolved_at else None,
    }


@router.get("/settings/me", response_model=DraftModeOut, response_model_exclude_none=True)
async def read_my_mode(user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    row = await get_or_create_settings(db, user.id)
    return {"user_id": row.user_id, "mode": row.mode}


class ModeIn(BaseModel):
    mode: str

    @field_validator("mode")
    @classmethod
    def valid_mode(cls, value: str) -> str:
        if value not in MODES:
            raise ValueError("Invalid mode")
        return value


@router.put("/settings/{user_id}", response_model=DraftModeOut, response_model_exclude_none=True)
async def write_mode(user_id: str, data: ModeIn, actor: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    try:
        row = await set_mode(db, actor, user_id, data.mode)
    except DraftError as exc:
        raise HTTPException(403, str(exc)) from exc
    return {"user_id": row.user_id, "mode": row.mode}


class GenerateDraftIn(BaseModel):
    lead_id: str
    channel: str
    inbound_text: str = Field(min_length=1, max_length=5000)

    @field_validator("channel")
    @classmethod
    def valid_channel(cls, value: str) -> str:
        if value not in {"sms", "email"}:
            raise ValueError("channel must be sms or email")
        return value

class PreviewIn(BaseModel):
    channel: str = Field(min_length=1, max_length=20)
    prompt: str = Field(min_length=1, max_length=12000)

@router.post("/preview", response_model=DraftPreviewOut)
async def preview(data: PreviewIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    try:
        body = await generate_preview(db, requested_by=user, channel=data.channel, prompt=data.prompt)
    except ProviderError as exc:
        raise HTTPException(503, str(exc)) from exc
    except DraftError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"body": body, "subject": ""}


@router.post("/generate", response_model=DraftOut)
async def create_draft(data: GenerateDraftIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    lead = await db.get(Lead, data.lead_id)
    if not lead:
        raise HTTPException(404, "Lead not found")
    try:
        draft = await generate_draft(db, lead=lead, channel=data.channel, inbound_text=data.inbound_text, requested_by=user)
    except ProviderError as exc:
        raise HTTPException(503, str(exc)) from exc
    except DraftError as exc:
        raise HTTPException(409, str(exc)) from exc
    return draft_payload(draft)


@router.get("/pending", response_model=list[DraftOut])
async def list_pending(user: User = Depends(current_user), db: AsyncSession = Depends(db_session), limit: int = Query(default=50, ge=1, le=200)):
    query = select(AiDraft, Lead).join(Lead, Lead.id == AiDraft.lead_id).where(AiDraft.status == "pending")
    query = query.where(lead_scope(user))
    rows = (await db.execute(query.order_by(AiDraft.created_at.desc()).limit(limit))).all()
    return [draft_payload(draft) for draft, _lead in rows]


class ResolveDraftIn(BaseModel):
    action: str
    edited_body: str | None = Field(default=None, max_length=5000)

    @field_validator("action")
    @classmethod
    def valid_action(cls, value: str) -> str:
        if value not in {"approve", "edit", "reject"}:
            raise ValueError("Invalid action")
        return value


@router.post("/{draft_id}/resolve", response_model=DraftOut)
async def resolve(draft_id: str, data: ResolveDraftIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    draft = await db.get(AiDraft, draft_id)
    if not draft:
        raise HTTPException(404, "Draft not found")
    try:
        row = await resolve_draft(db, draft_id, actor=user, action=data.action, edited_body=data.edited_body)
    except DraftError as exc:
        raise HTTPException(409, str(exc)) from exc
    return draft_payload(row)
