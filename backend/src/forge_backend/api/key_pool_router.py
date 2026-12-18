"""Owner-only settings API for the cloud key pool."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.core.database import db_session
from forge_backend.models import User
from forge_backend.services.key_pool_manager import KeyPoolError, add_key, list_keys, remove_key, usage_summary
from .dependencies import owner_only

router = APIRouter(prefix="/api/v1/key-pool", tags=["key-pool"])


async def ensure_key_pool_schema(db: AsyncSession) -> None:
    """Check migrated tables without mutating the schema in an API request."""
    try:
        await db.execute(text("SELECT 1 FROM api_key_pool_entries LIMIT 1"))
        await db.execute(text("SELECT 1 FROM api_key_usage_events LIMIT 1"))
    except SQLAlchemyError as exc:
        raise HTTPException(503, "AI key storage is temporarily unavailable") from exc


class KeyIn(BaseModel):
    provider: str = Field(min_length=2, max_length=40)
    secret: str = Field(min_length=8, max_length=4000)
    label: str = Field(default="", max_length=120)

    @field_validator("provider")
    @classmethod
    def normalize_provider(cls, value: str) -> str:
        return value.strip().lower()


@router.get("")
async def get_keys(_: User = Depends(owner_only), db: AsyncSession = Depends(db_session), provider: str | None = None):
    await ensure_key_pool_schema(db)
    return await list_keys(db, provider)


@router.post("")
async def create_key(data: KeyIn, actor: User = Depends(owner_only), db: AsyncSession = Depends(db_session)):
    await ensure_key_pool_schema(db)
    try:
        return await add_key(db, provider=data.provider, secret=data.secret, label=data.label, added_by_user_id=actor.id)
    except KeyPoolError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.delete("/{key_id}")
async def delete_key(key_id: str, _: User = Depends(owner_only), db: AsyncSession = Depends(db_session)):
    await ensure_key_pool_schema(db)
    try:
        await remove_key(db, key_id)
    except KeyPoolError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"ok": True}


@router.get("/{key_id}/usage")
async def key_usage(key_id: str, _: User = Depends(owner_only), db: AsyncSession = Depends(db_session)):
    await ensure_key_pool_schema(db)
    return await usage_summary(db, key_id)
