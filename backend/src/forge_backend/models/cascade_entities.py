"""Per-lead multi-channel auto-send cascade models."""
from __future__ import annotations
from datetime import datetime, timezone
from uuid import uuid4
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from forge_backend.core.database import Base

__all__ = ["CascadeUserSettings", "LeadCascadeSettings", "SenderIdentity", "CascadeRun", "CascadeAttempt"]


def uid() -> str:
    return str(uuid4())


def now() -> datetime:
    return datetime.now(timezone.utc)


class CascadeUserSettings(Base):
    """A rep's own defaults, applied when a lead's cascade settings are first
    created ("auto-send channel defaults, all checked, per-lead expand/
    collapse to override" from the agreed CRM 10 scope)."""
    __tablename__ = "cascade_user_settings"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    default_call_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    default_sms_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    default_whatsapp_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    default_email_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # "New after-call disposition popup, off by default, separate toggle
    # from auto-send" — this is the backend flag a future UI reads to decide
    # whether to show that popup; the popup itself is a frontend concern.
    after_call_disposition_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class LeadCascadeSettings(Base):
    """Per-lead master switch plus per-channel opt-ins. `enabled` is always
    False until a human turns it on for this lead — the cascade is manual-
    trigger only, never automatic on view/open, per the agreed scope."""
    __tablename__ = "lead_cascade_settings"
    lead_id: Mapped[str] = mapped_column(ForeignKey("leads.id"), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    call_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    sms_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    whatsapp_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    email_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class SenderIdentity(Base):
    """One of a rep's sending email identities. Owner manages every rep's
    identities and may send on their behalf (logged via CascadeRun's
    acting_for_user_id, never silently)."""
    __tablename__ = "sender_identities"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    email_address: Mapped[str] = mapped_column(String(320))
    display_name: Mapped[str] = mapped_column(String(160), default="")
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    __table_args__ = (UniqueConstraint("user_id", "email_address", name="uq_identity_per_user"),)


class CascadeRun(Base):
    """One manually-triggered cascade against one lead."""
    __tablename__ = "cascade_runs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    lead_id: Mapped[str] = mapped_column(ForeignKey("leads.id"), index=True)
    triggered_by_user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    # Set only when Owner explicitly sends on a rep's behalf — logged, never implicit.
    acting_for_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    # calling -> texting -> whatsapp -> emailing -> done
    state: Mapped[str] = mapped_column(String(20), default="calling", index=True)
    call_index: Mapped[int] = mapped_column(Integer, default=0)
    active_call_session_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # None while running; otherwise one of: connected, do_not_engage,
    # exhausted (every enabled channel tried, nobody answered), no_channels_enabled.
    outcome: Mapped[str | None] = mapped_column(String(24), nullable=True, index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CascadeAttempt(Base):
    """One real action the cascade took (or explicitly skipped) — the audit
    trail behind the "pending/skipped contact points get a badge" behavior."""
    __tablename__ = "cascade_attempts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    run_id: Mapped[str] = mapped_column(ForeignKey("cascade_runs.id"), index=True)
    channel: Mapped[str] = mapped_column(String(16), index=True)  # call | sms | whatsapp | email
    target: Mapped[str] = mapped_column(String(320))
    status: Mapped[str] = mapped_column(String(16), index=True)  # sent | in_progress | skipped | failed
    reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    call_session_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
