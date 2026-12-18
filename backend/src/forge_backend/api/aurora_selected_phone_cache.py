"""Display-only, tenant-scoped snapshot of the selected Aurora phone cache."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re

from pydantic import BaseModel, Field
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.api.dependencies import current_user
from forge_backend.core.config import settings
from forge_backend.core.database import db_session
from forge_backend.models import User
from forge_backend.services.lead_access import hidden_phone_numbers, phone_row_visible
from forge_backend.services.phone_engine import PhoneEngineError, phone_request
from forge_backend.services.phone_history_identity import call_history_direction, call_history_key
from forge_backend.services.campaign_engine import get_phone_devices, sender_devices

router = APIRouter(prefix="/api/v1")
CacheKind = Literal["calls", "messages", "contacts"]
_CACHE_LIMIT = 500


async def _selected_route(user: User, device_id: str) -> dict:
    devices = sender_devices(await get_phone_devices(), user.id)
    device = next((row for row in devices if row["id"] == device_id), None)
    if not device:
        raise HTTPException(409, "The selected phone is no longer connected.")
    return {"user_id": user.id, "connection_id": device.get("bridge_connection_id")}


async def _bridge_get(user: User, device_id: str, path: str, query: dict | None = None, *, method: str = "GET") -> dict:
    try:
        async with asyncio.timeout(10):
            route = await _selected_route(user, device_id)
            data = await phone_request(method, path, query={"device": "device:" + device_id, **(query or {})}, **route)
    except (PhoneEngineError, TimeoutError, UnicodeError) as exc:
        raise HTTPException(503, "Aurora phone cache is unavailable.") from exc
    if not isinstance(data, dict) or data.get("ok") is not True:
        raise HTTPException(503, "Aurora phone cache is unavailable.")
    return data


def _text(value: object, limit: int) -> str:
    return value[:limit] if isinstance(value, str) else ""


def _item(device_id: str, kind: CacheKind, row: dict) -> dict | None:
    if kind == "calls":
        direction = call_history_direction(row.get("type"))
        data = {"name": _text(row.get("name"), 256), "phone": _text(row.get("phone"), 128),
                "direction": direction, "timestamp": _text(row.get("timestamp"), 100)}
        key = call_history_key(data["phone"], data["timestamp"], direction, row.get("occurrence"))
        if key is None:
            return None
    elif kind == "messages":
        folder = _text(row.get("folder"), 64).strip().lower()
        if folder in {"inbox", "incoming"}:
            direction, peer = "inbound", row.get("from")
        elif folder in {"sent", "sent items", "sentitems", "outgoing"}:
            direction, peer = "outbound", row.get("to")
        else:
            return None
        data = {"phone": _text(peer, 256), "direction": direction,
                "timestamp": _text(row.get("date"), 100), "body": _text(row.get("body"), 16384)}
        handle = _text(row.get("handle"), 128)
        key = [folder, handle] if handle else data
    else:
        raw = row.get("phones")
        numbers = (list(dict.fromkeys(num.strip()[:128] for num in raw if isinstance(num, str) and num.strip()))[:32]
                   if isinstance(raw, list) else [])
        data = {"name": _text(row.get("name"), 256), "numbers": numbers}
        if not data["name"] and not numbers:
            return None
        key = data
    material = json.dumps([device_id, kind, key], ensure_ascii=True, sort_keys=True).encode()
    return {"id": hashlib.sha256(material).hexdigest(), **data}


@router.get("/communications/selected-phone-cache")
async def selected_phone_cache(
    response: Response,
    device_id: Annotated[str, Query(min_length=1, max_length=512)],
    kind: CacheKind,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(db_session),
):
    response.headers["Cache-Control"] = "no-store"
    if not device_id.strip():
        raise HTTPException(422, "Select a phone first.")
    data = await _bridge_get(user, device_id, f"/{kind}", {"limit": _CACHE_LIMIT} if kind == "messages" else None)
    rows = data.get(kind)
    if not isinstance(rows, list):
        raise HTTPException(503, "Aurora phone cache is unavailable.")
    hidden = await hidden_phone_numbers(db, user)
    items: dict[str, dict] = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("deviceId") != device_id:
            continue
        item = _item(device_id, kind, row)
        if item and phone_row_visible(item, kind, hidden):
            items.setdefault(item["id"], item)
        if len(items) >= _CACHE_LIMIT:
            break
    return {"device_id": device_id, "kind": kind, "items": list(items.values()),
            "sync": ("automatic" if settings.background_tasks_enabled else "off") if kind == "messages" else None}


class AutoPhoneSyncIn(BaseModel):
    device_id: str = Field(min_length=1, max_length=512)


@router.put("/communications/selected-phone-auto-sync")
async def configure_selected_phone_sync(data: AutoPhoneSyncIn, user: User = Depends(current_user)):
    # The existing inbound scheduler already refreshes all connected phones.
    # Refresh this selection once, without creating a second global worker.
    device_id = data.device_id.strip()
    if not device_id or device_id.lower() in {"selected", "all", "roundrobin", "round-robin"} or device_id.lower().startswith("device:"):
        raise HTTPException(422, "Select an exact phone.")
    result = await _bridge_get(user, device_id, "/refresh-inbox", {"limit": 1}, method="POST")
    if result.get("deviceId") != device_id:
        raise HTTPException(503, "Phone refresh could not be confirmed.")
    return {"enabled": settings.background_tasks_enabled, "refreshed": True}


@router.get("/communications/selected-phone-live-call")
async def selected_phone_live_call(response: Response,
    device_id: Annotated[str, Query(min_length=1, max_length=512)],
    user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    response.headers["Cache-Control"] = "no-store"
    unknown = {"device_id": device_id, "state": "unknown", "number": None, "call_id": None}
    try:
        report = await _bridge_get(user, device_id, "/handset-call-state", {"deviceId": device_id})
    except HTTPException:
        return unknown
    if report.get("deviceId") != device_id:
        return unknown
    state, number, call_id = report.get("state"), report.get("number"), report.get("observedCallId")
    if state not in {"active", "held", "dialing", "outgoing_ringing", "ringing", "idle", "multiple", "other_phone_linked"}:
        return unknown
    row = {**unknown, "state": state}
    if state in {"active", "held", "dialing", "outgoing_ringing", "ringing"}:
        if isinstance(number, str) and re.fullmatch(r"\+?[0-9*#][0-9 ()*#-]{0,31}", number):
            row["number"] = number
        if isinstance(call_id, str) and re.fullmatch(r"[0-9]{1,8}", call_id):
            row["call_id"] = call_id
    return row if phone_row_visible(row, "calls", await hidden_phone_numbers(db, user)) else unknown
