from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket
from pydantic import BaseModel, ConfigDict, Field

from forge_backend.api.dependencies import current_user
from forge_backend.models import User
from sqlalchemy.ext.asyncio import AsyncSession
from forge_backend.core.database import db_session
from forge_backend.services.lead_access import hidden_phone_numbers, phone_row_visible
from forge_backend.services.phone_engine import PhoneEngineError, phone_request, target_phone_device
from forge_backend.services.bridge_registry import serve_relay

router = APIRouter(prefix="/api/v1/phone", tags=["phone"])

async def _call(method: str, path: str, *, payload: dict | None = None, query: dict | None = None,
                user: User, shared_device: bool = False) -> dict:
    route = {"user_id": user.id}
    if shared_device:
        route["shared_device"] = True
    try:
        result = await phone_request(method, path, payload, query, **route)
    except PhoneEngineError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if result.get("ok") is False:
        raise HTTPException(status_code=502, detail=result.get("error") or "Phone engine request failed")
    return result



async def _history(method, path, kind, user, db, query=None):
    device_id = target_phone_device(None, query)
    result = await _call(method, path, query=query, user=user, shared_device=device_id is not None)
    if device_id is not None:
        # Native refreshes can return cached rows from other phones on the
        # same PC. Only the requested handset may supply selected history.
        if result.get("ok") is not True or result.get("deviceId") != device_id:
            raise HTTPException(502, "The selected phone did not confirm the refresh")
        result = {k: v for k, v in result.items() if k not in ("_bridge_user_id", "_bridge_connection_id")}
        if isinstance(result.get(kind), list):
            result[kind] = [row for row in result[kind] if isinstance(row, dict) and row.get("deviceId") == device_id]
            if "count" in result:
                result["count"] = len(result[kind])
    if user.role == "owner":
        return result
    hidden = await hidden_phone_numbers(db, user)
    rows = result.get(kind)
    # Return only the intended collection, not raw bridge metadata or totals.
    safe = {"ok": result.get("ok") is not False}
    if isinstance(rows, list):
        safe[kind] = [row for row in rows if isinstance(row, dict) and phone_row_visible(row, kind, hidden)]
    if isinstance(result.get("deviceId"), str):
        safe["deviceId"] = result["deviceId"]
    return safe


class PhoneRefreshIn(BaseModel):
    device_mode: str | None = Field(default=None, max_length=256)


class PhoneEngineOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    ok: bool | None = None
    error: str | None = None
    deviceId: str | None = None
    devices: list[dict] | None = None
    messages: list[dict] | None = None
    contacts: list[dict] | None = None
    calls: list[dict] | None = None
    count: int | None = None


@router.get("/health", response_model=PhoneEngineOut, response_model_exclude_none=True)
async def phone_health(user: User = Depends(current_user)):
    return await _call("GET", "/health", user=user)


@router.get("/devices", response_model=PhoneEngineOut, response_model_exclude_none=True)
async def phone_devices(user: User = Depends(current_user)):
    return await _call("GET", "/devices", user=user)


@router.post("/devices/refresh", response_model=PhoneEngineOut, response_model_exclude_none=True)
async def phone_refresh_devices(user: User = Depends(current_user)):
    return await _call("POST", "/refresh-devices", user=user)


@router.get("/messages", response_model=PhoneEngineOut, response_model_exclude_none=True)
async def phone_messages(limit: int = Query(default=250, ge=1, le=500), user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    return await _history("GET", "/messages", "messages", user, db, {"limit": limit})


@router.post("/messages/refresh", response_model=PhoneEngineOut, response_model_exclude_none=True)
async def phone_refresh_messages(data: PhoneRefreshIn, limit: int = Query(default=250, ge=1, le=500), user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    return await _history("POST", "/refresh-inbox", "messages", user, db, {"limit": limit, "device": data.device_mode})


@router.get("/contacts", response_model=PhoneEngineOut, response_model_exclude_none=True)
async def phone_contacts(user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    return await _history("GET", "/contacts", "contacts", user, db)


@router.post("/contacts/refresh", response_model=PhoneEngineOut, response_model_exclude_none=True)
async def phone_refresh_contacts(data: PhoneRefreshIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    return await _history("POST", "/refresh-contacts", "contacts", user, db, {"device": data.device_mode})


@router.get("/calls", response_model=PhoneEngineOut, response_model_exclude_none=True)
async def phone_calls(user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    return await _history("GET", "/calls", "calls", user, db)


@router.post("/calls/refresh", response_model=PhoneEngineOut, response_model_exclude_none=True)
async def phone_refresh_calls(data: PhoneRefreshIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    return await _history("POST", "/refresh-calls", "calls", user, db, {"device": data.device_mode})


# The local phone-engine bridge connects here when it cannot be reached the
# other way around (a cloud-hosted backend, the bridge behind NAT). It
# authenticates with the representative's ordinary signed CRM session.
@router.websocket("/relay")
async def phone_relay_socket(websocket: WebSocket):
    await serve_relay(websocket, "phone")

