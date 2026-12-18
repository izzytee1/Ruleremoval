from collections.abc import AsyncIterator
from datetime import datetime, timezone
from functools import lru_cache
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Session
from .config import settings
from .tenant_context import set_current_organization


class Base(DeclarativeBase):
    pass


def as_utc(value: datetime | None) -> datetime | None:
    """Read a stored timestamp back as timezone-aware UTC.

    PostgreSQL returns aware values for TIMESTAMP WITH TIME ZONE. Drivers
    without timezone support return naive ones, and arithmetic against
    datetime.now(timezone.utc) then raises. Stored timestamps are always
    written in UTC, so a naive value is simply labelled.
    """
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


_CONTEXT_KEYS = {
    "organization_id": "app.organization_id",
    "user_id": "app.user_id",
    "system_job": "app.system_job",
    "work_account_actor_id": "app.work_account_actor_id",
}


def _apply_session_context(sync_session: Session, connection) -> None:
    for info_key, setting_key in _CONTEXT_KEYS.items():
        value = str(sync_session.info.get(info_key) or "").strip()
        connection.execute(
            text("select set_config(:setting_key, :setting_value, true)"),
            {"setting_key": setting_key, "setting_value": value},
        )


@event.listens_for(Session, "after_begin")
def _reapply_context_after_begin(session: Session, _transaction, connection) -> None:
    if any(key in session.info for key in _CONTEXT_KEYS):
        _apply_session_context(session, connection)


async def set_request_context(
    session: AsyncSession,
    *,
    organization_id: str | None = None,
    user_id: str | None = None,
    system_job: bool | None = None,
    work_account_actor_id: str | None = None,
) -> None:
    """Bind tenant/auth identity to this AsyncSession and every later transaction."""
    if organization_id is not None:
        set_current_organization(organization_id)
        # Tenant work does not retain the broad pre-auth/system lookup flag.
        if system_job is None:
            system_job = False
    values = {
        "organization_id": organization_id,
        "user_id": user_id,
        "work_account_actor_id": work_account_actor_id,
        "system_job": "true" if system_job else ("false" if system_job is not None else None),
    }
    for key, value in values.items():
        if value is not None:
            session.sync_session.info[key] = value
    for info_key, setting_key in _CONTEXT_KEYS.items():
        if info_key not in session.sync_session.info:
            continue
        await session.execute(
            text("select set_config(:setting_key, :setting_value, true)"),
            {"setting_key": setting_key, "setting_value": str(session.sync_session.info.get(info_key) or "")},
        )


@lru_cache
def get_engine() -> AsyncEngine:
    connect_args = {"statement_cache_size": 0} if settings.database_url.startswith("postgresql+") else {}
    return create_async_engine(settings.database_url, pool_pre_ping=True, hide_parameters=True, connect_args=connect_args)


@lru_cache
def get_session_factory() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)


async def db_session() -> AsyncIterator[AsyncSession]:
    async with get_session_factory()() as session:
        yield session
