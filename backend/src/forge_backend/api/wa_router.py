import re
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, WebSocket
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.api.dependencies import current_user, require_phone_recipient_access, owner_only
from forge_backend.core.database import db_session
from forge_backend.models import ActivityEvent, Lead, LeadContactIdentity, PhoneClassification, User
from forge_backend.services.inbound_sync import sync_inbound_whatsapp
from forge_backend.services.lead_identity import normalize_phone
from forge_backend.services.wa_engine import WaEngineError, wa_request
from forge_backend.services.bridge_registry import serve_relay

router = APIRouter(prefix="/api/v1/wa", tags=["whatsapp"])
log = logging.getLogger(__name__)


class ProfileCheckIn(BaseModel):
    phone_number: str = Field(min_length=7, max_length=32)


class WaEngineOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    ok: bool | None = None
    error: str | None = None
    exists: bool | None = None
    line_type: str | None = None
    lead_id: str | None = None
    profile: dict | None = None


class WaInboundOut(BaseModel):
    received: int
    matched: int


async def _call(method: str, path: str, *, payload: dict | None = None, user: User) -> dict:
    """On the caller's own authenticated WhatsApp connection."""
    try:
        return await wa_request(method, path, payload, user_id=user.id)
    except WaEngineError as exc:
        log.warning("WhatsApp bridge request failed method=%s path=%s user_id=%s error=%s", method, path, user.id, exc)
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/health", response_model=WaEngineOut, response_model_exclude_none=True)
async def wa_health(user: User = Depends(current_user)):
    return await _call("GET", "/health", user=user)


@router.get("/qr", response_model=WaEngineOut, response_model_exclude_none=True)
async def wa_qr(user: User = Depends(current_user)):
    # This QR belongs to the signed-in user's own authenticated bridge.
    log.info("WhatsApp QR requested by user_id=%s", user.id)
    return await _call("GET", "/qr", user=user)


@router.post("/logout", response_model=WaEngineOut, response_model_exclude_none=True)
async def wa_logout(user: User = Depends(current_user)):
    # Forces the bridge to drop its WhatsApp session and start clean, so a
    # stuck "linked" state (the bridge hasn't noticed the phone unlinked it)
    # or a QR the rep never got to scan can always be cleared from the CRM
    # itself, without touching the PC.
    log.info("WhatsApp logout requested by user_id=%s", user.id)
    return await _call("POST", "/logout", user=user)


@router.post("/profile-check", response_model=WaEngineOut, response_model_exclude_none=True)
async def wa_profile_check(data: ProfileCheckIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    """Check a number against the linked WhatsApp account and return only
    profile fields that account can see. This is read-only; it never messages
    or adds the number to contacts."""
    number = normalize_phone(data.phone_number)
    digits = re.sub(r"\D", "", number)
    if not 7 <= len(digits) <= 15:
        raise HTTPException(422, "Enter a valid phone number")
    await require_phone_recipient_access(db, user, None, number)
    result = await _call("GET", f"/profile/{digits}", user=user)
    # WhatsApp only registers mobile numbers, so a hit settles the line type;
    # a miss says nothing (landline, or a mobile that just isn't on WhatsApp).
    result["line_type"] = "mobile" if result.get("exists") else None
    if not result.get("exists"):
        return result
    profile = {"name": result.get("name") if isinstance(result.get("name"), str) else None, "avatar_url": result.get("pictureUrl") if isinstance(result.get("pictureUrl"), str) else None, "about": result.get("about") if isinstance(result.get("about"), str) else None, "business": result.get("business") if isinstance(result.get("business"), dict) else None, "verified_at": datetime.now(timezone.utc).isoformat()}
    identity = await db.scalar(select(LeadContactIdentity).where(LeadContactIdentity.kind == "phone", LeadContactIdentity.normalized_value == number))
    classification = await db.get(PhoneClassification, number) or PhoneClassification(phone_number=number)
    classification.classification = "mobile"; classification.confidence = 100; classification.source = "whatsapp_profile"; classification.verified_at = datetime.now(timezone.utc)
    db.add(classification)
    if identity:
        lead = await db.get(Lead, identity.lead_id)
        if lead:
            lead.whatsapp_profile_json = profile
            db.add(ActivityEvent(actor_user_id=user.id, event_type="whatsapp_profile_verified", summary="Verified WhatsApp profile", lead_id=lead.external_id, metadata_json={"phone": number, "has_avatar": bool(profile["avatar_url"])}))
            result["lead_id"] = lead.external_id
    await db.commit()
    result["profile"] = profile
    return result


@router.post("/refresh-inbound", response_model=WaInboundOut)
async def wa_refresh_inbound(user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    """Manual trigger for the same WhatsApp inbound sync the background
    inbound poller now also runs every cycle (services/inbound_sync.py) --
    pulls new WhatsApp messages from wa-engine, files each against the lead
    that number belongs to same as an inbound SMS reply, and notifies the
    lead's owner. Tracks its own cursor in the database (not just
    wa-engine's in-memory inbox) so re-running never re-files a message."""
    result = await sync_inbound_whatsapp(db, actor_user_id=user.id)
    # Each authenticated account can succeed independently. Retain successful
    # imports even when another account reports a polling failure.
    await db.commit()
    if not result.get("ok", True):
        raise HTTPException(status_code=503, detail=result.get("error") or "WA engine is unavailable")
    return {"received": result["received"], "matched": result["matched"]}


# The local wa-engine connects here when this backend can't reach it on
# localhost (Render). It authenticates with its bridge token, not a rep
# session -- same model as /api/v1/phone/relay.
@router.websocket("/relay")
async def wa_relay_socket(websocket: WebSocket):
    await serve_relay(websocket, "wa")
