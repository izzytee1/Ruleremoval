"""Durable at-most-one automated dispatch attempt per operation key, for automated or explicitly keyed manual sends.

Reserve on a separate connection before calling a provider. Record the
result in the business transaction. If that transaction rolls back, the
reservation survives and recovery can identify the affected job. This is
not exactly-once delivery: even an unsent reserved operation needs review.
"""
from datetime import datetime, timezone
from hashlib import sha256
import json
from sqlalchemy import insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from forge_backend.models import OutboundReservation

UNCERTAIN_REASON = "Send outcome requires reconciliation; automatic retry blocked."


def operation_key(scope: str, job_id: str, channel: str, step: str = "") -> str:
    return sha256(json.dumps([scope, job_id, channel, step], separators=(",", ":")).encode()).hexdigest()


def organization_for(db: AsyncSession) -> str:
    # Use the authenticated/scheduler session identity, not a request body or
    # ambient context variable. A missing tenant must block dispatch.
    organization_id = db.info.get("organization_id")
    if not organization_id:
        raise RuntimeError("Organization context is required for outbound sending")
    return organization_id


def reservation_values(organization_id: str, key: str, channel: str, *, scope: str, parent_id: str, item_id: str):
    if not organization_id or not key or not parent_id or not item_id or scope not in {"campaign", "cascade", "manual"} or channel not in {"call", "sms", "whatsapp", "email"}:
        raise ValueError("Invalid outbound reservation identity")
    return dict(organization_id=organization_id, operation_key=key, scope=scope, parent_id=parent_id,
                item_id=item_id, channel=channel, state="reserved", created_at=datetime.now(timezone.utc))


def reservation_insert(organization_id: str, key: str, channel: str, *, scope: str, parent_id: str, item_id: str):
    return insert(OutboundReservation).values(**reservation_values(organization_id, key, channel, scope=scope, parent_id=parent_id, item_id=item_id))


def unresolved_query(organization_id: str, scope: str, parent_id: str):
    return select(OutboundReservation).where(OutboundReservation.organization_id == organization_id,
        OutboundReservation.scope == scope, OutboundReservation.parent_id == parent_id,
        OutboundReservation.state == "reserved").order_by(OutboundReservation.created_at, OutboundReservation.operation_key).limit(1)


def recorded_statement(organization_id: str, key: str):
    return update(OutboundReservation).where(OutboundReservation.organization_id == organization_id,
        OutboundReservation.operation_key == key, OutboundReservation.state == "reserved").values(state="recorded")


async def unresolved_outbound_send(db: AsyncSession, *, scope: str, parent_id: str, item_id: str | None = None) -> OutboundReservation | None:
    query = unresolved_query(organization_for(db), scope, parent_id)
    if item_id is not None:
        query = query.where(OutboundReservation.item_id == item_id)
    return await db.scalar(query)


async def park_uncertain_campaign_jobs(db: AsyncSession, campaign_id: str, recipient_model) -> int:
    """Caller holds the campaign lock; only affected pending jobs become uncertain."""
    reserved = select(OutboundReservation.item_id).where(
        OutboundReservation.organization_id == organization_for(db),
        OutboundReservation.scope == "campaign", OutboundReservation.parent_id == campaign_id,
        OutboundReservation.state == "reserved")
    values = dict(status="uncertain", failure_reason=UNCERTAIN_REASON, scheduled_for=None)
    if hasattr(recipient_model, "sender_mailbox_id"):
        # The business transaction may have rolled back after SMTP was invoked.
        # Restore only exact, durable reservation metadata, never the current rotation slot.
        reservation = select(OutboundReservation).where(
            OutboundReservation.organization_id == organization_for(db),
            OutboundReservation.scope == "campaign", OutboundReservation.parent_id == campaign_id,
            OutboundReservation.item_id == recipient_model.id, OutboundReservation.channel == "email",
            OutboundReservation.state == "reserved")
        from sqlalchemy import func
        for field, column in (("sender_user_id", OutboundReservation.sender_user_id),
                              ("sender_mailbox_id", OutboundReservation.sender_mailbox_id),
                              ("message_id", OutboundReservation.provider_message_id)):
            value = reservation.with_only_columns(column).correlate(recipient_model).limit(1).scalar_subquery()
            values[field] = func.coalesce(value, getattr(recipient_model, field))
    result = await db.execute(update(recipient_model).where(
        recipient_model.campaign_id == campaign_id, recipient_model.status == "pending",
        recipient_model.id.in_(reserved)).values(**values))
    return result.rowcount


async def reserve_outbound_group(db: AsyncSession, *, jobs: list[tuple[str, str]], channel: str, scope: str, parent_id: str,
                                 sender_user_id: str | None = None, sender_mailbox_id: str | None = None,
                                 provider_message_id: str | None = None) -> set[str]:
    """Commit all new reservations in one transaction before any grouped provider call."""
    if not jobs:
        return set()
    organization_id = organization_for(db)
    if not isinstance(db.bind, AsyncEngine):
        raise RuntimeError("Outbound sending requires an independent database connection")
    if db.bind.dialect.name != "postgresql":
        raise RuntimeError("Durable outbound sending requires PostgreSQL; SQLite cannot support independent concurrent writes")
    values = [dict(reservation_values(organization_id, key, channel, scope=scope, parent_id=parent_id, item_id=item_id),
                   sender_user_id=sender_user_id, sender_mailbox_id=sender_mailbox_id, provider_message_id=provider_message_id)
              for key, item_id in jobs]
    async with AsyncSession(bind=db.bind, expire_on_commit=False, info=dict(db.info)) as reservation_db:
        statement = pg_insert(OutboundReservation).values(values).on_conflict_do_nothing(
            index_elements=["organization_id", "operation_key"]).returning(OutboundReservation.operation_key)
        keys = set((await reservation_db.scalars(statement)).all())
        await reservation_db.commit()
        return keys


async def reserve_outbound_send(db: AsyncSession, *, key: str, channel: str, scope: str, parent_id: str, item_id: str) -> bool:
    return key in await reserve_outbound_group(db, jobs=[(key, item_id)], channel=channel, scope=scope, parent_id=parent_id)


async def record_outbound_send(db: AsyncSession, *, key: str) -> None:
    # Commit this together with the business outcome, never in a separate
    # transaction. A failure leaves the independently committed reservation.
    result = await db.execute(recorded_statement(organization_for(db), key))
    if result.rowcount != 1:
        raise RuntimeError("Outbound send reservation could not be recorded")
