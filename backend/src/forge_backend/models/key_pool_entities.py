"""API key pool models for provider rotation and usage tracking."""
from __future__ import annotations
from datetime import datetime, timezone
from uuid import uuid4
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from forge_backend.core.database import Base

__all__ = ["ApiKeyPoolEntry", "ApiKeyUsageEvent"]


def uid() -> str:
    return str(uuid4())


def now() -> datetime:
    return datetime.now(timezone.utc)


class ApiKeyPoolEntry(Base):
    """One credential for one provider. Secret is encrypted at rest with the
    same Fernet helper used for mailbox passwords (core/crypto.py), under its
    own label so a key leak in one store never exposes the other."""
    __tablename__ = "api_key_pool_entries"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    provider: Mapped[str] = mapped_column(String(40), index=True)
    label: Mapped[str] = mapped_column(String(120), default="")
    secret_encrypted: Mapped[str] = mapped_column(Text)
    # Fernet ciphertext is randomized per call (fresh IV/timestamp each time),
    # so two encryptions of the same plaintext never compare equal — a
    # deterministic hash is what dedup/uniqueness actually checks against.
    secret_hash: Mapped[str] = mapped_column(String(64), index=True)
    # First 4 and last 4 characters only, for display — never enough to
    # reconstruct the key, matching how a card-on-file UI shows a PAN.
    display_hint: Mapped[str] = mapped_column(String(24), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    added_by_user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    # Cooldown after a rate-limit/quota failure; the rotator skips this key
    # until this passes rather than needing a human to re-enable it.
    cooldown_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_failure_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    __table_args__ = (UniqueConstraint("provider", "secret_hash", name="uq_provider_secret_hash"),)


class ApiKeyUsageEvent(Base):
    """One call attributed to one key: quota/usage visibility and a switch
    log ("logs/notifies on every switch" from the agreed CRM 10 scope)."""
    __tablename__ = "api_key_usage_events"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    key_id: Mapped[str] = mapped_column(ForeignKey("api_key_pool_entries.id"), index=True)
    provider: Mapped[str] = mapped_column(String(40), index=True)
    event_type: Mapped[str] = mapped_column(String(24), index=True)  # "success" | "failure" | "rotated_in" | "rotated_out"
    detail: Mapped[str] = mapped_column(String(300), default="")
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
