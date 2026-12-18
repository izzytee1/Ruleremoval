"""Pure-formula lead scoring (CRM 09/10 roadmap item, closed out here).

`compute_lead_score()` is a pure function — no DB, no AI, no network — so it
is trivially unit-testable and auditable: every point in the 0-100 total is
explained in `breakdown`. `score_and_persist()` is the only piece that
touches the database, and it does nothing but store what the pure function
already decided.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.core.database import as_utc
from forge_backend.models import Lead
from forge_backend.services.lead_access import lead_scope
from forge_backend.models.lead_scoring_entities import LeadScore

__all__ = ["FORMULA_VERSION", "LeadScoreResult", "compute_lead_score", "score_and_persist", "get_score", "top_scored_leads"]

FORMULA_VERSION = "v1"

REVENUE_BANDS = (
    (1_000_000, 35), (500_000, 30), (250_000, 25),
    (100_000, 18), (50_000, 12), (10_000, 6), (1, 3),
)
RECENCY_BANDS_HOURS = ((24, 20), (24 * 3, 16), (24 * 7, 12), (24 * 30, 6))
QUALITY_ISSUE_PENALTY = 3
QUALITY_ISSUE_PENALTY_CAP = 15
DUPLICATE_PENALTY = 10
FAVORITE_BOOST = 5


@dataclass(frozen=True)
class LeadScoreResult:
    total: int
    breakdown: dict[str, int] = field(default_factory=dict)
    excluded_reason: str | None = None


def _parse_money(value: str | None) -> int:
    # A range ("$50,000-100,000", a very ordinary way to record MCA/finance
    # revenue) used to fail Decimal parsing outright and read as 0 -- badly
    # under-scoring a real, high-revenue lead. Commas are thousands
    # separators (stripped, not treated as a token break); a hyphen is a
    # range separator, never a minus sign -- these figures are never
    # negative in this domain. Two figures average to one representative
    # amount instead of losing the value entirely.
    text = str(value or "").replace(",", "")
    tokens = re.sub(r"[^0-9.\-]", " ", text).replace("-", " ").split()
    amounts = []
    for token in tokens:
        try:
            amounts.append(Decimal(token))
        except InvalidOperation:
            continue
    if not amounts:
        return 0
    return int(sum(amounts) / len(amounts))


def _revenue_points(revenue_text: str | None) -> int:
    amount = _parse_money(revenue_text)
    for threshold, points in REVENUE_BANDS:
        if amount >= threshold:
            return points
    return 0


def _recency_points(last_activity_at: datetime | None, moment: datetime) -> int:
    aware = as_utc(last_activity_at)
    if aware is None:
        return 0
    age_hours = (moment - aware).total_seconds() / 3600
    if age_hours < 0:
        age_hours = 0
    for max_hours, points in RECENCY_BANDS_HOURS:
        if age_hours <= max_hours:
            return points
    return 0


def _documentation_points(lead: Lead) -> int:
    if lead.statements_json:
        return 20
    if (lead.statement_text or "").strip():
        return 10
    return 0


def compute_lead_score(lead: Lead, *, moment: datetime | None = None) -> LeadScoreResult:
    """0-100, or a hard 0 with `excluded_reason` set for a lead that should
    never be prioritized for outreach (opted out, do-not-engage, or closed
    out of the pipeline)."""
    moment = moment or datetime.now(timezone.utc)

    if lead.unsubscribed:
        return LeadScoreResult(total=0, excluded_reason="unsubscribed")
    if lead.do_not_engage:
        return LeadScoreResult(total=0, excluded_reason="do_not_engage")
    if lead.status in {"ignore", "closed"}:
        return LeadScoreResult(total=0, excluded_reason=f"status_{lead.status}")

    breakdown = {
        "revenue": _revenue_points(lead.revenue_text),
        "documentation": _documentation_points(lead),
        "recency": _recency_points(lead.last_activity_at, moment),
        "quality_penalty": -min(len(lead.quality_issues or []) * QUALITY_ISSUE_PENALTY, QUALITY_ISSUE_PENALTY_CAP),
        "duplicate_penalty": -DUPLICATE_PENALTY if lead.duplicate_candidates else 0,
        "favorite_boost": FAVORITE_BOOST if lead.favorite else 0,
    }
    total = max(0, min(100, sum(breakdown.values())))
    return LeadScoreResult(total=total, breakdown=breakdown)


async def score_and_persist(db: AsyncSession, lead: Lead, *, moment: datetime | None = None) -> LeadScore:
    result = compute_lead_score(lead, moment=moment)
    row = await db.get(LeadScore, lead.id)
    if row is None:
        row = LeadScore(lead_id=lead.id)
        db.add(row)
    row.total = result.total
    row.breakdown_json = dict(result.breakdown) | ({"excluded_reason": result.excluded_reason} if result.excluded_reason else {})
    row.formula_version = FORMULA_VERSION
    row.computed_at = moment or datetime.now(timezone.utc)
    await db.commit()
    return row


async def get_score(db: AsyncSession, lead_id: str) -> LeadScore | None:
    return await db.get(LeadScore, lead_id)


async def top_scored_leads(db: AsyncSession, *, owner_user_id: str | None = None, limit: int = 50, actor=None) -> list[dict]:
    query = select(LeadScore, Lead).join(Lead, Lead.id == LeadScore.lead_id).order_by(LeadScore.total.desc())
    if actor is not None:
        query = query.where(lead_scope(actor))
    if owner_user_id is not None:
        query = query.where(Lead.owner_user_id == owner_user_id)
    rows = (await db.execute(query.limit(limit))).all()
    return [{
        "lead_id": lead.id, "company_name": lead.company_name, "contact_name": lead.contact_name,
        "score": score.total, "breakdown": score.breakdown_json, "computed_at": score.computed_at.isoformat(),
    } for score, lead in rows]
