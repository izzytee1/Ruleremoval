"""Auto-reply AI drafts (CRM 10 roadmap item). Own file: two new tables,
nothing added to entities.py.
"""
from __future__ import annotations
from datetime import datetime, timezone
from uuid import uuid4
from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from forge_backend.core.database import Base

__all__ = ["AiDraftSettings", "AiDraft"]

DRAFT_ONLY = "draft_only"
AUTO_LOW_STAKES = "auto_low_stakes"
AUTONOMOUS = "autonomous"
MODES = {DRAFT_ONLY, AUTO_LOW_STAKES, AUTONOMOUS}


def uid() -> str:
    return str(uuid4())


def now() -> datetime:
    return datetime.now(timezone.utc)


class AiDraftSettings(Base):
    """Per-user autonomy level. Default for everyone, including Owner, is
    draft_only — a rep can never move themselves off it; only Owner can raise
    a rep's own mode (services/auto_reply_drafts.set_mode enforces this)."""
    __tablename__ = "ai_draft_settings"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    mode: Mapped[str] = mapped_column(String(20), default=DRAFT_ONLY)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class AiDraft(Base):
    __tablename__ = "ai_drafts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    lead_id: Mapped[str] = mapped_column(ForeignKey("leads.id"), index=True)
    requested_by_user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    channel: Mapped[str] = mapped_column(String(16), index=True)  # sms | email
    inbound_excerpt: Mapped[str] = mapped_column(Text, default="")
    draft_body: Mapped[str] = mapped_column(Text)
    final_body: Mapped[str | None] = mapped_column(Text, nullable=True)
    provider: Mapped[str] = mapped_column(String(40), default="")
    # pending | approved | edited | rejected
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    # auto_send_eligible | needs_approval — a recommendation only; nothing in
    # this module actually sends a message, see services/auto_reply_drafts.py.
    recommended_action: Mapped[str] = mapped_column(String(24), default="needs_approval")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
