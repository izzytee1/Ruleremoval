from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.core.config import settings
from forge_backend.models import Lead, LeadContactIdentity, PhoneClassification
from forge_backend.services.lead_identity import normalize_phone
from forge_backend.services.wa_engine import WaEngineError, wa_request


log = logging.getLogger(__name__)


def _profile(number: str, result: dict, checked_at: datetime) -> dict:
    return {
        "phone": number,
        "name": result.get("name") if isinstance(result.get("name"), str) else None,
        "avatar_url": result.get("pictureUrl") if isinstance(result.get("pictureUrl"), str) else None,
        "about": result.get("about") if isinstance(result.get("about"), str) else None,
        "business": result.get("business") if isinstance(result.get("business"), dict) else None,
        "verified_at": checked_at.isoformat(),
    }


async def enrich_whatsapp_identity(
    db: AsyncSession, lead: Lead, identity: LeadContactIdentity,
    *, user_id: str,
) -> bool:
    """Look up one CRM phone number without sending a WhatsApp message."""
    number = normalize_phone(identity.normalized_value)
    digits = re.sub(r"\D", "", number)
    if not 7 <= len(digits) <= 15:
        identity.whatsapp_checked_at = datetime.now(timezone.utc)
        identity.whatsapp_exists = False
        return False

    result = await wa_request("GET", f"/profile/{digits}", user_id=user_id)
    checked_at = datetime.now(timezone.utc)
    exists = bool(result.get("exists"))
    identity.whatsapp_checked_at = checked_at
    identity.whatsapp_exists = exists
    if not exists:
        return False

    classification = await db.get(PhoneClassification, number) or PhoneClassification(phone_number=number)
    classification.classification = "mobile"
    classification.confidence = 100
    classification.source = "whatsapp_profile"
    classification.verified_at = checked_at
    db.add(classification)
    profile = _profile(number, result, checked_at)
    # An avatar is more useful than an older profile, even if it belongs to a
    # later phone number on the same lead.
    if not lead.whatsapp_profile_json or profile["avatar_url"]:
        lead.whatsapp_profile_json = profile
    return True


async def enrich_scanned_lead_from_whatsapp(
    db: AsyncSession, lead: Lead, contacts: list[dict],
    *, user_id: str,
) -> None:
    """Immediately enrich new scanner contacts; failures never block a scan."""
    numbers: list[str] = []
    for contact in contacts:
        for phone in contact.get("phones") or []:
            raw = phone.get("value") if isinstance(phone, dict) else phone
            number = normalize_phone(str(raw or ""))
            if number and number not in numbers:
                numbers.append(number)
    for number in numbers[:5]:
        identity = await db.scalar(select(LeadContactIdentity).where(
            LeadContactIdentity.kind == "phone", LeadContactIdentity.normalized_value == number,
        ))
        if identity is None or identity.lead_id != lead.id:
            continue
        try:
            await enrich_whatsapp_identity(db, lead, identity, user_id=user_id)
        except WaEngineError as exc:
            log.info("WhatsApp enrichment skipped for scanned lead_id=%s: %s", lead.id, exc)
            return


async def enrich_pending_whatsapp_leads(db: AsyncSession) -> dict[str, int | bool]:
    """Sweep a small batch of stale CRM phone identities every scheduler cycle."""
    if settings.whatsapp_sweep_batch_size <= 0:
        return {"checked": 0, "found": 0, "unavailable": False}
    cutoff = datetime.now(timezone.utc) - timedelta(hours=settings.whatsapp_profile_recheck_hours)
    rows = list((await db.execute(
        select(LeadContactIdentity, Lead)
        .join(Lead, Lead.id == LeadContactIdentity.lead_id)
        .where(
            LeadContactIdentity.kind == "phone",
            or_(
                LeadContactIdentity.whatsapp_checked_at.is_(None),
                LeadContactIdentity.whatsapp_checked_at < cutoff,
            ),
        )
        .order_by(LeadContactIdentity.whatsapp_checked_at.asc().nullsfirst(), LeadContactIdentity.created_at, LeadContactIdentity.id)
        .limit(settings.whatsapp_sweep_batch_size)
        .with_for_update(skip_locked=True)
    )).all())
    checked = found = 0
    unavailable = False
    for identity, lead in rows:
        if not lead.owner_user_id:
            continue
        try:
            found += int(await enrich_whatsapp_identity(db, lead, identity, user_id=lead.owner_user_id))
            checked += 1
        except WaEngineError as exc:
            log.info("WhatsApp background sweep paused: %s", exc)
            unavailable = True
    return {"checked": checked, "found": found, "unavailable": unavailable}
