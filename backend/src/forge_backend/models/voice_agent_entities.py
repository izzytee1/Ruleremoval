"""Voice agent pending-actions confirmation tray (CRM 10 roadmap item). Own
file, one new table.
"""
from __future__ import annotations
from datetime import datetime, timezone
from uuid import uuid4
from sqlalchemy import DateTime, ForeignKey, JSON, String
from sqlalchemy.orm import Mapped, mapped_column
from forge_backend.core.database import Base

__all__ = ["PendingAction"]


def uid() -> str:
    return str(uuid4())


def now() -> datetime:
    return datetime.now(timezone.utc)


class PendingAction(Base):
    """One voice-agent action that reaches a real lead, held for human
    confirmation. Never a modal — this is the backing store for a
    "non-blocking pending actions tray"; the tray UI itself is a frontend
    concern this table just needs to exist for."""
    __tablename__ = "voice_pending_actions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    action_type: Mapped[str] = mapped_column(String(40), index=True)
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict)
    # pending | approved | declined | executed | failed
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    result_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
