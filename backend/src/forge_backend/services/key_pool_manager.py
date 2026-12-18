"""Encrypted provider credentials, usage records and provider-directed retry timing."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.core.crypto import decrypt_api_key, encrypt_api_key
from forge_backend.core.database import as_utc
from forge_backend.models.key_pool_entities import ApiKeyPoolEntry, ApiKeyUsageEvent

__all__ = [
    "KeyPoolError",
    "NoAvailableKeyError",
    "ActiveKey",
    "add_key",
    "remove_key",
    "list_keys",
    "get_active_key",
    "report_success",
    "report_failure",
    "usage_summary",
]

class KeyPoolError(RuntimeError):
    pass


class NoAvailableKeyError(KeyPoolError):
    """Every key for this provider is inactive or cooling down."""


@dataclass(frozen=True)
class ActiveKey:
    id: str
    provider: str
    secret: str
    label: str


def _secret_hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _hint(secret: str) -> str:
    secret = secret.strip()
    if len(secret) <= 8:
        return "*" * len(secret)
    return f"{secret[:4]}...{secret[-4:]}"


def _public_state(row: ApiKeyPoolEntry) -> dict:
    return {
        "id": row.id,
        "provider": row.provider,
        "label": row.label,
        "display_hint": row.display_hint,
        "active": row.active,
        "cooldown_until": row.cooldown_until.isoformat() if row.cooldown_until else None,
        "consecutive_failures": row.consecutive_failures,
        "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
        "last_failure_reason": row.last_failure_reason,
        "created_at": row.created_at.isoformat(),
    }


async def add_key(db: AsyncSession, *, provider: str, secret: str, label: str, added_by_user_id: str) -> dict:
    provider = provider.strip().lower()
    secret = secret.strip()
    if not provider or not secret:
        raise KeyPoolError("Provider and key are required")
    secret_hash = _secret_hash(secret)
    existing = await db.scalar(select(ApiKeyPoolEntry).where(
        ApiKeyPoolEntry.provider == provider, ApiKeyPoolEntry.secret_hash == secret_hash,
    ))
    if existing:
        raise KeyPoolError("This key is already in the pool for this provider")
    row = ApiKeyPoolEntry(
        provider=provider, label=label.strip()[:120], secret_encrypted=encrypt_api_key(secret),
        secret_hash=secret_hash, display_hint=_hint(secret), added_by_user_id=added_by_user_id,
    )
    db.add(row)
    await db.flush()
    db.add(ApiKeyUsageEvent(key_id=row.id, provider=provider, event_type="rotated_in", detail="Key added to pool"))
    await db.commit()
    return _public_state(row)


async def remove_key(db: AsyncSession, key_id: str) -> None:
    row = await db.get(ApiKeyPoolEntry, key_id)
    if not row:
        raise KeyPoolError("Key not found")
    # api_key_usage_events.key_id is a plain (non-cascading) FK, so a key
    # with any real usage history -- or even the "rotated_out" event this
    # function used to log right before deleting its own subject -- could
    # never actually be removed: Postgres raised ForeignKeyViolationError
    # every time (confirmed live). Clear this key's usage log first; there's
    # no migration runner in this project to add ON DELETE CASCADE to the
    # existing constraint, so this is the fix that works without one.
    await db.execute(delete(ApiKeyUsageEvent).where(ApiKeyUsageEvent.key_id == row.id))
    await db.delete(row)
    await db.commit()


async def list_keys(db: AsyncSession, provider: str | None = None) -> list[dict]:
    query = select(ApiKeyPoolEntry).order_by(ApiKeyPoolEntry.provider, ApiKeyPoolEntry.created_at)
    if provider:
        query = query.where(ApiKeyPoolEntry.provider == provider.strip().lower())
    rows = (await db.scalars(query)).all()
    return [_public_state(row) for row in rows]


async def get_active_key(db: AsyncSession, provider: str, *, moment: datetime | None = None) -> ActiveKey:
    """The least-recently-used, non-cooling-down key for this provider.

    Least-recently-used spreads load evenly across the pool instead of
    hammering the first key added until it fails.
    """
    moment = moment or datetime.now(timezone.utc)
    provider = provider.strip().lower()
    candidates = (await db.scalars(
        select(ApiKeyPoolEntry)
        .where(ApiKeyPoolEntry.provider == provider, ApiKeyPoolEntry.active.is_(True))
        .order_by(ApiKeyPoolEntry.last_used_at.is_(None).desc(), ApiKeyPoolEntry.last_used_at)
    )).all()
    for row in candidates:
        cooldown_until = as_utc(row.cooldown_until)
        if cooldown_until is None or cooldown_until <= moment:
            secret = decrypt_api_key(row.secret_encrypted)
            if not secret:
                continue
            return ActiveKey(id=row.id, provider=provider, secret=secret, label=row.label)
    raise NoAvailableKeyError(f"No available {provider} key — every key is inactive or cooling down")


async def report_success(db: AsyncSession, key_id: str, *, moment: datetime | None = None) -> None:
    row = await db.get(ApiKeyPoolEntry, key_id)
    if not row:
        return
    row.last_used_at = moment or datetime.now(timezone.utc)
    row.consecutive_failures = 0
    row.last_failure_reason = None
    # A success from an already-running request cannot shorten a provider's
    # still-active Retry-After instruction on a concurrent request.
    if row.cooldown_until is not None and as_utc(row.cooldown_until) <= row.last_used_at:
        row.cooldown_until = None
    db.add(ApiKeyUsageEvent(key_id=row.id, provider=row.provider, event_type="success"))
    await db.commit()


def provider_retry_until(error: Exception, moment: datetime) -> datetime | None:
    """Only honor explicit provider timing, never infer a lock from failure counts."""
    current = error
    while current is not None and not isinstance(current, HTTPError):
        current = current.__cause__
    if not isinstance(current, HTTPError) or current.code not in {429, 503}:
        return None
    value = current.headers.get("Retry-After") if current.headers else None
    if not value:
        return None
    try:
        if value.strip().isdigit():
            until = moment + timedelta(seconds=int(value.strip()))
        else:
            until = as_utc(parsedate_to_datetime(value))
        return until if until and until > moment else None
    except (ValueError, TypeError, OverflowError):
        return None


async def report_failure(db: AsyncSession, key_id: str, reason: str | Exception, *, moment: datetime | None = None) -> None:
    """Record a failure; keep only a provider-directed Retry-After delay."""
    moment = moment or datetime.now(timezone.utc)
    row = await db.get(ApiKeyPoolEntry, key_id)
    if not row:
        return
    detail = str(reason)[:300]
    row.consecutive_failures += 1
    row.last_failure_reason = detail
    row.last_used_at = moment
    retry_until = provider_retry_until(reason, moment) if isinstance(reason, Exception) else None
    previous = as_utc(row.cooldown_until)
    if retry_until and (previous is None or retry_until > previous):
        row.cooldown_until = retry_until
    elif previous is not None and previous <= moment:
        row.cooldown_until = None
    db.add(ApiKeyUsageEvent(key_id=row.id, provider=row.provider, event_type="failure", detail=detail))
    await db.commit()


async def usage_summary(db: AsyncSession, key_id: str, *, limit: int = 50) -> list[dict]:
    rows = (await db.scalars(
        select(ApiKeyUsageEvent).where(ApiKeyUsageEvent.key_id == key_id)
        .order_by(ApiKeyUsageEvent.occurred_at.desc()).limit(limit)
    )).all()
    return [{"event_type": r.event_type, "detail": r.detail, "occurred_at": r.occurred_at.isoformat()} for r in rows]
