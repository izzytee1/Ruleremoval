"""Lead scoring routes using shared team lead visibility."""
from __future__ import annotations

from forge_backend.services.lead_access import require_visible_lead_id
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.core.database import db_session
from forge_backend.models import Lead, User
from forge_backend.services.lead_scoring import get_score, score_and_persist, top_scored_leads
from .dependencies import current_user

router = APIRouter(prefix="/api/v1/lead-scoring", tags=["lead-scoring"])


class LeadScoreOut(BaseModel):
    lead_id: str
    total: float | int
    breakdown: dict | list | None = None
    formula_version: str | int | None = None
    computed_at: str


def score_payload(row, lead: Lead | None = None) -> dict:
    return {
        "lead_id": row.lead_id, "total": row.total, "breakdown": row.breakdown_json,
        "formula_version": row.formula_version, "computed_at": row.computed_at.isoformat(),
    }



@router.get("/top")
async def top(
    user: User = Depends(current_user), db: AsyncSession = Depends(db_session),
    limit: int = Query(default=50, ge=1, le=200),
):
    return await top_scored_leads(db, actor=user, limit=limit)


@router.get("/{lead_id}", response_model=LeadScoreOut)
async def read_score(lead_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    lead = await require_visible_lead_id(db, user, lead_id)
    row = await get_score(db, lead_id)
    if row is None:
        row = await score_and_persist(db, lead)
    return score_payload(row)


@router.post("/{lead_id}/recalculate", response_model=LeadScoreOut)
async def recalculate(lead_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    lead = await require_visible_lead_id(db, user, lead_id)
    row = await score_and_persist(db, lead)
    return score_payload(row)
