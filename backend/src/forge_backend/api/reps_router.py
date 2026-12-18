"""Member bridge registration, connection status and campaign management."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.api.dependencies import active_members, current_user
from forge_backend.core.database import as_utc, db_session
from forge_backend.models import ActivityEvent, Presence, SendLog, SmsCampaign, SmsCampaignRecipient, User
from forge_backend.services.bridge_registry import registry
from forge_backend.services.phone_relay import PhoneRelayError
from forge_backend.services.lead_access import campaign_scope, lead_reference_scope
from forge_backend.services.mailbox_access import company_mailbox_scope
from forge_backend.models import Mailbox

router = APIRouter(prefix="/api/v1", tags=["reps"])

ONLINE_WINDOW = timedelta(minutes=2)
STATUS_TIMEOUT_SECONDS = 5.0


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _wa_connections(user_id: str) -> list[dict]:
    """Report each live authorized connection without exposing provider credentials."""
    async def status(relay):
        try:
            health = await asyncio.wait_for(relay.send_command("/health", "GET"), STATUS_TIMEOUT_SECONDS)
            linked = bool(health.get("connected"))
        except (PhoneRelayError, asyncio.TimeoutError):
            linked = None
        return {"id": relay.connection_id, "linked": linked}
    return await asyncio.gather(*(status(relay) for relay in registry("wa").connected_relays(user_id=user_id)))


async def _phone_devices(user_id: str) -> list[dict]:
    from forge_backend.services.campaign_engine import get_phone_devices
    from forge_backend.services.phone_engine import PhoneEngineError
    try:
        devices = await get_phone_devices()
    except PhoneEngineError:
        return []
    return [{"id": device["id"], "name": device["name"], "connected": device["connected"]}
            for device in devices if device.get("owner_user_id") == user_id]


async def _bridges_payload(user_id: str) -> dict:
    wa_connections, devices = await asyncio.gather(_wa_connections(user_id), _phone_devices(user_id))
    return {
        "wa": {
            "connected": bool(wa_connections),
            "connection_count": len(wa_connections),
            "connections": wa_connections,
            "linked": any(item["linked"] is True for item in wa_connections) if wa_connections else None,
            "last_seen_at": None,
        },
        "phone": {
            "connected": bool(registry("phone").connected_relays(user_id=user_id)),
            "devices": devices or [],
            "last_seen_at": None,
        },
    }


@router.get("/me/sending")
async def my_sending(user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    return {
        "user_id": user.id,
        "bridges": await _bridges_payload(user.id),
    }


async def _rep_row(db: AsyncSession, user: User, since: datetime, role: str, viewer: User) -> dict:
    presence = await db.get(Presence, user.id)
    heartbeat = as_utc(presence.last_heartbeat_at) if presence else None
    online = bool(presence and heartbeat and presence.state != "offline" and _now() - heartbeat <= ONLINE_WINDOW)
    confirmed_sms = select(ActivityEvent.id).where(ActivityEvent.event_type == "sms_confirmed_sent")
    send_scope = (lead_reference_scope(viewer, SendLog.lead_id),
        or_(SendLog.channel != "sms", SendLog.id.in_(confirmed_sms)),
        (SendLog.channel != "email") | SendLog.mailbox_id.in_(select(Mailbox.id).where(company_mailbox_scope())))
    sends = dict((await db.execute(
        select(SendLog.channel, func.count(SendLog.id)).where(SendLog.user_id == user.id, SendLog.sent_at >= since, *send_scope).group_by(SendLog.channel)
    )).all())
    blasts = await db.scalar(select(func.count(SendLog.id)).where(SendLog.user_id == user.id, SendLog.sent_at >= since, SendLog.is_blast.is_(True), *send_scope))
    campaigns = dict((await db.execute(
        select(SmsCampaign.state, func.count(SmsCampaign.id)).where(SmsCampaign.owner_user_id == user.id, campaign_scope(viewer, SmsCampaign.id, SmsCampaignRecipient, summary=True)).group_by(SmsCampaign.state)
    )).all())
    return {
        "user_id": user.id,
        "name": user.display_name,
        "username": user.username,
        "role": role,
        "online": online,
        "presence": presence.state if presence else "offline",
        "last_seen_at": heartbeat.isoformat() if heartbeat else None,
        "bridges": await _bridges_payload(user.id),
        "sent_last_24h": {"sms": sends.get("sms", 0), "whatsapp": sends.get("whatsapp", 0), "email": sends.get("email", 0), "blast": blasts or 0},
        "campaigns": {"running": campaigns.get("running", 0), "paused": campaigns.get("paused", 0), "draft": campaigns.get("draft", 0)},
    }


@router.get("/command/reps")
async def command_reps(viewer: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    since = _now() - timedelta(hours=24)
    users = (await db.execute(active_members(db).order_by(User.display_name, User.id))).all()
    return [await _rep_row(db, user, since, role, viewer) for user, role in users]
