"""Lead scoring (CRM 09/10: "lead scoring — pure formula, no AI"). Own file,
own table, keyed off Lead by id only — entities.py is never touched, so a
score can be computed/stored without altering the Lead schema at all.
"""
from __future__ import annotations
from datetime import datetime, timezone
from sqlalchemy import DateTime, ForeignKey, Integer, JSON, String
from sqlalchemy.orm import Mapped, mapped_column
from forge_backend.core.database import Base

__all__ = ["LeadScore"]


def now() -> datetime:
    return datetime.now(timezone.utc)


class LeadScore(Base):
    __tablename__ = "lead_scores"
    lead_id: Mapped[str] = mapped_column(ForeignKey("leads.id"), primary_key=True)
    total: Mapped[int] = mapped_column(Integer, default=0, index=True)
    breakdown_json: Mapped[dict] = mapped_column(JSON, default=dict)
    formula_version: Mapped[str] = mapped_column(String(20), default="v1")
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
