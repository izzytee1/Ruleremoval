"""Durable automated-send reservations; never delete while a job can replay."""
from datetime import datetime, timezone
from sqlalchemy import CheckConstraint, DateTime, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column
from forge_backend.core.database import Base


class OutboundReservation(Base):
    __tablename__ = "outbound_reservations"
    organization_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    operation_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    scope: Mapped[str] = mapped_column(String(16), nullable=False)
    parent_id: Mapped[str] = mapped_column(String(36), nullable=False)
    item_id: Mapped[str] = mapped_column(String(36), nullable=False)
    channel: Mapped[str] = mapped_column(String(16), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="reserved")
    sender_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    sender_mailbox_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    provider_message_id: Mapped[str | None] = mapped_column(String(998), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    __table_args__ = (
        CheckConstraint("scope IN ('campaign','cascade','manual')", name="ck_outbound_scope"),
        CheckConstraint("channel IN ('call','sms','whatsapp','email')", name="ck_outbound_channel"),
        CheckConstraint("state IN ('reserved','recorded')", name="ck_outbound_state"),
        Index("ix_outbound_parent_state", "organization_id", "scope", "parent_id", "state"),
    )


class PrivateScheduleFence(Base):
    """Opaque rollback protection. Mail, provider IDs and actors are never stored here."""

    __tablename__ = "private_schedule_fences"
    organization_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    schedule_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
