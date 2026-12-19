from forge_backend.services.lead_access import require_campaign_visibility, lead_accessible, lead_scope, lead_reference_scope, hidden_phone_numbers, campaign_scope, campaign_recipient_scope, phone_reference_scope, lead_sheet_scope, require_browsable_sheet
from base64 import b64decode
from binascii import Error as Base64Error
from collections import Counter
from datetime import datetime, timedelta, timezone
from io import BytesIO
from html import escape as html_escape
from uuid import UUID, uuid4
from typing import Annotated, Literal
from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field, field_validator, ValidationError
from sqlalchemy import delete, func, or_, select, update, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from forge_backend.core.config import settings
from forge_backend.services.campaign_review import audience_snapshot, require_campaign_recipients, reject_partial_commit, campaign_job_replay
from .campaign_schedule import CampaignTimezone
from .workspace_preferences import WorkspacePreferencesIn, SearchSitesIn
from forge_backend.core.crypto import decrypt_secret, decrypt_lead_pii, encrypt_secret
from forge_backend.core.mail_autoconfig import UnsupportedProviderError
from forge_backend.core.database import as_utc, db_session, set_request_context
from forge_backend.models import OutboundReservation, ActivityEvent, SendLog, CallRecording, CallSession, CallTranscript, EmailTracking, Lead, LeadContactIdentity, LeadSheet, Mailbox, MailFolder, MailMessage, MessageTemplate, Notification, Organization, OrganizationMembership, Role, PhoneCallLog, PhoneClassification, PhoneMessage, Presence, LeadDocument, SmsCampaign, SmsCampaignRecipient, SmsOptOut, SmsTemplate, User
from forge_backend.services.lead_filters import LeadFilters, filtered_leads, ordered_leads
from forge_backend.services.campaign_audience import CampaignAudienceQuery, search_audience
from forge_backend.services.lead_quality import data_doctor, parse_smart_paste
from forge_backend.services.phone_engine import PhoneEngineError, PhoneRouteUnavailable, phone_request
from forge_backend.services.mail_sync import mail_folder_kind as _mail_folder_kind
from forge_backend.services.outbound_reservations import operation_key, reserve_outbound_send, record_outbound_send, organization_for, park_uncertain_campaign_jobs
from forge_backend.services.email_tracking import tracking_path, parse_tracking_token
from forge_backend.services.wa_engine import WaEngineError, wa_request
from forge_backend.services.campaign_engine import get_phone_devices, sender_devices
from forge_backend.services.object_storage import RangeNotSatisfiable, StorageError, content_type_for, verified_content_type, get_object_storage, object_key, safe_filename
from forge_backend.services.email_transport import EmailPartialDelivery, EmailRecipientsRefused, EmailRejected, EmailTransportError, recipient_addresses, send_email
from forge_backend.services.mail_autoconnect import MailAutoconnectError, autoconnect
from forge_backend.services.mail_fetch import MailFetchError, sync_mailbox
from forge_backend.services.sending_policy import call_control_route, record_sms_acceptance, record_whatsapp_acceptance, record_call_request, observe_crm_call, expire_call_request
from forge_backend.services.inbound_sync import run_inbound_cycle
from forge_backend.services.mail_deliverability import check_domain
from forge_backend.services.lead_identity import STATUS_ORDER, ProtectedFinancialError, LeadRegistryAccessError, LeadRegistryConflictError, LeadRegistryOwnerError, StatusChangeError, apply_manual_status, campaign_block_reason, cancel_pending_campaign_recipients, mark_email_invalid, mark_email_open, mark_inbound_response, mark_outbound_attempt, normalize_email, normalize_phone, normalize_status, parse_status, resolve_lead, resolve_lead_by_contact, resolve_owner_id, set_email_invalid, upsert_lead_registry
from .dependencies import active_members, current_user, refresh_member_authorization, require_active_member, require_lead_access, require_phone_recipient_access
from forge_backend.services.mailbox_access import mailbox_scope, mailbox_accessible, activity_mailbox_scope, notification_mailbox_scope, company_mailbox_scope, is_company_mailbox, resolve_sending_mailbox, require_mailbox_connection_allowed
from forge_backend.services.private_mail import read_private_mail, append_private_sent
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

router = APIRouter(prefix="/api/v1")

# Must match the forge-documents Supabase bucket's allowed_mime_types
# exactly (supabase/migrations/20260803213006 + 20260917020000). PDFs for
# statements/applications, plus images for a phone or PC screenshot of a
# statement filed straight to a lead.
LEAD_DOCUMENT_ALLOWED_CONTENT_TYPES = {"application/pdf", "image/png", "image/jpeg", "image/webp"}

def utcnow() -> datetime:
    return datetime.now(timezone.utc)

def current_user_payload(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "name": user.display_name,
        "email": user.email,
        "role": user.role,
    }


@router.get("/current-user")
async def current_operator(user: User = Depends(current_user)):
    return current_user_payload(user)


@router.get("/settings/workspace")
async def get_workspace_preferences(user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    organization_id = user._forge_organization_id
    member = await db.get(OrganizationMembership, (organization_id, user.id))
    organization = await db.get(Organization, organization_id)
    if not member or not member.active or not organization or not organization.active:
        raise HTTPException(403, "Active organization membership required")
    return {"preferences": {"revision": 0, "scrollbar_mode": "section-hover", "saved_lead_filters": [], **(member.workspace_preferences or {})},
            "quick_search": {"revision": 0, "sites": [], **(organization.quick_search_config or {})}}


@router.put("/settings/workspace")
async def save_workspace_preferences(data: WorkspacePreferencesIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    member = await db.get(OrganizationMembership, (user._forge_organization_id, user.id), with_for_update=True, populate_existing=True)
    if not member or not member.active:
        raise HTTPException(403, "Active organization membership required")
    revision = (member.workspace_preferences or {}).get("revision", 0)
    if revision != data.expected_revision:
        raise HTTPException(409, "Preferences changed. Reload before saving.")
    member.workspace_preferences = {"revision": revision + 1, **data.model_dump(mode="json", exclude={"expected_revision"})}
    await db.commit()
    return member.workspace_preferences


@router.put("/settings/quick-search-sites")
async def save_quick_search_sites(data: SearchSitesIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    organization = await db.get(Organization, user._forge_organization_id, with_for_update=True, populate_existing=True)
    if not organization or not organization.active:
        raise HTTPException(403, "Organization unavailable")
    revision = (organization.quick_search_config or {}).get("revision", 0)
    if revision != data.expected_revision:
        raise HTTPException(409, "Search sites changed. Reload before saving.")
    organization.quick_search_config = {"revision": revision + 1, "sites": [site.model_dump() for site in data.sites]}
    await db.commit()
    return organization.quick_search_config


class ProfileIn(BaseModel):
    display_name: str = Field(min_length=2, max_length=120)
    email: str = Field(min_length=3, max_length=320)

    @field_validator("email")
    @classmethod
    def valid_email(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized.count("@") != 1 or normalized.startswith("@") or normalized.endswith("@"):
            raise ValueError("Enter a valid email address")
        return normalized


@router.post("/profile")
async def update_profile(data: ProfileIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    if getattr(user, "_forge_work_actor_id", None):
        raise HTTPException(403, "Account identity cannot be changed in a switched work account")
    duplicate = await db.scalar(select(User.id).where(func.lower(User.email) == data.email, User.id != user.id))
    if duplicate:
        raise HTTPException(409, "Email address is already in use")
    user.display_name = data.display_name.strip()
    user.email = data.email
    user.profile_completed_at = utcnow()
    await db.commit()
    return current_user_payload(user)


class HeartbeatIn(BaseModel):
    state: str = "online"
    current_page: str | None = None
    current_lead_id: str | None = None
    current_call_id: str | None = None

    @field_validator("state")
    @classmethod
    def valid_state(cls, value: str) -> str:
        allowed = {"online", "idle", "offline", "on-call"}
        if value not in allowed:
            raise ValueError("Invalid presence state")
        return value

@router.post("/presence/heartbeat")
async def heartbeat(data: HeartbeatIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    row = await db.get(Presence, user.id) or Presence(user_id=user.id)
    row.state = data.state
    row.current_page = data.current_page
    row.current_lead_id = data.current_lead_id
    row.current_call_id = data.current_call_id
    row.last_heartbeat_at = utcnow()
    db.add(row)
    await db.commit()
    return {"ok": True, "recorded_at": row.last_heartbeat_at.isoformat()}

@router.get("/command/productivity")
async def productivity(user: User = Depends(current_user), db: AsyncSession = Depends(db_session), start: datetime | None = None, end: datetime | None = None, user_id: str | None = None):
    start = start or utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    end = end or utcnow()
    event_counts = select(ActivityEvent.actor_user_id, ActivityEvent.event_type, func.count(ActivityEvent.id).label("total")).where(ActivityEvent.occurred_at >= start, ActivityEvent.occurred_at <= end, lead_reference_scope(user, ActivityEvent.lead_id), activity_mailbox_scope(user)).group_by(ActivityEvent.actor_user_id, ActivityEvent.event_type).subquery()
    users = (await db.scalars(select(User).where(User.id == user_id) if user_id else select(User).order_by(User.display_name))).all()
    counts = (await db.execute(select(event_counts))).all()
    by_user: dict[str, dict[str, int]] = {}
    for actor, event_type, total in counts:
        by_user.setdefault(actor, {})[event_type] = total
    call_rows = (await db.execute(select(CallSession.user_id, func.count(CallSession.id), func.coalesce(func.sum(CallSession.connected_duration_seconds), 0)).where(CallSession.started_at >= start, CallSession.started_at <= end, lead_reference_scope(user, CallSession.lead_id)).group_by(CallSession.user_id))).all()
    calls = {row[0]: {"calls_placed": row[1], "connected_minutes": round(row[2] / 60, 1)} for row in call_rows}
    confirmed_sms = (await db.execute(select(SendLog.user_id, SendLog.is_blast, func.count(SendLog.id))
        .join(ActivityEvent, ActivityEvent.id == SendLog.id)
        .where(SendLog.channel == "sms", ActivityEvent.event_type == "sms_confirmed_sent",
               SendLog.sent_at >= start, SendLog.sent_at <= end, lead_reference_scope(user, SendLog.lead_id))
        .group_by(SendLog.user_id, SendLog.is_blast))).all()
    sms_by_user = {}
    for actor, blast, total in confirmed_sms:
        counts_for_actor = sms_by_user.setdefault(actor, {"sent": 0, "blast": 0})
        counts_for_actor["sent"] += total
        if blast:
            counts_for_actor["blast"] += total
    return [{"user_id": u.id, "name": u.display_name, "emails_sent": by_user.get(u.id, {}).get("email_sent", 0), "email_replies": by_user.get(u.id, {}).get("email_reply_sent", 0), "sms_sent": sms_by_user.get(u.id, {}).get("sent", 0), "campaign_sms": sms_by_user.get(u.id, {}).get("blast", 0), "incoming_sms": by_user.get(u.id, {}).get("sms_received", 0), "calls_placed": calls.get(u.id, {}).get("calls_placed", 0), "connected_minutes": calls.get(u.id, {}).get("connected_minutes", 0), "lead_status_changes": by_user.get(u.id, {}).get("lead_status_changed", 0), "notes_saved": by_user.get(u.id, {}).get("lead_note_saved", 0), "followups_completed": by_user.get(u.id, {}).get("follow_up_completed", 0)} for u in users]

@router.get("/notifications/recent")
async def recent_notifications(user: User = Depends(current_user), db: AsyncSession = Depends(db_session), after: datetime | None = None, limit: int = Query(25, ge=1, le=100)):
    query = select(ActivityEvent).where(lead_reference_scope(user, ActivityEvent.lead_id), activity_mailbox_scope(user))
    if after is not None:
        query = query.where(ActivityEvent.occurred_at > after)
    rows = (await db.scalars(query.order_by(ActivityEvent.occurred_at.desc()).limit(limit))).all()
    return [{"id": row.id, "type": row.event_type, "summary": row.summary, "lead_id": row.lead_id, "metadata": row.metadata_json or {}, "occurred_at": row.occurred_at.isoformat()} for row in rows]

@router.get("/command/activity")
async def activity(user: User = Depends(current_user), db: AsyncSession = Depends(db_session), limit: int = Query(50, ge=1, le=200)):
    rows = (await db.execute(select(ActivityEvent, User).join(User, User.id == ActivityEvent.actor_user_id).where(lead_reference_scope(user, ActivityEvent.lead_id), activity_mailbox_scope(user)).order_by(ActivityEvent.occurred_at.desc()).limit(limit))).all()
    return [{"id": r.id, "type": r.event_type, "summary": r.summary, "lead_id": r.lead_id, "actor_user_id": actor.id, "actor_name": actor.display_name, "occurred_at": r.occurred_at.isoformat()} for r, actor in rows]

@router.get("/command/devices")
async def devices(_: User = Depends(current_user)):
    try:
        return await get_phone_devices(refresh=True)
    except PhoneEngineError as exc:
        raise HTTPException(503, str(exc)) from exc


@router.get("/users")
async def list_users(
    user: User = Depends(current_user), db: AsyncSession = Depends(db_session),
    role: str | None = Query(default=None, max_length=24),
    search: str | None = Query(default=None, max_length=120),
    include_inactive: bool = Query(default=False),
):
    query = select(User)
    # Only Owner may look at deactivated accounts; for everyone else the listing
    # stays exactly as it was.
    if not (include_inactive and user.role == "owner"):
        query = query.where(User.active.is_(True))
    if role:
        query = query.where(User.role == role)
    if search:
        term = f"%{search.strip().lower()}%"
        query = query.where(or_(
            func.lower(User.display_name).like(term),
            func.lower(User.username).like(term),
            func.lower(User.email).like(term),
        ))
    rows = (await db.scalars(query.order_by(User.display_name))).all()
    return [{"id": row.id, "name": row.display_name, "email": row.email, "role": row.role,
             "active": row.active, "self": row.id == user.id} for row in rows]


class MessageTemplateIn(BaseModel):
    id: str | None = None
    channel: str
    name: str = Field(min_length=1, max_length=120)
    subject: str = Field(default="", max_length=998)
    body: str = Field(min_length=1, max_length=200000)
    ai_default: bool = False
    published: bool = False
    archived: bool = False

    @field_validator("channel")
    @classmethod
    def valid_template_channel(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"email", "sms"}:
            raise ValueError("Invalid template channel")
        return normalized


def message_template_state(row: MessageTemplate) -> dict:
    return {
        "id": row.id, "channel": row.channel, "name": row.name, "subject": row.subject,
        "body": row.body, "aiDefault": row.ai_default, "published": row.published,
        "archived": row.archived, "version": row.version,
    }


@router.get("/templates")
async def list_message_templates(user: User = Depends(current_user), db: AsyncSession = Depends(db_session), include_archived: bool = False):
    query = select(MessageTemplate)
    if not include_archived:
        query = query.where(MessageTemplate.archived.is_(False))
    rows = (await db.scalars(query.order_by(MessageTemplate.channel, MessageTemplate.name))).all()
    return [message_template_state(row) for row in rows]


@router.post("/templates")
async def save_message_template(data: MessageTemplateIn, actor: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    row = await db.get(MessageTemplate, data.id) if data.id else None
    duplicate = await db.scalar(select(MessageTemplate).where(MessageTemplate.channel == data.channel, func.lower(MessageTemplate.name) == data.name.strip().lower()))
    if duplicate and (row is None or duplicate.id != row.id):
        raise HTTPException(409, "A template with this name already exists")
    if row is None:
        row = MessageTemplate(channel=data.channel, name=data.name.strip(), body=data.body, created_by_user_id=actor.id)
        db.add(row)
        await db.flush()
    else:
        row.version += 1
    row.channel = data.channel
    row.name = data.name.strip()
    row.subject = data.subject.strip() if data.channel == "email" else ""
    row.body = data.body
    row.ai_default = data.ai_default
    row.published = data.published
    row.archived = data.archived
    row.updated_at = utcnow()
    sms_row = await db.get(SmsTemplate, row.id)
    if data.channel == "sms":
        if sms_row is None:
            sms_row = SmsTemplate(id=row.id, name=row.name, body=row.body)
            db.add(sms_row)
        else:
            sms_row.name = row.name
            sms_row.body = row.body
            sms_row.version = row.version
        sms_row.active = row.published and not row.archived
    elif sms_row is not None:
        sms_row.active = False
    await db.commit()
    return message_template_state(row)


PhonePool = Annotated[list[Annotated[str, Field(min_length=1, max_length=256)]], Field(max_length=64)]


class CampaignIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    owner_user_id: str
    sender_user_id: str | None = Field(default=None, max_length=36)
    template_id: str
    min_delay_seconds: int = Field(default=0, ge=0)
    max_delay_seconds: int = Field(default=0, ge=0)
    start_at: datetime | None = None
    timezone: CampaignTimezone = "America/New_York"
    routing_mode: Literal["fixed", "round_robin", "least_used", "primary_fallback"] = "least_used"
    fixed_device_id: str | None = Field(default=None, max_length=256)
    phone_pool_json: PhonePool = Field(default_factory=list)
    # A selected sender must be a current authorized member of this organization.
    channel: str = "sms"

    @field_validator("channel")
    @classmethod
    def valid_channel(cls, value: str) -> str:
        if value not in {"sms", "whatsapp"}:
            raise ValueError("Invalid campaign channel")
        return value

async def validate_campaign_routing(mode: str, device_id: str | None, channel: str, sender: User,
                                    phone_pool: list[str] | None = None, *, saved_pool: list[str] | None = None,
                                    saved_fixed: str | None = None) -> None:
    pool = phone_pool or []
    if len(pool) != len(set(pool)) or any(not item.strip() for item in pool):
        raise HTTPException(422, "Select each phone only once")
    if channel == "whatsapp":
        from forge_backend.services.bridge_registry import wa_bridges
        if pool or mode not in {"least_used", "fixed"} or (mode == "fixed") != bool(device_id):
            raise HTTPException(422, "Select one WhatsApp connection or use the only connected account")
        if device_id:
            relay = wa_bridges.relay_for_connection(device_id)
            if relay is None or relay.owner_user_id != sender.id:
                raise HTTPException(422, "Selected WhatsApp connection is unavailable to the sender")
        return
    if mode == "fixed":
        if not device_id or pool:
            raise HTTPException(422, "Select one fixed phone without a rotation pool")
    elif device_id:
        raise HTTPException(422, "Fixed device is only valid in fixed routing mode")
    required = ({device_id} - {saved_fixed}) if device_id else set(pool) - set(saved_pool or [])
    if not required:
        return
    try:
        devices = sender_devices(await get_phone_devices(refresh=True), sender.id)
    except PhoneEngineError as exc:
        raise HTTPException(503, str(exc)) from exc
    if not required.issubset({item["id"] for item in devices}):
        raise HTTPException(422, "Selected phone is not connected or available in this workspace")


@router.get("/sms/campaign-devices")
async def campaign_devices(user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    try:
        devices = await get_phone_devices()
    except PhoneEngineError as exc:
        raise HTTPException(503, str(exc)) from exc
    names = dict((await db.execute(active_members(db).with_only_columns(User.id, User.display_name))).all())
    return [{**device, "owner_name": names.get(device.get("owner_user_id"), "Local bridge")}
            for device in devices if device.get("owner_user_id") is None or device["owner_user_id"] in names]


@router.get("/sms/campaign-wa-connections")
async def campaign_wa_connections(sender_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    if sender_id != user.id and user.role != "owner":
        raise HTTPException(403, "Sender access denied")
    await require_active_member(db, sender_id)
    from forge_backend.services.bridge_registry import wa_bridges
    return [{"id": relay.connection_id} for relay in wa_bridges.connected_relays(user_id=sender_id)]


@router.post("/sms/campaigns")
async def create_campaign(data: CampaignIn, actor: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    if data.max_delay_seconds < data.min_delay_seconds:
        raise HTTPException(422, "Invalid delay range")
    # Campaign creator is the authenticated actor; sender selection remains separate.
    # Reject an invalid legacy owner reference instead of silently rewriting it.
    if data.owner_user_id != actor.id:
        await require_active_member(db, data.owner_user_id)
    data = data.model_copy(update={"owner_user_id": actor.id})
    owner = await db.get(User, data.owner_user_id)
    template = await db.get(SmsTemplate, data.template_id)
    if not owner or not owner.active or not template or not template.active:
        raise HTTPException(422, "Campaign owner or template is unavailable")
    await require_active_member(db, owner.id)
    if data.sender_user_id is not None:
        if data.channel == "whatsapp" and data.sender_user_id != actor.id and actor.role != "owner":
            raise HTTPException(403, "Only the owner can select another WhatsApp campaign sender")
        sender = await refresh_member_authorization(db, data.sender_user_id)
    if data.routing_mode == "fixed" or data.fixed_device_id or data.phone_pool_json or data.channel == "whatsapp":
        routing_sender = await refresh_member_authorization(db, data.sender_user_id or data.owner_user_id)
        await validate_campaign_routing(data.routing_mode, data.fixed_device_id, data.channel, routing_sender, data.phone_pool_json)
    payload = data.model_dump()
    payload["name"] = data.name.strip()
    row = SmsCampaign(**payload)
    db.add(row)
    db.add(ActivityEvent(actor_user_id=actor.id, event_type="campaign_created", summary=f"Created campaign {row.name}"))
    await db.commit()
    return {"id": row.id, "state": row.state}


class CampaignDraftUpdateIn(BaseModel):
    sender_user_id: str | None = Field(default=None, max_length=36)
    name: str | None = Field(default=None, min_length=1, max_length=160)
    min_delay_seconds: int | None = Field(default=None, ge=0)
    max_delay_seconds: int | None = Field(default=None, ge=0)
    start_at: datetime | None = None
    timezone: CampaignTimezone | None = None
    routing_mode: Literal["fixed", "round_robin", "least_used", "primary_fallback"] | None = None
    fixed_device_id: str | None = Field(default=None, max_length=256)
    phone_pool_json: PhonePool | None = None


@router.patch("/sms/campaigns/{campaign_id}")
async def edit_campaign_draft(campaign_id: str, data: CampaignDraftUpdateIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    row = await db.scalar(select(SmsCampaign).where(SmsCampaign.id == campaign_id).with_for_update())
    if not row:
        raise HTTPException(404, "Campaign not found")
    await require_campaign_visibility(db, user, row.id, SmsCampaignRecipient)
    if row.state != "draft":
        raise HTTPException(409, "Only a draft campaign can be edited")
    values = data.model_dump(exclude_unset=True)
    if values.get("name") is not None:
        values["name"] = values["name"].strip()
        if not values["name"]:
            raise HTTPException(422, "Campaign name is required")
    if any(value is None for key, value in values.items() if key not in {"start_at", "fixed_device_id"}):
        raise HTTPException(422, "Campaign settings cannot be cleared")
    if values.get("max_delay_seconds", row.max_delay_seconds) < values.get("min_delay_seconds", row.min_delay_seconds):
        raise HTTPException(422, "Invalid delay range")
    if {"routing_mode", "fixed_device_id", "phone_pool_json", "sender_user_id"} & values.keys():
        mode = values.get("routing_mode", row.routing_mode)
        if mode != "fixed" and "fixed_device_id" not in values:
            values["fixed_device_id"] = None
        new_sender_id = values.get("sender_user_id", row.sender_user_id or row.owner_user_id)
        if row.channel == "whatsapp" and new_sender_id != user.id and "sender_user_id" in values and user.role != "owner":
            raise HTTPException(403, "Only the owner can select another WhatsApp campaign sender")
        sender = await refresh_member_authorization(db, new_sender_id)
        changed_sender = new_sender_id != (row.sender_user_id or row.owner_user_id)
        await validate_campaign_routing(mode, values.get("fixed_device_id", row.fixed_device_id), row.channel or "sms", sender,
                                        values.get("phone_pool_json", row.phone_pool_json), saved_pool=None if changed_sender else row.phone_pool_json,
                                        saved_fixed=row.fixed_device_id if row.routing_mode == "fixed" and not changed_sender else None)
    for key, value in values.items():
        setattr(row, key, value)
    if values:
        db.add(ActivityEvent(actor_user_id=user.id, event_type="campaign_edited", summary=f"Edited campaign {row.name}", metadata_json={"campaign_id": row.id, "fields": list(values)}))
    await db.commit()
    return {"id": row.id, "state": row.state}


@router.post("/sms/campaigns/{campaign_id}/duplicate")
async def duplicate_campaign(campaign_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    original = await db.scalar(select(SmsCampaign).where(SmsCampaign.id == campaign_id).with_for_update())
    if not original:
        raise HTTPException(404, "Campaign not found")
    await require_campaign_visibility(db, user, original.id, SmsCampaignRecipient)
    owner = await refresh_member_authorization(db, original.owner_user_id)
    sender = await refresh_member_authorization(db, original.sender_user_id or original.owner_user_id)
    template = await db.get(SmsTemplate, original.template_id)
    if not template or not template.active:
        raise HTTPException(409, "Campaign template is unavailable")
    fields = ("owner_user_id", "sender_user_id", "template_id", "channel", "min_delay_seconds", "max_delay_seconds", "timezone", "start_at", "routing_mode", "fixed_device_id", "phone_pool_json")
    copy = SmsCampaign(name=f"{original.name} copy"[:160], **{field: (user.id if field == "owner_user_id" else getattr(original, field)) for field in fields})
    db.add(copy)
    await db.flush()
    source_recipients = (await db.scalars(select(SmsCampaignRecipient).where(SmsCampaignRecipient.campaign_id == original.id))).all()
    copied = 0
    for item in source_recipients:
        lead = await db.get(Lead, item.lead_id)
        if not lead or (not await lead_accessible(db, user, lead)):
            continue
        if await campaign_block_reason(db, lead.id, copy.channel or "sms", item.phone_number):
            continue
        identity = await db.scalar(select(LeadContactIdentity.id).where(LeadContactIdentity.lead_id == lead.id, LeadContactIdentity.kind == "phone", LeadContactIdentity.normalized_value == item.phone_number))
        if not identity:
            continue
        db.add(SmsCampaignRecipient(campaign_id=copy.id, lead_id=lead.id, phone_number=item.phone_number, mobile_classification=item.mobile_classification, rendered_message=render_campaign_message(template, lead), template_version=template.version))
        copied += 1
    db.add(ActivityEvent(actor_user_id=user.id, event_type="campaign_duplicated", summary=f"Duplicated campaign {original.name}", metadata_json={"source_id": original.id, "campaign_id": copy.id, "recipients_copied": copied}))
    await db.commit()
    return {"id": copy.id, "state": copy.state, "recipients_copied": copied, "recipients_skipped": len(source_recipients) - copied}


@router.delete("/sms/campaigns/{campaign_id}", status_code=204)
async def delete_campaign_draft(campaign_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    row = await db.scalar(select(SmsCampaign).where(SmsCampaign.id == campaign_id).with_for_update())
    if not row:
        raise HTTPException(404, "Campaign not found")
    await require_campaign_visibility(db, user, row.id, SmsCampaignRecipient)
    if row.state != "draft":
        raise HTTPException(409, "Only a draft campaign can be deleted")
    unsafe = await db.scalar(select(SmsCampaignRecipient.id).where(SmsCampaignRecipient.campaign_id == row.id, SmsCampaignRecipient.status != "pending").limit(1))
    if unsafe:
        raise HTTPException(409, "Campaign contains delivery history")
    db.add(ActivityEvent(actor_user_id=user.id, event_type="campaign_deleted", summary=f"Deleted draft campaign {row.name}", metadata_json={"campaign_id": row.id}))
    await db.execute(delete(SmsCampaignRecipient).where(SmsCampaignRecipient.campaign_id == row.id))
    await db.delete(row)
    await db.commit()

@router.get("/command/sms-campaigns")
async def campaigns(user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    query = select(SmsCampaign).where(campaign_scope(user, SmsCampaign.id, SmsCampaignRecipient, summary=True)).order_by(SmsCampaign.created_at.desc())
    rows = (await db.scalars(query)).all()
    return [{
        "id": row.id,
        "name": row.name,
        "state": row.state,
        "owner_user_id": row.owner_user_id,
        "sender_user_id": row.sender_user_id or row.owner_user_id,
        "template_id": row.template_id,
        "min_delay_seconds": row.min_delay_seconds,
        "max_delay_seconds": row.max_delay_seconds,
        "routing_mode": row.routing_mode,
        "fixed_device_id": row.fixed_device_id,
        "phone_pool_json": row.phone_pool_json,
        "channel": row.channel or "sms",
        "created_at": row.created_at.isoformat(),
        "completed_at": row.completed_at.isoformat() if row.completed_at else None,
    } for row in rows]


class CampaignStateIn(BaseModel):
    action: str

    @field_validator("action")
    @classmethod
    def valid_action(cls, value: str) -> str:
        if value not in {"start", "pause", "resume", "stop", "emergency_stop"}:
            raise ValueError("Invalid campaign action")
        return value

@router.post("/sms/campaigns/{campaign_id}/state")
async def campaign_state(campaign_id: str, data: CampaignStateIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    row = await db.scalar(select(SmsCampaign).where(SmsCampaign.id == campaign_id).with_for_update())
    if not row:
        raise HTTPException(404, "Campaign not found")
    await require_campaign_visibility(db, user, row.id, SmsCampaignRecipient)
    transitions = {"start": ({"draft", "paused"}, "running"), "pause": ({"running"}, "paused"), "resume": ({"paused"}, "running"), "stop": ({"draft", "running", "paused"}, "stopped"), "emergency_stop": ({"draft", "running", "paused"}, "stopped")}
    allowed, target = transitions[data.action]
    if row.state not in allowed:
        raise HTTPException(409, f"Cannot {data.action} campaign from {row.state}")
    if target == "running":
        sender = await refresh_member_authorization(db, row.sender_user_id or row.owner_user_id)
    if target == "running":
        await require_campaign_recipients(db, row, SmsCampaignRecipient)
    now = utcnow()
    row.state = target
    if target == "paused":
        row.paused_at = now
    elif target == "running":
        row.paused_at = None
    else:
        row.stopped_at = now
        await park_uncertain_campaign_jobs(db, row.id, SmsCampaignRecipient)
        await db.execute(update(SmsCampaignRecipient).where(SmsCampaignRecipient.campaign_id == row.id, SmsCampaignRecipient.status == "pending").values(status="cancelled", failure_reason="Campaign stopped"))
    db.add(ActivityEvent(actor_user_id=user.id, event_type=f"campaign_{data.action}", summary=f"{data.action.replace('_', ' ').title()} SMS campaign {row.name}"))
    await db.commit()
    return {"id": row.id, "state": row.state}


def notification_payload(row: Notification) -> dict:
    return {
        "id": row.id, "kind": row.kind, "title": row.title, "body": row.body,
        "channel": row.channel, "lead_id": row.lead_id, "metadata": row.metadata_json,
        "read": row.read_at is not None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def notification_scope(user: User):
    recipients = select(OrganizationMembership.user_id).join(User, User.id == OrganizationMembership.user_id).where(
        OrganizationMembership.organization_id == user._forge_organization_id,
        OrganizationMembership.active.is_(True), User.active.is_(True))
    return (Notification.user_id.in_(recipients) & lead_reference_scope(user, Notification.lead_id)
            & notification_mailbox_scope(user))


@router.get("/notifications")
async def list_notifications(
    user: User = Depends(current_user), db: AsyncSession = Depends(db_session),
    unread_only: bool = Query(default=False), kind: str | None = Query(default=None, max_length=48),
    channel: str | None = Query(default=None, max_length=16), limit: int = Query(50, ge=1, le=200),
):
    query = select(Notification).where(notification_scope(user))
    if unread_only:
        query = query.where(Notification.read_at.is_(None))
    if kind:
        query = query.where(Notification.kind == kind)
    if channel:
        query = query.where(Notification.channel == channel)
    rows = (await db.scalars(query.order_by(Notification.created_at.desc()).limit(limit))).all()
    unread = await db.scalar(select(func.count(Notification.id)).where(
        notification_scope(user), Notification.read_at.is_(None)))
    return {"unread": unread or 0, "notifications": [notification_payload(row) for row in rows]}


@router.post("/notifications/{notification_id}/read")
async def mark_notification_read(notification_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    row = await db.scalar(select(Notification).where(Notification.id == notification_id, notification_scope(user)))
    if not row:
        raise HTTPException(404, "Notification not found")
    if row.read_at is None:
        row.read_at = utcnow()
    await db.commit()
    return notification_payload(row)


@router.post("/notifications/read-all")
async def mark_all_notifications_read(user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    result = await db.execute(update(Notification).where(
        notification_scope(user), Notification.read_at.is_(None)).values(read_at=utcnow()))
    await db.commit()
    return {"marked_read": result.rowcount or 0}


@router.post("/communications/inbound/sync")
async def trigger_inbound_sync(_: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    """Check phones and mailboxes for new replies right now, rather than waiting for the poller."""
    result = await run_inbound_cycle(db)
    await db.commit()
    return result


@router.get("/communications/sms/messages")
async def list_phone_messages(
    user: User = Depends(current_user), db: AsyncSession = Depends(db_session),
    device_id: str | None = Query(default=None, max_length=256),
    phone_number: str | None = Query(default=None, max_length=32),
    lead_id: str | None = Query(default=None, max_length=64),
    direction: str | None = Query(default=None, max_length=16),
    matched_only: bool = Query(default=False),
    search: str | None = Query(default=None, max_length=200),
    limit: int = Query(100, ge=1, le=500),
):
    """Texts pulled off the connected phones, filtered however the caller wants."""
    query = select(PhoneMessage)
    if user.role != "owner":
        # Exclude hidden leads and numbers associated with them.
        query = query.where(lead_reference_scope(user, PhoneMessage.lead_id),
                            PhoneMessage.phone_number.not_in(await hidden_phone_numbers(db, user)))
    if device_id:
        query = query.where(PhoneMessage.device_id == device_id)
    if phone_number:
        query = query.where(PhoneMessage.phone_number == (normalize_phone(phone_number) or phone_number))
    if lead_id:
        query = query.where(PhoneMessage.lead_id == lead_id)
    if direction:
        query = query.where(PhoneMessage.direction == direction)
    if matched_only:
        query = query.where(PhoneMessage.lead_id.is_not(None))
    if search:
        query = query.where(func.lower(PhoneMessage.body).like(f"%{search.strip().lower()}%"))
    rows = (await db.scalars(query.order_by(PhoneMessage.occurred_at.desc().nullslast(), PhoneMessage.imported_at.desc()).limit(limit))).all()
    return [{"id": row.id, "device_id": row.device_id, "direction": row.direction, "folder": row.folder,
             "phone_number": row.phone_number, "body": row.body, "lead_id": row.lead_id,
             "occurred_at": row.occurred_at.isoformat() if row.occurred_at else None,
             "imported_at": row.imported_at.isoformat() if row.imported_at else None} for row in rows]

@router.get("/command/calls")
async def command_calls(viewer: User = Depends(current_user), db: AsyncSession = Depends(db_session), limit: int = Query(100, ge=1, le=500)):
    rows = (await db.execute(select(CallSession, User).join(User, User.id == CallSession.user_id).where(lead_reference_scope(viewer, CallSession.lead_id), phone_reference_scope(viewer, CallSession.remote_number)).order_by(CallSession.started_at.desc()).limit(limit))).all()
    try:
        device_names = {item["id"]: item["name"] for item in await get_phone_devices()}
    except PhoneEngineError:
        device_names = {}
    return [{"id": call.id, "rep": user.display_name, "device_id": call.device_id, "device": device_names.get(call.device_id, call.device_id), "phone_number": call.remote_number, "state": call.state, "started_at": call.started_at.isoformat(), "connected_at": call.connected_at.isoformat() if call.connected_at else None, "ended_at": call.ended_at.isoformat() if call.ended_at else None, "connected_duration_seconds": call.connected_duration_seconds, "disposition": call.disposition} for call, user in rows]

@router.get("/command/security")
async def command_security(_: User = Depends(current_user), db: AsyncSession = Depends(db_session), limit: int = Query(100, ge=1, le=500)):
    events = (await db.scalars(select(ActivityEvent).where(ActivityEvent.event_type.in_(["authentication_failure", "permission_denied", "security_event"])).order_by(ActivityEvent.occurred_at.desc()).limit(limit))).all()
    return {"operator_mode": "token-login", "events": [{"type": event.event_type, "summary": event.summary, "occurred_at": event.occurred_at.isoformat()} for event in events]}

@router.get("/command/outbound-reservations")
async def command_outbound_reservations(_: User = Depends(current_user), db: AsyncSession = Depends(db_session),
        limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0, le=100000)):
    """Read-only reconciliation queue. Never replay or mark a send delivered here."""
    organization_id = organization_for(db)
    rows = (await db.scalars(select(OutboundReservation).where(
        OutboundReservation.organization_id == organization_id, OutboundReservation.state == "reserved",
        # Opaque private manual claims are not a shared CRM history feed.
        or_(OutboundReservation.scope != "manual", OutboundReservation.parent_id != OutboundReservation.item_id),
    ).order_by(OutboundReservation.created_at, OutboundReservation.operation_key).offset(offset).limit(limit))).all()
    return {"items": [{"operation_key": row.operation_key, "scope": row.scope,
        "parent_id": row.parent_id, "item_id": row.item_id, "channel": row.channel,
        "state": row.state, "created_at": row.created_at.isoformat()} for row in rows]}


@router.get("/command/system-health")
async def command_system_health(user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    users = await db.scalar(select(func.count(User.id)).where(User.active.is_(True)))
    running_campaigns = await db.scalar(select(func.count(SmsCampaign.id)).where(SmsCampaign.state == "running", campaign_scope(user, SmsCampaign.id, SmsCampaignRecipient, summary=True)))
    try:
        health = await phone_request("GET", "/health", user_id=user.id)
        devices = await get_phone_devices()
        phone_engine = "reachable" if health.get("ok", True) is not False else "error"
        connected_devices = sum(1 for item in devices if item["connected"])
    except PhoneEngineError:
        phone_engine = "unreachable"
        connected_devices = 0
    try:
        wa_health = await wa_request("GET", "/health", user_id=user.id)
        wa_engine = "linked" if wa_health.get("connected") else "unlinked"
    except WaEngineError:
        wa_engine = "unreachable"
    return {"database": "reachable", "active_users": users or 0, "phone_engine": phone_engine, "connected_devices": connected_devices, "wa_engine": wa_engine, "running_campaigns": running_campaigns or 0, "checked_at": utcnow().isoformat()}


class PhoneClassificationIn(BaseModel):
    phone_number: str = Field(min_length=7, max_length=32)
    classification: str
    confidence: int = Field(default=100, ge=0, le=100)
    source: str = Field(default="manual", max_length=80)
    disconnected: bool = False
    do_not_sms: bool = False
    do_not_engage: bool = False

    @field_validator("classification")
    @classmethod
    def validate_classification(cls, value: str) -> str:
        if value not in {"mobile", "landline", "unknown", "invalid"}:
            raise ValueError("Invalid phone classification")
        return value

@router.put("/phones/classification")
async def upsert_phone_classification(data: PhoneClassificationIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    number = normalize_phone(data.phone_number)
    if not number:
        raise HTTPException(422, "Invalid phone number")
    await require_phone_recipient_access(db, user, None, number)
    row = await db.get(PhoneClassification, number) or PhoneClassification(phone_number=number)
    for key, value in data.model_dump(exclude={"phone_number"}).items():
        setattr(row, key, value)
    row.verified_at = utcnow()
    db.add(row)
    await db.commit()
    return {"phone_number": row.phone_number, "classification": row.classification, "verified_at": row.verified_at.isoformat()}

@router.get("/command/phone-classifications")
async def phone_classifications(user: User = Depends(current_user), db: AsyncSession = Depends(db_session), limit: int = Query(200, ge=1, le=1000)):
    rows = (await db.scalars(select(PhoneClassification).where(phone_reference_scope(user, PhoneClassification.phone_number)).order_by(PhoneClassification.verified_at.desc()).limit(limit))).all()
    return [{"phone_number": r.phone_number, "classification": r.classification, "confidence": r.confidence, "source": r.source, "verified_at": r.verified_at.isoformat() if r.verified_at else None, "disconnected": r.disconnected, "do_not_sms": r.do_not_sms, "do_not_engage": r.do_not_engage} for r in rows]

class MailboxIn(BaseModel):
    owner_user_id: str
    email_address: str = Field(min_length=3, max_length=320)
    display_name: str = Field(min_length=1, max_length=160)

@router.post("/mailboxes")
async def create_mailbox(data: MailboxIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    if data.owner_user_id != user.id:
        raise HTTPException(403, "Connect your own mailbox")
    if not is_company_mailbox(data.email_address):
        raise HTTPException(422, "Connect a personal mailbox using the provider connection with account-holder consent")
    existing = await db.scalar(select(Mailbox).where(func.lower(Mailbox.email_address) == data.email_address.strip().lower()))
    if existing:
        raise HTTPException(409, "Mailbox already exists")
    row = Mailbox(owner_user_id=data.owner_user_id, email_address=data.email_address.strip().lower(), display_name=data.display_name.strip())
    db.add(row)
    await db.commit()
    return {"id": row.id, "sync_state": row.sync_state}


class MailboxConnectIn(BaseModel):
    setup: Literal["auto", "ionos"] | None = None
    email_address: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=200)
    display_name: str | None = Field(default=None, max_length=160)
    # Optional outbound-only mailbox; only its connector may change credentials.
    owner_user_id: str | None = Field(default=None, max_length=36)
    send_only: bool = False
    personal_consent: bool = False

    @field_validator("email_address")
    @classmethod
    def valid_email(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized.count("@") != 1 or normalized.startswith("@") or normalized.endswith("@"):
            raise ValueError("Enter a valid email address")
        return normalized


@router.post("/mailboxes/connect")
async def connect_mailbox(data: MailboxConnectIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    """Verify the mailbox transports before saving credentials and importing the full work-mail history."""
    await require_mailbox_connection_allowed(db, user, data.email_address)
    if not is_company_mailbox(data.email_address) and not data.personal_consent:
        raise HTTPException(403, "The personal mailbox holder must authorize this connection")
    matching = (await db.scalars(select(Mailbox).where(func.lower(Mailbox.email_address) == data.email_address).limit(2))).all()
    if len(matching) > 1:
        raise HTTPException(409, "Multiple mailbox records use this address; resolve the duplicate records before reconnecting")
    existing = matching[0] if matching else None
    if existing and existing.owner_user_id != user.id:
        raise HTTPException(409, "That mailbox is already connected by another operator")
    owner_user_id = user.id
    if data.owner_user_id and data.owner_user_id != user.id:
        raise HTTPException(403, "Connect your own mailbox")
    try:
        setup_args = (data.setup,) if data.setup else ()
        connected = await run_in_threadpool(autoconnect, data.email_address, data.password,
                                            *setup_args, **({"send_only": True} if data.send_only else {}))
    except (UnsupportedProviderError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    except MailAutoconnectError as exc:
        raise HTTPException(503, str(exc)) from exc

    mailbox = existing or Mailbox(owner_user_id=owner_user_id, email_address=data.email_address)
    if existing and data.owner_user_id and existing.owner_user_id != owner_user_id:
        raise HTTPException(409, "Existing mailbox ownership cannot be changed by reconnecting")
    mailbox.send_only = data.send_only
    mailbox.display_name = (data.display_name or mailbox.display_name or data.email_address).strip()
    mailbox.enabled = True
    mailbox.login_username = connected.login_username
    mailbox.password_encrypted = encrypt_secret(data.password)
    mailbox.imap_host, mailbox.imap_port, mailbox.imap_use_ssl = connected.imap_host, connected.imap_port, connected.imap_use_ssl
    mailbox.smtp_host, mailbox.smtp_port, mailbox.smtp_use_tls = connected.smtp_host, connected.smtp_port, connected.smtp_use_tls
    mailbox.provider_label = connected.label
    mailbox.sync_state = "connecting"
    db.add(mailbox)
    await db.flush()

    if not is_company_mailbox(mailbox.email_address):
        mailbox.sync_state = "connected"
        mailbox.last_sync_at = None
        mailbox.last_sync_error = None
        await db.commit()
        return {"mailbox_id": mailbox.id, "email_address": mailbox.email_address, "provider": connected.label, "provider_backed": True, "folders_synced": 0, "messages_imported": 0}
    if mailbox.send_only:
        mailbox.sync_state = "connected"
        mailbox.last_sync_at = None
        mailbox.last_sync_error = None
        db.add(ActivityEvent(actor_user_id=user.id, event_type="mailbox_connected", summary=f"Connected {data.email_address} (send only)", metadata_json={"provider": connected.label, "mailbox_id": mailbox.id}))
        await db.commit()
        return {"mailbox_id": mailbox.id, "email_address": mailbox.email_address, "provider": connected.label,
                "send_only": True, "folders_synced": 0, "messages_imported": 0}
    try:
        summary = await sync_mailbox(db, mailbox, data.password)
    except MailFetchError as exc:
        mailbox.sync_state = "error"
        mailbox.last_sync_error = str(exc)
        await db.commit()
        raise HTTPException(502, f"Connected, but the first mail sync failed: {exc}") from exc

    db.add(ActivityEvent(actor_user_id=user.id, event_type="mailbox_connected", summary=f"Connected {data.email_address}", metadata_json={"provider": connected.label, "mailbox_id": mailbox.id}))
    await db.commit()
    return {"mailbox_id": mailbox.id, "email_address": mailbox.email_address, "provider": connected.label, **summary}


@router.post("/mailboxes/{mailbox_id}/disconnect", status_code=204)
async def disconnect_personal_mailbox(mailbox_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    mailbox = await db.get(Mailbox, mailbox_id, with_for_update=True)
    if (getattr(user, "_forge_work_actor_id", None) or not mailbox or mailbox.owner_user_id != user.id or is_company_mailbox(mailbox.email_address)):
        raise HTTPException(404, "Personal mailbox not found")
    # Only the connector can disconnect this mailbox. No provider mail is deleted.
    from forge_backend.services.mailbox_access import clear_personal_mailbox_credentials
    await clear_personal_mailbox_credentials(db, user.id, mailbox_id=mailbox_id)
    await db.commit()


@router.post("/mailboxes/{mailbox_id}/sync")
async def resync_mailbox(mailbox_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    mailbox = await db.get(Mailbox, mailbox_id)
    if not mailbox or not await mailbox_accessible(db, user, mailbox):
        raise HTTPException(404, "Mailbox not found")
    if mailbox.send_only:
        raise HTTPException(409, "This is a send-only mailbox; reconnect with receiving enabled to synchronize mail")
    if not is_company_mailbox(mailbox.email_address):
        folders, _ = await read_private_mail(mailbox, user, folders_only=True)
        return {"mailbox_id": mailbox.id, "provider_backed": True, "folders_synced": 0, "messages_imported": 0, "provider_folders": len(folders)}
    password = decrypt_secret(mailbox.password_encrypted)
    if not password:
        raise HTTPException(503, "Email is not configured for this mailbox")
    try:
        summary = await sync_mailbox(db, mailbox, password)
    except MailFetchError as exc:
        mailbox.sync_state = "error"
        mailbox.last_sync_error = str(exc)
        await db.commit()
        raise HTTPException(502, str(exc)) from exc
    except IntegrityError as exc:
        # The background poller can be mid-sync on this exact mailbox at the
        # same moment a rep clicks "Sync now" -- both inserting the same new
        # message races the (folder_id, remote_uid) uniqueness constraint.
        # Not a real failure, just a collision; the other sync already has it.
        await db.rollback()
        raise HTTPException(409, "This mailbox is already syncing — try again in a moment") from exc
    await db.commit()
    return {"mailbox_id": mailbox.id, **summary}


@router.get("/mailboxes/{mailbox_id}/deliverability")
async def mailbox_deliverability(mailbox_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    """Is this address's domain set up so its mail is trusted rather than junked?"""
    mailbox = await db.get(Mailbox, mailbox_id)
    if not mailbox or not await mailbox_accessible(db, user, mailbox):
        raise HTTPException(404, "Mailbox not found")
    domain = mailbox.email_address.rsplit("@", 1)[-1]
    try:
        report = await run_in_threadpool(check_domain, domain)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return report.as_dict()


@router.get("/command/mailboxes")
async def command_mailboxes(user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    rows = (await db.scalars(select(Mailbox).where(mailbox_scope(user), or_(company_mailbox_scope(), Mailbox.enabled.is_(True))).order_by(Mailbox.display_name))).all()
    return [{"id": r.id, "owner_user_id": r.owner_user_id, "email_address": r.email_address, "display_name": r.display_name, "enabled": r.enabled, "sync_state": r.sync_state, "last_sync_at": r.last_sync_at.isoformat() if r.last_sync_at else None} for r in rows]

@router.get("/mailboxes")
async def list_mailboxes(
    user: User = Depends(current_user), db: AsyncSession = Depends(db_session),
    owner_user_id: str | None = Query(default=None, max_length=36),
    sync_state: str | None = Query(default=None, max_length=32),
    search: str | None = Query(default=None, max_length=320),
    send_only: bool | None = Query(default=None),
    sendable_only: bool = Query(default=False),
):
    query = select(Mailbox).where(Mailbox.enabled.is_(True))
    query = query.where(mailbox_scope(user))
    if owner_user_id:
        query = query.where(Mailbox.owner_user_id == owner_user_id)
    if sync_state:
        query = query.where(Mailbox.sync_state == sync_state)
    if send_only is not None:
        query = query.where(Mailbox.send_only.is_(send_only))
    if sendable_only:
        query = query.where(Mailbox.smtp_host != "", Mailbox.password_encrypted != "")
    if search:
        term = f"%{search.strip().lower()}%"
        query = query.where(or_(func.lower(Mailbox.email_address).like(term), func.lower(Mailbox.display_name).like(term)))
    rows = (await db.scalars(query.order_by(Mailbox.display_name))).all()
    return [{"id": row.id, "owner_user_id": row.owner_user_id, "email_address": row.email_address, "display_name": row.display_name, "provider": row.provider_label, "send_only": row.send_only, "sync_state": row.sync_state, "last_sync_at": row.last_sync_at.isoformat() if row.last_sync_at else None, "last_sync_error": row.last_sync_error} for row in rows]


@router.get("/mailboxes/{mailbox_id}/folders")
async def mailbox_folders(mailbox_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    mailbox = await db.get(Mailbox, mailbox_id)
    if not mailbox or not await mailbox_accessible(db, user, mailbox):
        raise HTTPException(404, "Mailbox not found")
    if is_company_mailbox(mailbox.email_address):
        rows = (await db.scalars(select(MailFolder).where(MailFolder.mailbox_id == mailbox_id).order_by(MailFolder.display_name))).all()
    else:
        rows, _ = await read_private_mail(mailbox, user, folders_only=True)
    return [{"id": r.id, "name": r.display_name, "remote_name": r.remote_name, "special_use": r.special_use} for r in rows]

@router.get("/calls/{call_id}/transcript")
async def call_transcript(call_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    call = await db.get(CallSession, call_id)
    if not call:
        raise HTTPException(404, "Call not found")
    await require_phone_recipient_access(db, user, call.lead_id, call.remote_number)
    recording = await db.scalar(select(CallRecording).where(CallRecording.call_session_id == call_id))
    if not recording:
        return {"state": "not_available", "reason": "No recording has been uploaded"}
    transcript = await db.scalar(select(CallTranscript).where(CallTranscript.recording_id == recording.id))
    if not transcript:
        return {"state": recording.transcript_state}
    return {"state": "completed", "text": transcript.text, "segments": transcript.segments_json, "summary": transcript.summary, "action_items": transcript.action_items_json, "confidence": transcript.confidence, "completed_at": transcript.completed_at.isoformat() if transcript.completed_at else None}

@router.get("/command/integration-readiness")
async def integration_readiness(user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    mailbox_count = await db.scalar(select(func.count(Mailbox.id)).where(mailbox_scope(user), Mailbox.enabled.is_(True)))
    verified_mobile = await db.scalar(select(func.count(PhoneClassification.phone_number)).where(PhoneClassification.classification == "mobile", PhoneClassification.do_not_sms.is_(False), PhoneClassification.disconnected.is_(False), phone_reference_scope(user, PhoneClassification.phone_number)))
    pending_recordings = await db.scalar(select(func.count(CallRecording.id)).join(CallSession, CallSession.id == CallRecording.call_session_id).where(CallRecording.transcript_state.in_(["pending", "processing"]), lead_reference_scope(user, CallSession.lead_id), phone_reference_scope(user, CallSession.remote_number)))
    connected_mailboxes = await db.scalar(select(func.count(Mailbox.id)).where(mailbox_scope(user), Mailbox.enabled.is_(True), Mailbox.smtp_host != ""))
    smtp_configured = bool(connected_mailboxes)
    try:
        phone_health = await phone_request("GET", "/health", user_id=user.id)
        devices = await get_phone_devices()
        connected_devices = sum(1 for item in devices if item["connected"])
        phone_operational = bool(phone_health.get("ok", True) is not False and connected_devices)
    except PhoneEngineError:
        connected_devices = 0
        phone_operational = False
    return {"mailboxes_configured": mailbox_count or 0, "connected_devices": connected_devices, "verified_mobile_numbers": verified_mobile or 0, "pending_transcriptions": pending_recordings or 0, "email_transport_configured": smtp_configured, "email_operational": False, "email_live_test_required": bool(mailbox_count and smtp_configured), "phone_engine_operational": phone_operational, "checked_at": utcnow().isoformat()}

class CampaignBulkRecipientIn(BaseModel):
    job_id: UUID | None = None
    lead_id: str = Field(min_length=1, max_length=64)
    phone_number: str = Field(min_length=7, max_length=32)


class CampaignRecipientsBulkIn(BaseModel):
    preview: bool = False
    require_all: bool = False
    recipients: list[CampaignBulkRecipientIn] = Field(default_factory=list, min_length=1, max_length=1000)


def render_campaign_text(text: str, lead: Lead) -> str:
    first_name = (lead.contact_name or "").strip().split(" ", 1)[0]
    return text.replace("{{name}}", first_name).replace("{{company}}", lead.company_name or "")


def render_campaign_message(template: SmsTemplate, lead: Lead) -> str:
    return render_campaign_text(template.body, lead)


@router.post("/sms/campaigns/{campaign_id}/recipients/bulk")
async def add_campaign_recipients_bulk(
    campaign_id: str,
    data: CampaignRecipientsBulkIn,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(db_session),
):
    campaign = await db.scalar(select(SmsCampaign).where(SmsCampaign.id == campaign_id).with_for_update())
    if not campaign:
        raise HTTPException(404, "Campaign not found")
    await require_campaign_visibility(db, user, campaign.id, SmsCampaignRecipient)
    if campaign.state != "draft":
        raise HTTPException(409, "Recipients can only be added to a draft campaign")
    sender = await refresh_member_authorization(db, campaign.sender_user_id or campaign.owner_user_id)
    template = await db.get(SmsTemplate, campaign.template_id)
    if not template or not template.active:
        raise HTTPException(422, "Campaign template is unavailable")
    accepted = 0
    accepted_recipients = []
    rejected: list[dict] = []
    for item in data.recipients:
        normalized_number = normalize_phone(item.phone_number)
        if not normalized_number:
            rejected.append({"lead_id": item.lead_id, "reason": "Invalid phone number"})
            continue
        lead = await resolve_lead(db, item.lead_id)
        if not lead or (not await lead_accessible(db, user, lead)):
            rejected.append({"lead_id": item.lead_id, "reason": "Lead not found"})
            continue
        identity = await db.scalar(select(LeadContactIdentity).where(LeadContactIdentity.lead_id == lead.id, LeadContactIdentity.kind == "phone", LeadContactIdentity.normalized_value == normalized_number))
        if not identity:
            rejected.append({"lead_id": item.lead_id, "reason": "Phone number is not attached to this lead"})
            continue
        reason = await campaign_block_reason(db, lead.id, campaign.channel or "sms", normalized_number)
        if reason:
            rejected.append({"lead_id": item.lead_id, "reason": reason})
            continue
        if not data.preview and await campaign_job_replay(db, SmsCampaignRecipient, campaign.id, item.job_id,
                lead.id, "phone_number", normalized_number):
            accepted += 1
            continue
        classification = await db.get(PhoneClassification, normalized_number)
        if data.preview:
            accepted_recipients.append({"lead_id": item.lead_id, "phone_number": normalized_number})
        else:
            db.add(SmsCampaignRecipient(
                **({"id": str(item.job_id)} if item.job_id else {}),
                campaign_id=campaign.id,
                lead_id=lead.id,
                phone_number=normalized_number,
                mobile_classification=classification.classification if classification else "unverified",
                rendered_message=render_campaign_message(template, lead),
                template_version=template.version,
            ))
        accepted += 1
    if data.preview:
        return {"preview": True, "accepted": accepted, "accepted_recipients": accepted_recipients, "rejected": rejected}
    await reject_partial_commit(db, data.require_all, rejected)
    await db.commit()
    return {"accepted": accepted, "rejected": rejected}


@router.get("/sms/campaigns/{campaign_id}/audience-review")
async def review_sms_audience(campaign_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    campaign = await db.get(SmsCampaign, campaign_id)
    if not campaign:
        raise HTTPException(404, "Campaign not found")
    await require_campaign_visibility(db, user, campaign.id, SmsCampaignRecipient)
    return await audience_snapshot(db, campaign, SmsCampaignRecipient, "phone_number")


@router.post("/sms/campaigns/{campaign_id}/enqueue-next")
async def enqueue_campaign_recipient(campaign_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    from forge_backend.services.campaign_engine import enqueue_next_recipient
    campaign = await db.scalar(select(SmsCampaign).where(SmsCampaign.id == campaign_id).with_for_update())
    if not campaign:
        raise HTTPException(404, "Campaign not found")
    await require_campaign_visibility(db, user, campaign.id, SmsCampaignRecipient)
    result = await enqueue_next_recipient(db, campaign)
    await db.commit()
    return result

@router.get("/sms/campaigns/{campaign_id}/results")
async def campaign_results(campaign_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    campaign = await db.get(SmsCampaign, campaign_id)
    if not campaign:
        raise HTTPException(404, "Campaign not found")
    if not await db.scalar(select(campaign_scope(user, campaign.id, SmsCampaignRecipient, summary=True))):
        raise HTTPException(404, "Campaign not found")
    rows = (await db.scalars(select(SmsCampaignRecipient).where(
        SmsCampaignRecipient.campaign_id == campaign_id,
        campaign_recipient_scope(user, SmsCampaignRecipient)).order_by(SmsCampaignRecipient.id))).all()
    return [{"id": x.id, "lead_id": x.lead_id, "phone_number": x.phone_number, "status": x.status, "attempt_count": x.attempt_count, "device_id": x.device_id, "accepted_at": x.accepted_at.isoformat() if x.accepted_at else None, "sent_at": x.sent_at.isoformat() if x.sent_at and x.status in {"sent", "delivered", "completed"} else None, "failure_reason": x.failure_reason} for x in rows]

class MailFolderImportIn(BaseModel):
    remote_name: str = Field(min_length=1, max_length=500)
    uid_validity: str | None = Field(default=None, max_length=80)
    special_use: str | None = Field(default=None, max_length=40)

@router.post("/mailboxes/{mailbox_id}/folders/import")
async def import_mail_folder(mailbox_id: str, data: MailFolderImportIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    mailbox = await db.get(Mailbox, mailbox_id)
    if not mailbox or not await mailbox_accessible(db, user, mailbox): raise HTTPException(404, "Mailbox not found")
    if not is_company_mailbox(mailbox.email_address):
        raise HTTPException(409, "Private folders must be managed at the provider")
    from forge_backend.services.mail_sync import upsert_folder
    folder = await upsert_folder(db, mailbox, data.remote_name, data.uid_validity, data.special_use)
    await db.commit(); return {"id": folder.id, "display_name": folder.display_name}

class MailMessageImportIn(BaseModel):
    remote_uid: str = Field(min_length=1, max_length=80)
    message_id: str | None = None
    in_reply_to: str | None = None
    references: list[str] = Field(default_factory=list)
    sender: dict = Field(default_factory=dict)
    recipients: dict = Field(default_factory=dict)
    subject: str = ""
    body_text: str = ""
    body_html: str = ""
    flags: list[str] = Field(default_factory=list)
    attachments: list[dict] = Field(default_factory=list)
    sent_at: str | None = None
    received_at: str | None = None

class MailMessageActionIn(BaseModel):
    action: str = Field(min_length=1, max_length=32)
    folder: str | None = Field(default=None, max_length=32)

    @field_validator("action")
    @classmethod
    def valid_action(cls, value: str) -> str:
        if value not in {"read", "unread", "move"}:
            raise ValueError("Unsupported mail action")
        return value

class MailDraftIn(BaseModel):
    mailbox_id: str
    draft_id: str | None = Field(default=None, max_length=36)
    expected_saved_at: datetime | None = None
    to: list[str] = Field(default_factory=list)
    cc: list[str] = Field(default_factory=list)
    bcc: list[str] = Field(default_factory=list)
    subject: str = Field(default="", max_length=2000)
    body: str = Field(default="", max_length=2_000_000)
    attachments: list[dict] = Field(default_factory=list, max_length=20)

@router.post("/communications/email/drafts")
async def create_email_draft(data: MailDraftIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    mailbox = await db.get(Mailbox, data.mailbox_id)
    if not mailbox or not await mailbox_accessible(db, user, mailbox):
        raise HTTPException(404, "Mailbox not found")
    if not is_company_mailbox(mailbox.email_address):
        raise HTTPException(409, "Private draft saving requires provider-side draft support")
    if data.draft_id:
        row = await db.get(MailMessage, data.draft_id, with_for_update=True, populate_existing=True)
        folder = await db.get(MailFolder, row.folder_id) if row else None
        if (not row or row.mailbox_id != mailbox.id or not folder or folder.mailbox_id != mailbox.id
                or _mail_folder_kind(folder) != "drafts" or not row.remote_uid.startswith("local-draft-")
                or not await mailbox_accessible(db, user, mailbox)):
            raise HTTPException(404, "Editable local draft not found")
        if data.expected_saved_at is None or as_utc(row.imported_at) != data.expected_saved_at:
            raise HTTPException(409, "Draft changed. Reload before saving.")
    else:
        if data.expected_saved_at is not None:
            raise HTTPException(422, "A saved draft ID is required")
        # Serialize local folder creation for SMTP-only mailboxes and providers
        # which do not advertise a Drafts folder. This is CRM-local storage,
        # not a claim that a provider folder or provider draft was created.
        mailbox = await db.get(Mailbox, mailbox.id, with_for_update=True, populate_existing=True)
        if not mailbox or not await mailbox_accessible(db, user, mailbox):
            raise HTTPException(404, "Mailbox not found")
        folders = list((await db.scalars(select(MailFolder).where(MailFolder.mailbox_id == mailbox.id)
                                         .order_by(MailFolder.id))).all())
        folder = next((item for item in folders if _mail_folder_kind(item) == "drafts"), None)
        if not folder:
            folder = MailFolder(mailbox_id=mailbox.id, remote_name=f"local-drafts-{uuid4()}",
                                display_name="Drafts", special_use="drafts")
            db.add(folder)
            await db.flush()
        row = MailMessage(mailbox_id=mailbox.id, folder_id=folder.id, remote_uid=f"local-draft-{uuid4()}",
            sender_json={"address": mailbox.email_address, "name": mailbox.display_name or ""}, flags_json=["draft"],
            inbound_processed_at=utcnow())
        db.add(row)
    row.recipients_json = {"to": data.to, "cc": data.cc, "bcc": data.bcc}
    row.subject, row.body_text, row.attachments_json = data.subject, data.body, data.attachments
    row.imported_at = utcnow()
    await db.commit()
    return {"id": row.id, "folder": "drafts", "saved_at": row.imported_at.isoformat()}


@router.patch("/communications/email/messages/{message_id}")
async def update_email_message(message_id: str, data: MailMessageActionIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    row = await db.get(MailMessage, message_id, with_for_update=True, populate_existing=True)
    mailbox = await db.get(Mailbox, row.mailbox_id) if row else None
    if not row or not mailbox or not is_company_mailbox(mailbox.email_address) or not await mailbox_accessible(db, user, mailbox):
        raise HTTPException(404, "Message not found")
    flags = {str(flag).lower() for flag in (row.flags_json or [])}
    if data.action in {"read", "unread"} and not row.remote_uid.startswith("local-draft-"):
        folder = await db.get(MailFolder, row.folder_id)
        password = decrypt_secret(mailbox.password_encrypted)
        if not folder or not password or not mailbox.imap_host or mailbox.send_only:
            raise HTTPException(409, "This message cannot be updated through the connected mailbox")
        from forge_backend.services.mail_fetch import MailFetchError, set_message_seen
        try:
            await run_in_threadpool(set_message_seen, mailbox.imap_host, mailbox.imap_port,
                mailbox.login_username or mailbox.email_address, password, folder.remote_name,
                row.remote_uid, data.action == "read")
        except MailFetchError as exc:
            raise HTTPException(409, str(exc)) from exc
    if data.action == "read": flags.update({"seen", "\\seen"})
    elif data.action == "unread": flags.difference_update({"seen", "\\seen"})
    elif data.action == "move":
        target = (data.folder or "").strip().lower()
        if target not in {"inbox", "archive", "spam", "trash"}:
            raise HTTPException(422, "Unsupported mail folder")
        folders = list((await db.scalars(select(MailFolder).where(MailFolder.mailbox_id == row.mailbox_id))).all())
        folder = next((item for item in folders if _mail_folder_kind(item) == target), None)
        if not folder:
            raise HTTPException(409, f"The connected mailbox has no {target} folder")
        if folder.id != row.folder_id:
            source = next((item for item in folders if item.id == row.folder_id), None)
            password = decrypt_secret(mailbox.password_encrypted)
            if not source or not password or not mailbox.imap_host or mailbox.send_only:
                raise HTTPException(409, "This message cannot be moved through the connected mailbox")
            from forge_backend.services.mail_fetch import MailFetchError, MailMoveUncertain, move_message
            try:
                new_uid = await run_in_threadpool(move_message, mailbox.imap_host, mailbox.imap_port,
                    mailbox.login_username or mailbox.email_address, password,
                    source.remote_name, folder.remote_name, row.remote_uid)
            except MailMoveUncertain as exc:
                raise HTTPException(409, str(exc)) from exc
            except MailFetchError as exc:
                raise HTTPException(409, str(exc)) from exc
            row.folder_id, row.remote_uid = folder.id, new_uid
    row.flags_json = sorted(flags)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "Mailbox changed; sync and check the message before trying again") from exc
    return {"id": row.id, "flags": row.flags_json, "folder": _mail_folder_kind(await db.get(MailFolder, row.folder_id))}

@router.post("/mailboxes/{mailbox_id}/folders/{folder_id}/messages/import")
async def import_mail_message(mailbox_id: str, folder_id: str, data: MailMessageImportIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    mailbox=await db.get(Mailbox,mailbox_id); folder=await db.get(MailFolder,folder_id)
    if not mailbox or not folder or folder.mailbox_id != mailbox.id or not await mailbox_accessible(db, user, mailbox): raise HTTPException(404,"Mailbox or folder not found")
    if not is_company_mailbox(mailbox.email_address):
        raise HTTPException(409, "Private messages cannot be imported into Aurora")
    from forge_backend.services.mail_sync import upsert_message
    row,created=await upsert_message(db,mailbox,folder,data.model_dump())
    await db.commit(); return {"id":row.id,"created":created}

@router.get("/mailboxes/{mailbox_id}/messages")
async def list_mail_messages(
    mailbox_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session),
    folder_id: str | None = None, limit: int = Query(100,ge=1,le=500),
    search: str | None = Query(default=None, max_length=200),
    sender: str | None = Query(default=None, max_length=320),
    lead_id: str | None = Query(default=None, max_length=64),
    matched_only: bool = Query(default=False),
    since: datetime | None = Query(default=None),
    until: datetime | None = Query(default=None),
    history_page: Annotated[int, Query(ge=0)] = 0,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """Private history: select a provider page, then offset within its filtered rows.

    Work history: offset within the complete stored, filtered result.
    The default first page and response shape remain unchanged.
    """
    mailbox=await db.get(Mailbox,mailbox_id)
    if not mailbox or not await mailbox_accessible(db, user, mailbox): raise HTTPException(404,"Mailbox not found")
    if not is_company_mailbox(mailbox.email_address):
        if lead_id or matched_only:
            return []
        _, rows = await read_private_mail(mailbox, user, page=history_page)
        rows = [m for m in rows if (not folder_id or m.folder_id == folder_id)
            and (not since or (m.received_at and m.received_at >= as_utc(since)))
            and (not until or (m.received_at and m.received_at <= as_utc(until)))
            and (not sender or (m.sender_json or {}).get("address", "").lower() == sender.strip().lower())
            and (not search or search.strip().lower() in (m.subject + " " + m.body_text).lower())]
        rows.sort(key=lambda m: (m.received_at or m.imported_at, m.id), reverse=True)
        rows = rows[offset:offset + limit]
    else:
        if history_page:
            raise HTTPException(422, "Use offset for stored work mail history")
        query=select(MailMessage).where(MailMessage.mailbox_id==mailbox.id, lead_reference_scope(user, MailMessage.lead_id))
        if folder_id: query=query.where(MailMessage.folder_id==folder_id)
        if lead_id: query=query.where(MailMessage.lead_id==lead_id)
        if matched_only: query=query.where(MailMessage.lead_id.is_not(None))
        if since: query=query.where(MailMessage.received_at >= since)
        if until: query=query.where(MailMessage.received_at <= until)
        if sender: query=query.where(func.lower(MailMessage.sender_json["address"].as_string()) == sender.strip().lower())
        if search:
            term=f"%{search.strip().lower()}%"
            query=query.where(or_(func.lower(MailMessage.subject).like(term), func.lower(MailMessage.body_text).like(term)))
        rows=(await db.scalars(query.order_by(MailMessage.received_at.desc().nullslast(),MailMessage.imported_at.desc(),MailMessage.id.desc()).offset(offset).limit(limit))).all()
    # Also protect mail stored before the strict sanitizer was introduced.
    from forge_backend.services.mail_sync import sanitize_incoming_html
    result = []
    for m in rows:
        safe_html, newly_blocked = sanitize_incoming_html(m.body_html)
        result.append({"id": m.id, "folder_id": m.folder_id, "message_id": m.message_id, "in_reply_to": m.in_reply_to, "references": m.references_json, "subject": m.subject, "sender": m.sender_json, "recipients": m.recipients_json, "body_text": m.body_text, "body_html": safe_html, "tracking_pixels_blocked": (m.tracking_pixels_blocked or 0) + newly_blocked, "flags": m.flags_json, "lead_id": m.lead_id, "sent_at": m.sent_at.isoformat() if m.sent_at else None, "received_at": m.received_at.isoformat() if m.received_at else None, "attachments": m.attachments_json, "saved_at": m.imported_at.isoformat() if m.remote_uid.startswith("local-draft-") else None})
    return result

@router.get("/command/overview")
async def command_overview(user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    counts = {}
    for key, model in (("users",User),("campaigns",SmsCampaign),("mailboxes",Mailbox),("calls",CallSession)):
        query = select(func.count()).select_from(model)
        if model is Mailbox:
            query = query.where(mailbox_scope(user))
        elif model is SmsCampaign:
            query = query.where(campaign_scope(user, SmsCampaign.id, SmsCampaignRecipient, summary=True))
        elif model is CallSession:
            query = query.where(lead_reference_scope(user, CallSession.lead_id), phone_reference_scope(user, CallSession.remote_number))
        counts[key] = await db.scalar(query) or 0
    counts["running_campaigns"] = await db.scalar(select(func.count(SmsCampaign.id)).where(SmsCampaign.state=="running", campaign_scope(user, SmsCampaign.id, SmsCampaignRecipient, summary=True))) or 0
    try:
        counts["connected_devices"] = sum(1 for item in await get_phone_devices() if item["connected"])
    except PhoneEngineError:
        counts["connected_devices"] = 0
    counts["security_events"] = await db.scalar(select(func.count(ActivityEvent.id)).where(ActivityEvent.event_type.in_(["authentication_failure","permission_denied","security_event"]))) or 0
    counts["generated_at"] = utcnow().isoformat()
    return counts

@router.get("/command/sms-activity")
async def command_sms_activity(user: User = Depends(current_user), db: AsyncSession = Depends(db_session), limit: int = Query(100,ge=1,le=500)):
    rows=(await db.scalars(select(SmsCampaignRecipient).where(campaign_recipient_scope(user, SmsCampaignRecipient)).order_by(func.coalesce(SmsCampaignRecipient.sent_at, SmsCampaignRecipient.accepted_at).desc().nullslast(),SmsCampaignRecipient.id.desc()).limit(limit))).all()
    return [{"campaign_id":x.campaign_id,"lead_id":x.lead_id,"phone_number":x.phone_number,"status":x.status,"device_id":x.device_id,"attempt_count":x.attempt_count,"accepted_at":x.accepted_at.isoformat() if x.accepted_at else None,"sent_at":x.sent_at.isoformat() if x.sent_at and x.status in {"sent", "delivered", "completed"} else None,"failure_reason":x.failure_reason} for x in rows]

@router.get("/command/email-activity")
async def command_email_activity(user: User = Depends(current_user), db: AsyncSession = Depends(db_session), limit: int = Query(100,ge=1,le=500)):
    rows=(await db.scalars(select(MailMessage).where(MailMessage.mailbox_id.in_(select(Mailbox.id).where(company_mailbox_scope())), lead_reference_scope(user, MailMessage.lead_id)).order_by(MailMessage.received_at.desc().nullslast(),MailMessage.imported_at.desc()).limit(limit))).all()
    return [{"mailbox_id":x.mailbox_id,"folder_id":x.folder_id,"subject":x.subject,"sender":x.sender_json,"received_at":x.received_at.isoformat() if x.received_at else None,"flags":x.flags_json} for x in rows]

@router.get("/command/lead-activity")
async def command_lead_activity(user: User = Depends(current_user), db: AsyncSession = Depends(db_session), limit: int = Query(100,ge=1,le=500)):
    rows=(await db.scalars(select(ActivityEvent).where(ActivityEvent.lead_id.is_not(None), lead_reference_scope(user, ActivityEvent.lead_id), activity_mailbox_scope(user)).order_by(ActivityEvent.occurred_at.desc()).limit(limit))).all()
    return [{"lead_id":x.lead_id,"type":x.event_type,"summary":x.summary,"occurred_at":x.occurred_at.isoformat()} for x in rows]

class CommunicationCallIn(BaseModel):
    device_id: str
    lead_id: str | None = None
    phone_number: str = Field(min_length=7, max_length=32)

class CommunicationSmsIn(BaseModel):
    device_id: str
    lead_id: str | None = None
    phone_number: str = Field(min_length=7, max_length=32)
    body: str = Field(min_length=1, max_length=1600)

class CommunicationWhatsAppIn(BaseModel):
    lead_id: str | None = None
    phone_number: str = Field(min_length=7, max_length=32)
    body: str = Field(min_length=1, max_length=4096)
    # Select an active member's connected WhatsApp sender.
    from_user_id: str | None = Field(default=None, max_length=36)
    connection_id: str | None = Field(default=None, max_length=64)

class EmailAttachmentIn(BaseModel):
    filename: str = Field(min_length=1, max_length=240)
    content_type: str | None = Field(default=None, max_length=200)
    content_base64: str


class CommunicationEmailIn(BaseModel):
    from_mailbox: str
    to: str
    cc: str | None = None
    bcc: str | None = None
    subject: str = Field(default="", max_length=998)
    body: str = Field(min_length=1, max_length=200000)
    lead_id: str | None = None
    track: bool = True
    attachments: list[EmailAttachmentIn] = Field(default_factory=list, max_length=20)

ManualSendKey = Annotated[str | None, Header(alias="Idempotency-Key", min_length=16, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")]


async def reserve_manual_send(db: AsyncSession, user: User, channel: str, client_key: str | None, *, private: bool = False) -> str | None:
    if client_key is None:
        return None  # A direct manual action is not a queued job.
    key = operation_key("manual", user.id, channel, client_key)
    # Private actions retain only an opaque, per-operation parent, not an actor or mailbox identity.
    parent_id = key[:36] if private else user.id
    if not await reserve_outbound_send(db, key=key, channel=channel, scope="manual", parent_id=parent_id, item_id=key[:36]):
        raise HTTPException(409, "This send operation was already attempted. Check its outcome before sending again.")
    return key


async def finish_manual_send(db: AsyncSession, key: str | None) -> None:
    if key is not None:
        await record_outbound_send(db, key=key)


async def manual_phone_failure(db, user, *, channel, lead, device_id, send_key, definitive, detail):
    if definitive:
        await finish_manual_send(db, send_key)
    outcome = "failed" if definitive else "unknown"
    db.add(ActivityEvent(actor_user_id=user.id, event_type=f"{channel}_{outcome}",
                         summary="Phone operation rejected or not dispatched" if definitive else "Phone operation outcome unknown; check before retrying",
                         lead_id=(lead.external_id or lead.id) if lead else None,
                         metadata_json={"device_id": device_id, "outcome": outcome}))
    await db.commit()
    return detail if definitive else "Phone operation outcome unknown. Check its status before retrying."


async def refused_recipient_exception(db: AsyncSession, exc: EmailRecipientsRefused) -> HTTPException:
    """The server named exactly which address it refused, and why.

    Only an address-specific permanent mailbox-not-found refusal is
    evidence of an invalid address. Policy, authentication and temporary
    failures must not invalidate a valid mailbox.
    """
    invalid = False
    for address in exc.invalid_addresses():
        code, _ = exc.refused[address]
        marked = await mark_email_invalid(db, address, f"SMTP {code}: mailbox not found")
        invalid = invalid or marked is not None
    if invalid:
        await db.commit()
        return HTTPException(422, f"That email address does not exist and was marked invalid. {exc}")
    return HTTPException(422, str(exc))

@router.get("/communications/phone-discovery")
async def communication_phone_discovery(user: User = Depends(current_user)):
    rows = await communication_phone_bridge_status(user)
    return {"status": rows["status"], "refresh_seconds": 15,
            "devices": [{"id": row["id"], "name": row["name"],
                         "windows_connected": row["windowsConnected"], "discovery_only": True}
                        for row in rows["devices"]]}


@router.get("/communications/phone-bridge-status")
async def communication_phone_bridge_status(user: User = Depends(current_user)):
    from forge_backend.services.bridge_registry import phone_bridges
    if not phone_bridges.connected_relays():
        return {"status": "offline", "devices": []}
    try:
        rows = await get_phone_devices(refresh=True)
    except PhoneEngineError:
        return {"status": "offline", "devices": []}
    return {"status": "ready", "devices": [{"id": row["id"], "name": row["name"],
        "windowsConnected": row["connected"]} for row in rows if row.get("paired")]}


class SelectedPhoneHistoryIn(BaseModel):
    device_id: str | None = Field(default=None, min_length=1, max_length=512)
    automatic: bool = False


@router.post("/communications/selected-phone-history")
async def selected_phone_history(data: SelectedPhoneHistoryIn, user: User = Depends(current_user)):
    # The native engine already serializes conflicting hardware operations.
    # No global user-independent throttle or direct localhost transport.
    try:
        devices = [row for row in await get_phone_devices(refresh=True) if row["connected"]]
        device = next((row for row in devices if row["id"] == data.device_id), None)
        if device is None:
            return {"connected": len(devices), "synced": 0, "phones": [], "retry": 15}
        counts = {"device": device["name"], "messages": None, "calls": None, "contacts": None}
        operations = [("messages", "/refresh-inbox"), ("calls", "/refresh-calls"), ("contacts", "/refresh-contacts")]
        for kind, endpoint in operations:
            try:
                result = await phone_request("POST", endpoint, query={"device": "device:" + device["id"], "limit": 500},
                    user_id=device["owner_user_id"], connection_id=device.get("bridge_connection_id"))
            except PhoneEngineError:
                continue
            if result.get("ok") is not True or result.get("deviceId") != device["id"]:
                continue
            value = result.get(kind)
            if kind == "messages" and isinstance(value, list):
                counts[kind] = sum(1 for item in value if isinstance(item, dict) and item.get("deviceId") == device["id"])
            elif type(value) is int:
                counts[kind] = value
        synced = any(counts[kind] is not None for kind, _ in operations)
        return {"connected": len(devices), "synced": int(synced), "phones": [counts] if synced else [], "retry": 30}
    except PhoneEngineError as exc:
        raise HTTPException(503, str(exc)) from exc


@router.get("/communications/devices")
async def communication_devices(user: User = Depends(current_user)):
    try:
        devices = [row for row in await get_phone_devices(refresh=True) if row["connected"]]
    except PhoneEngineError as exc:
        raise HTTPException(503, str(exc)) from exc
    return devices

@router.post("/communications/calls/start")
async def communication_call_start(data: CommunicationCallIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session), idempotency_key: ManualSendKey = None):
    now = utcnow()
    number = normalize_phone(data.phone_number)
    lead = await require_phone_recipient_access(db, user, data.lead_id, number, validate_identity=True)
    reason = await campaign_block_reason(db, lead.id if lead else data.lead_id, "call", number)
    if reason:
        raise HTTPException(422, reason)
    send_key = await reserve_manual_send(db, user, "call", idempotency_key)
    try:
        engine = await phone_request("POST", "/call", {"phone": number, "deviceMode": f"device:{data.device_id}"}, user_id=user.id, shared_device=True)
    except PhoneEngineError as exc:
        detail = await manual_phone_failure(db, user, channel="call", lead=lead, device_id=data.device_id,
                                            send_key=send_key, definitive=isinstance(exc, PhoneRouteUnavailable), detail=str(exc))
        raise HTTPException(503, detail) from exc
    if engine.get("ok") is False:
        detail = await manual_phone_failure(db, user, channel="call", lead=lead, device_id=data.device_id,
                                            send_key=send_key, definitive=True, detail=engine.get("error") or "Phone call failed")
        raise HTTPException(502, detail)
    device_id = str(engine.get("deviceId") or data.device_id)
    call = await record_call_request(db, user_id=user.id, destination=number, device_id=device_id,
                                     lead=lead, moment=now, dial_attempt_id=engine.get("dialAttemptId"),
                                     bridge_connection_id=engine.get("_bridge_connection_id"))
    await finish_manual_send(db, send_key)
    await db.commit()
    return {"call_id": call.id, "state": call.state, "device_id": device_id, "engine": engine, "lead": lead_state(lead) if lead else None}

@router.post("/communications/calls/{call_id}/observe")
async def observe_communication_call(call_id: str, user: User = Depends(current_user),
                                     db: AsyncSession = Depends(db_session)):
    call = await db.scalar(select(CallSession).where(CallSession.id == call_id, CallSession.user_id == user.id))
    if call is None:
        raise HTTPException(404, "Call not found")
    await require_phone_recipient_access(db, user, call.lead_id, call.remote_number)
    handset_state = await observe_crm_call(db, call)
    if handset_state == "unknown":
        # Do not expire an object that another request may have updated.
        call = await db.scalar(select(CallSession).where(
            CallSession.id == call_id, CallSession.user_id == user.id,
        ).with_for_update().execution_options(populate_existing=True))
        if call is None:
            raise HTTPException(404, "Call not found")
        expire_call_request(call, utcnow())
    state = call.state
    await db.commit()
    return {"id": call_id, "state": state, "handset_state": handset_state}


def _native_call_phone_key(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    normalized = normalize_phone(value)
    digits = "".join(ch for ch in normalized if ch.isdigit())
    return digits[1:] if len(digits) == 11 and digits.startswith("1") else digits


def _native_call_control_payload(call: CallSession, extra: dict | None = None) -> dict:
    """Bind hangup/hold/DTMF to the stored handset call, including answered
    incoming calls that have a native_call_id and no outbound dial attempt."""
    payload = {"deviceId": call.device_id}
    if extra:
        payload.update(extra)
    # Outbound dial attempts and answered incoming calls both store a native
    # identity. Legacy rows that only have a device keep the previous payload.
    native_call_id = getattr(call, "native_call_id", None)
    native_dial_attempt_id = getattr(call, "native_dial_attempt_id", None)
    if native_dial_attempt_id or native_call_id:
        if call.remote_number:
            payload["expectedNumber"] = call.remote_number
        if native_call_id:
            payload["observedCallId"] = native_call_id
        if native_dial_attempt_id:
            payload["dialAttemptId"] = native_dial_attempt_id
    return payload


def _native_call_control_confirmed(call: CallSession, engine: dict) -> bool:
    native_call_id = getattr(call, "native_call_id", None)
    native_dial_attempt_id = getattr(call, "native_dial_attempt_id", None)
    if native_call_id and str(engine.get("observedCallId") or "") != native_call_id:
        return False
    if call.remote_number and (native_call_id or native_dial_attempt_id):
        observed = engine.get("number")
        if observed not in (None, "") and _native_call_phone_key(observed) != _native_call_phone_key(call.remote_number):
            return False
    return True


@router.post("/communications/calls/{call_id}/end")
async def communication_call_end(call_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    call = await db.scalar(select(CallSession).where(CallSession.id == call_id).with_for_update().execution_options(populate_existing=True))
    if not call:
        raise HTTPException(404, "Active call not found")
    if call.user_id != user.id:
        raise HTTPException(404, "Active call not found")
    await require_phone_recipient_access(db, user, call.lead_id, call.remote_number)
    if call.state in {"ended", "completed", "unknown", "failed"}:
        return {"call_id": call.id, "state": call.state, "engine": {"already_ended": True}}
    try:
        # Naming the device keeps a hangup from ending a call that a different
        # phone is carrying when several phones are routed at once.
        payload = _native_call_control_payload(call)
        engine = await phone_request("POST", "/hangup", payload, **call_control_route(call))
    except PhoneEngineError as exc:
        raise HTTPException(503, str(exc)) from exc
    if (engine.get("ok") is not True or
            (call.native_bridge_connection_id and engine.get("deviceId") != call.device_id) or
            (getattr(call, "native_dial_attempt_id", None) and engine.get("dialAttemptId") != call.native_dial_attempt_id) or
            not _native_call_control_confirmed(call, engine)):
        raise HTTPException(502, engine.get("error") or "Call hangup could not be confirmed for this attempt")
    now = utcnow()
    call.state = "ended"
    call.ended_at = now
    if call.connected_at:
        call.connected_duration_seconds = max(0, int((now - as_utc(call.connected_at)).total_seconds()))
    await db.commit()
    return {"call_id": call.id, "state": call.state, "engine": engine}

@router.post("/communications/calls/{call_id}/hold")
async def communication_call_hold(call_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    call = await db.scalar(select(CallSession).where(CallSession.id == call_id).with_for_update().execution_options(populate_existing=True))
    if not call:
        raise HTTPException(404, "Active call not found")
    if call.user_id != user.id:
        raise HTTPException(404, "Active call not found")
    await require_phone_recipient_access(db, user, call.lead_id, call.remote_number)
    if call.state != "active":
        raise HTTPException(422, "Call is not active")
    try:
        # same device guard as hangup: naming the device keeps this from
        # toggling hold on a call a different phone is carrying.
        engine = await phone_request("POST", "/hold", _native_call_control_payload(call), **call_control_route(call))
    except PhoneEngineError as exc:
        raise HTTPException(503, str(exc)) from exc
    if (engine.get("ok") is not True or engine.get("deviceId") != call.device_id
            or not _native_call_control_confirmed(call, engine)):
        raise HTTPException(502, engine.get("error") or "Call hold failed")
    return {"call_id": call.id, "held": bool(engine.get("held")), "engine": engine}

class CallDtmfIn(BaseModel):
    digit: str

    @field_validator("digit")
    @classmethod
    def valid_digit(cls, value: str) -> str:
        if len(value) != 1 or value not in "0123456789*#":
            raise ValueError("digit must be a single character from 0-9, * or #")
        return value

@router.post("/communications/calls/{call_id}/dtmf")
async def communication_call_dtmf(call_id: str, data: CallDtmfIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    call = await db.scalar(select(CallSession).where(CallSession.id == call_id).with_for_update().execution_options(populate_existing=True))
    if not call:
        raise HTTPException(404, "Active call not found")
    if call.user_id != user.id:
        raise HTTPException(404, "Active call not found")
    await require_phone_recipient_access(db, user, call.lead_id, call.remote_number)
    if call.state != "active":
        raise HTTPException(422, "Call is not active")
    try:
        # same device guard as hold/hangup: naming the device keeps the tone
        # from being sent down a call a different phone is carrying.
        engine = await phone_request("POST", "/dtmf", _native_call_control_payload(call, {"digit": data.digit}), **call_control_route(call))
    except PhoneEngineError as exc:
        raise HTTPException(503, str(exc)) from exc
    if (engine.get("ok") is not True or engine.get("deviceId") != call.device_id
            or not _native_call_control_confirmed(call, engine)):
        raise HTTPException(502, engine.get("error") or "Call DTMF failed")
    return {"ok": True}



class LeadQualityAuditIn(BaseModel):
    leads: list[dict] = Field(default_factory=list, max_length=10000)

@router.post("/leads/quality/audit")
async def lead_quality_audit(data: LeadQualityAuditIn, _: User = Depends(current_user)):
    return data_doctor(data.leads)

class SmartPasteIn(BaseModel):
    text: str = Field(min_length=1, max_length=50000)

@router.post("/leads/smart-paste")
async def lead_smart_paste(data: SmartPasteIn, _: User = Depends(current_user)):
    return parse_smart_paste(data.text)

class LeadRegistrySyncIn(BaseModel):
    leads: list[dict] = Field(default_factory=list, max_length=10000)

class LeadRegistryStateIn(BaseModel):
    external_ids: list[str] = Field(default_factory=list, max_length=10000)

class LeadStatusIn(BaseModel):
    status: str
    expected_revision: int | None = Field(default=None, ge=1)

    @field_validator("status")
    @classmethod
    def valid_status(cls, value: str) -> str:
        normalized = parse_status(value)
        if normalized is None:
            raise ValueError("Invalid lead status")
        return normalized

class LeadAttemptIn(BaseModel):
    channel: str

    @field_validator("channel")
    @classmethod
    def valid_channel(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"call", "sms", "email", "whatsapp"}:
            raise ValueError("Invalid communication channel")
        return normalized

class AssignmentRange(BaseModel):
    start: int = Field(ge=1)
    end: int = Field(ge=1)
    assignee_id: str = Field(max_length=36)


class AssignmentPlanRow(BaseModel):
    external_id: str
    assignee_id: str | None
    revision: int

class LeadAssignmentIn(BaseModel):
    external_ids: list[str] = Field(min_length=1, max_length=10000)
    mode: str
    assignee_name: str | None = None
    assignee_id: str | None = Field(default=None, max_length=36)
    expected_revisions: dict[str, int] | None = Field(default=None, max_length=10000)
    round_robin_names: list[str] = Field(default_factory=list, max_length=20)
    assignee_ids: list[str] = Field(default_factory=list, max_length=20)
    ranges: list[AssignmentRange] = Field(default_factory=list, max_length=10000)
    quantities: dict[str, int] = Field(default_factory=dict, max_length=20)
    percentages: dict[str, int] = Field(default_factory=dict, max_length=20)
    manual_assignments: dict[str, str] = Field(default_factory=dict, max_length=10000)
    remainder_assignee_id: str | None = Field(default=None, max_length=36)
    expected_plan: list[AssignmentPlanRow] | None = Field(default=None, max_length=10000)
    preview: bool = False

    @field_validator("mode")
    @classmethod
    def valid_assignment_mode(cls, value: str) -> str:
        if value not in {"direct", "single-rep", "round-robin", "even-split", "odd-even", "number-range", "fixed-quantity", "percentage-split", "manual-remainder", "revenue-balanced", "take-back", "unassign"}:
            raise ValueError("Invalid assignment mode")
        return value

class InboundCommunicationIn(BaseModel):
    channel: str
    contact: str
    body: str | None = None

    @field_validator("channel")
    @classmethod
    def valid_inbound_channel(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"sms", "email", "whatsapp"}:
            raise ValueError("Invalid inbound channel")
        return normalized

class TrackingCreateIn(BaseModel):
    lead_id: str
    recipient_email: str
    message_id: str | None = None


def document_state(row: LeadDocument) -> dict:
    return {
        "id": row.id,
        "name": row.display_name,
        "original_name": row.original_name,
        "category": row.category,
        "statement_month": row.statement_month,
        "mime_type": row.mime_type,
        "size_bytes": row.size_bytes,
        "sha256": row.sha256,
        "page_count": row.page_count,
        "source_name": row.source_name,
        "created_at": row.created_at.isoformat(),
        "content_path": f"/api/v1/documents/{row.id}/content",
    }


def lead_state(row: Lead, owner_name: str | None = None, identities: list[LeadContactIdentity] | None = None, documents: list[LeadDocument] | None = None) -> dict:
    phones = [item.display_value for item in identities or [] if item.kind == "phone"]
    # An invalid address stays on the lead — never dropped from the list —
    # just flagged, so a screen can grey it out or put an X next to it
    # rather than sending to a dead address again.
    emails = [{"id": item.id, "value": item.display_value, "invalid": item.invalid,
               "invalid_reason": item.invalid_reason} for item in identities or [] if item.kind == "email"]
    return {
        "id": row.id,
        "external_id": row.external_id,
        "company": row.company_name,
        "dba": row.dba,
        "name": row.contact_name,
        "status": row.status,
        "sheet": row.sheet_name,
        "owner": owner_name,
        "approval": row.approval_text,
        "revenue": row.revenue_text,
        "revenue_amount": row.revenue_amount,
        "revenue_source": row.revenue_source,
        "approval_amount": row.approval_amount,
        "monthly_deposits_amount": row.monthly_deposits_amount,
        "ending_balance_amount": row.ending_balance_amount,
        "mca": row.mca_json or [],
        "scanner_score": row.scanner_score,
        "scanner_provenance": row.scanner_provenance_json or {},
        "whatsapp_profile": row.whatsapp_profile_json or {},
        "statement_details": row.statements_json or [],
        "statement_text": row.statement_text,
        "phones": phones,
        "emails": emails,
        "contacts": [{"id": item.id, "kind": item.kind, "value": item.display_value,
                      "contact_name": item.contact_name, "phone_type": item.phone_type,
                      "is_primary": item.is_primary, "invalid": item.invalid} for item in identities or []],
        # Routine lead payloads intentionally never decrypt high-risk PII.
        # Keep stable keys so existing frontends do not break when the values
        # move behind the privileged sensitive-data endpoint.
        "dob": "",
        "address": row.address,
        "city": row.city,
        "state": row.state,
        "zip": row.zip_code,
        "activity": row.last_activity_type or "",
        "start": row.start_date,
        "ein": "",
        "ssn": "",
        "bank_name": row.bank_name,
        "bank_account": "",
        "routing_number": "",
        "sensitive_available": any((row.date_of_birth, row.ein, row.ssn, row.bank_account, row.routing_number)),
        "notes": row.notes,
        "favorite": row.favorite,
        "followup": row.followup_at.isoformat() if row.followup_at else "",
        "imported": row.imported,
        "quality_issues": row.quality_issues or [],
        "duplicate_candidates": row.duplicate_candidates or [],
        "attempted": row.attempted,
        "unsubscribed": row.unsubscribed,
        "do_not_engage": row.do_not_engage,
        "email_opened": row.email_opened,
        "owner_user_id": row.owner_user_id,
        "last_activity_type": row.last_activity_type,
        "last_activity_at": row.last_activity_at.isoformat() if row.last_activity_at else None,
        "revision": row.revision,
        "documents": [document_state(item) for item in documents or []],
        "updated_at": row.updated_at.isoformat(),
    }


async def hydrated_lead_states(db: AsyncSession, rows: list[Lead]) -> list[dict]:
    if not rows:
        return []
    lead_ids = [row.id for row in rows]
    owner_ids = {row.owner_user_id for row in rows if row.owner_user_id}
    owners = {}
    if owner_ids:
        owner_rows = (await db.scalars(select(User).where(User.id.in_(owner_ids)))).all()
        owners = {owner.id: owner.display_name for owner in owner_rows}
    identities = (await db.scalars(select(LeadContactIdentity).where(LeadContactIdentity.lead_id.in_(lead_ids)).order_by(LeadContactIdentity.created_at))).all()
    documents = (await db.scalars(select(LeadDocument).where(LeadDocument.lead_id.in_(lead_ids), LeadDocument.deleted_at.is_(None)).order_by(LeadDocument.created_at))).all()
    identity_map: dict[str, list[LeadContactIdentity]] = {}
    document_map: dict[str, list[LeadDocument]] = {}
    for item in identities:
        identity_map.setdefault(item.lead_id, []).append(item)
    for item in documents:
        document_map.setdefault(item.lead_id, []).append(item)
    return [lead_state(row, owners.get(row.owner_user_id), identity_map.get(row.id, []), document_map.get(row.id, [])) for row in rows]


def parse_range_header(value: str | None) -> tuple[int, int] | None:
    if not value or not value.startswith("bytes="):
        return None
    raw = value[6:].split(",", 1)[0]
    start_text, _, end_text = raw.partition("-")
    if not start_text.isdigit():
        return None
    start = int(start_text)
    end = int(end_text) if end_text.isdigit() else start + 8 * 1024 * 1024 - 1
    return start, max(start, end)

@router.post("/leads/registry/sync")
async def lead_registry_sync(data: LeadRegistrySyncIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    owner_override = user.id if user.role != "owner" else None
    # Acquire existing row locks in a stable order before processing the
    # original import order. The service checks actual ownership at mutation.
    external_ids = {str(item.get("external_id") or "").strip() for item in data.leads} - {""}
    if external_ids:
        await db.scalars(select(Lead).where(Lead.external_id.in_(external_ids))
                         .order_by(Lead.id).with_for_update().execution_options(populate_existing=True))
    try:
        rows = await upsert_lead_registry(db, data.leads, user.id, owner_user_id_override=owner_override, actor=user)
    except LeadRegistryAccessError as exc:
        await db.rollback()
        raise HTTPException(403, str(exc)) from exc
    except LeadRegistryOwnerError as exc:
        await db.rollback()
        raise HTTPException(422, str(exc)) from exc
    except ProtectedFinancialError as exc:
        await db.rollback()
        raise HTTPException(409, str(exc)) from exc
    await db.commit()
    return {"leads": await hydrated_lead_states(db, rows)}

class ManualLeadIn(BaseModel):
    request_id: UUID
    company: str = Field(min_length=1, max_length=320)
    name: str = Field(default="", max_length=240)
    phone: str = Field(default="", max_length=64)
    email: str = Field(default="", max_length=320)
    bank_name: str = Field(default="", max_length=240)
    revenue_amount: float | None = Field(default=None, ge=0, allow_inf_nan=False)

    @field_validator("company")
    @classmethod
    def nonblank_company(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Company name is required")
        return value.strip()

    @field_validator("phone")
    @classmethod
    def manual_phone(cls, value: str) -> str:
        if not value.strip():
            return ""
        number = normalize_phone(value)
        if not number.startswith("+1") or len(number) != 12 or not number[2:].isdigit():
            raise ValueError("Enter a valid US phone number")
        return number

    @field_validator("email")
    @classmethod
    def manual_email(cls, value: str) -> str:
        email = normalize_email(value)
        if email and (email.count("@") != 1 or email.startswith("@") or email.endswith("@") or any(ch.isspace() for ch in email)):
            raise ValueError("Enter a valid email address")
        return email


def manual_lead_record(data: ManualLeadIn) -> dict:
    return {"external_id": f"manual-{data.request_id}", "company": data.company,
            "name": data.name.strip(), "bank_name": data.bank_name.strip(),
            "phones": [data.phone] if data.phone else [], "emails": [data.email] if data.email else [],
            "revenue": str(data.revenue_amount) if data.revenue_amount is not None else ""}


async def persist_manual_leads(db: AsyncSession, user: User, entries: list[ManualLeadIn], records: list[dict], *, owner_override: str | None):
    try:
        rows = await upsert_lead_registry(db, records, user.id, owner_user_id_override=owner_override, create_only=True)
        for row, data in zip(rows, entries):
            row.revenue_amount = data.revenue_amount
            row.revenue_source = "manual" if data.revenue_amount is not None else ""
            row.last_activity_type = "lead_created"
            row.last_activity_at = utcnow()
        await db.commit()
    except (LeadRegistryConflictError, IntegrityError) as exc:
        await db.rollback()
        raise HTTPException(409, "Lead or contact already exists; no new record was created") from exc
    return await hydrated_lead_states(db, rows)


@router.post("/leads")
async def create_manual_lead(data: ManualLeadIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    # Keep the form UUID across retries; a duplicate must never overwrite existing records.
    rows = await persist_manual_leads(db, user, [data], [manual_lead_record(data)], owner_override=user.id)
    return {"lead": rows[0]}


@router.post("/leads/import-workbook")
async def decode_lead_workbook(file: UploadFile = File(...), user: User = Depends(current_user)):
    from forge_backend.services.lead_workbook import MAX_UPLOAD, read_lead_workbook
    try:
        if not (file.filename or "").lower().endswith(".xlsx"):
            raise ValueError("Choose an XLSX workbook")
        raw = await file.read(MAX_UPLOAD + 1)
        return {"rows": await run_in_threadpool(read_lead_workbook, raw)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        await file.close()


class LeadImportIn(BaseModel):
    rows: list[dict] = Field(min_length=1, max_length=500)
    sheet_id: str | None = Field(default=None, max_length=36)
    preview: bool = True


@router.post("/leads/import")
async def import_leads(data: LeadImportIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    # The frontend parses/matches XLSX columns. This endpoint validates mapped
    # rows against the same create-only identity registry used by manual creation.
    entries, indexes, errors = [], [], []
    sheet = None
    if data.sheet_id:
        await require_browsable_sheet(db, user, data.sheet_id)
        sheet = await db.get(LeadSheet, data.sheet_id, with_for_update=not data.preview, populate_existing=True)
        if not sheet or sheet.archived:
            raise HTTPException(409, "Select an active lead sheet")
    for index, raw in enumerate(data.rows):
        if set(raw) - set(ManualLeadIn.model_fields):
            errors.append({"row": index + 1, "reason": "Unsupported import field"})
            continue
        try:
            entries.append(ManualLeadIn.model_validate(raw))
            indexes.append(index + 1)
        except ValidationError as exc:
            errors.append({"row": index + 1, "reason": "Invalid mapped fields", "fields": [str(error["loc"][0]) for error in exc.errors() if error["loc"]]})
    records = [manual_lead_record(entry) for entry in entries]
    ids = [record["external_id"] for record in records]
    identities = [(kind, value) for entry in entries for kind, value in (("phone", entry.phone), ("email", entry.email)) if value]
    existing_ids = set((await db.scalars(select(Lead.external_id).where(Lead.external_id.in_(ids)))).all()) if ids else set()
    existing_contacts = set((await db.execute(select(LeadContactIdentity.kind, LeadContactIdentity.normalized_value).where(
        tuple_(LeadContactIdentity.kind, LeadContactIdentity.normalized_value).in_(identities)))).all()) if identities else set()
    id_counts, contact_counts = Counter(ids), Counter(identities)
    for index, entry, record in zip(indexes, entries, records):
        values = [(kind, value) for kind, value in (("phone", entry.phone), ("email", entry.email)) if value]
        if record["external_id"] in existing_ids or id_counts[record["external_id"]] > 1 or any(value in existing_contacts or contact_counts[value] > 1 for value in values):
            errors.append({"row": index, "reason": "Duplicate lead request or contact"})
        record["imported"] = True
        if sheet:
            record["sheet"] = sheet.name
    if data.preview:
        return {"preview": True, "total": len(data.rows), "valid": len(data.rows) - len(errors), "errors": sorted(errors, key=lambda item: item["row"])}
    if errors:
        raise HTTPException(409, {"message": "Resolve import errors before confirming; no rows imported", "errors": errors})
    # Owners import unassigned records; reps can only import into their own scope.
    rows = await persist_manual_leads(db, user, entries, records, owner_override=user.id)
    return {"imported": len(rows), "leads": rows}


@router.get("/leads")
async def list_leads(user: User = Depends(current_user), db: AsyncSession = Depends(db_session),
                     sheet: str | None = None, status: str | None = None, q: str | None = None,
                     owner_user_id: str | None = None,
                     limit: int = Query(default=100, ge=1, le=500),
                     offset: int = Query(default=0, ge=0),
                     revenue_min: float | None = None, revenue_max: float | None = None,
                     approval_min: float | None = None, approval_max: float | None = None,
                     favorite: bool | None = None, attempted: bool | None = None,
                     has_followup: bool | None = None, has_mobile: bool | None = None,
                     has_email: bool | None = None, has_phone: bool | None = None,
                     last_activity_from: datetime | None = None, last_activity_to: datetime | None = None,
                     activity_type: str | None = None, bank: str | None = None,
                     ownership: str | None = None, contacted: bool | None = None,
                     contact_channel: str | None = None, last_contact_from: datetime | None = None,
                     last_contact_to: datetime | None = None, replied: bool | None = None,
                     unanswered: bool | None = None, previous_campaign_id: str | None = None,
                     exclude_suppressed: bool = False, has_landline: bool | None = None,
                     has_statements: bool | None = None,
                     lead_number_min: int | None = None, lead_number_max: int | None = None,
                     followup_from: datetime | None = None, followup_to: datetime | None = None,
                     missing_field: str | None = None,
                     sort: Literal["default", "company_asc", "revenue_asc", "revenue_desc", "contact_asc"] = "default"):
    try:
        criteria = LeadFilters(sheet=sheet, status=status, q=q, owner_user_id=owner_user_id,
            revenue_min=revenue_min, revenue_max=revenue_max, approval_min=approval_min, approval_max=approval_max,
            favorite=favorite, attempted=attempted, has_followup=has_followup, has_mobile=has_mobile,
            has_email=has_email, has_phone=has_phone, last_activity_from=last_activity_from,
            last_activity_to=last_activity_to, activity_type=activity_type, bank=bank, ownership=ownership,
            contacted=contacted, contact_channel=contact_channel, last_contact_from=last_contact_from,
            last_contact_to=last_contact_to, replied=replied, unanswered=unanswered,
            previous_campaign_id=previous_campaign_id, exclude_suppressed=exclude_suppressed,
            has_landline=has_landline, has_statements=has_statements, sort=sort,
            lead_number_min=lead_number_min, lead_number_max=lead_number_max,
            followup_from=followup_from, followup_to=followup_to, missing_field=missing_field)
    except ValidationError as exc:
        raise HTTPException(422, "Invalid lead filter or range") from exc
    query = filtered_leads(user, criteria)
    total = await db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = list((await db.scalars(ordered_leads(query, criteria).offset(offset).limit(limit))).all())
    return {"leads": await hydrated_lead_states(db, rows), "total": total,
            "limit": limit, "offset": offset, "next_offset": offset + len(rows) if offset + len(rows) < total else None,
            "status_options": list(STATUS_ORDER)}

@router.post("/leads/campaign-audience")
async def campaign_audience(data: CampaignAudienceQuery, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    sender = None
    if data.sender_user_id:
        sender = await refresh_member_authorization(db, data.sender_user_id)
    if any(len(rule)>320 for rule in data.suppression):
        raise HTTPException(422,"Suppression rules must be at most 320 characters")
    return await search_audience(db,user,sender,data)


@router.post("/leads/export")
async def export_leads(criteria: LeadFilters, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    query = filtered_leads(user, criteria, export=True)
    rows = list((await db.scalars(ordered_leads(query, criteria).limit(5001))).all())
    if len(rows) > 5000:
        raise HTTPException(422, "Narrow the filter to at most 5000 records before exporting")
    records = await hydrated_lead_states(db, rows)
    return {"rows": [[row["company"], row["name"], row["revenue_amount"],
        next((item["value"] for item in row["contacts"] if item["kind"] == "phone" and item["phone_type"] == "mobile" and not item["invalid"]), ""),
        next((item["value"] for item in row["contacts"] if item["kind"] == "email"), ""), row["bank_name"]] for row in records]}


class LeadSheetsSyncIn(BaseModel):
    names: list[str] = Field(default_factory=list, max_length=500)

@router.get("/lead-sheets")
async def list_lead_sheets(user: User = Depends(current_user), db: AsyncSession = Depends(db_session), include_archived: bool = False):
    query = select(LeadSheet).where(lead_sheet_scope(user)).order_by(LeadSheet.name)
    if not include_archived:
        query = query.where(LeadSheet.archived.is_(False))
    rows = (await db.scalars(query)).all()
    return {"sheets": [{"id": row.id, "name": row.name, "archived": row.archived} for row in rows]}

@router.post("/lead-sheets/sync")
async def sync_lead_sheets(data: LeadSheetsSyncIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    names = []
    for value in data.names:
        name = value.strip()[:240]
        if name and name not in names:
            names.append(name)
    existing = {row.name: row for row in (await db.scalars(select(LeadSheet))).all()}
    protected = set((await db.scalars(select(LeadSheet.name).where(~lead_sheet_scope(user, for_write=True)))).all())
    protected.update((await db.scalars(select(Lead.sheet_name).where(~lead_scope(user)).distinct())).all())
    for name in names:
        row = existing.get(name)
        if name in protected:
            continue
        if row:
            row.archived = False
        else:
            db.add(LeadSheet(name=name, created_by_user_id=user.id))
    for name, row in existing.items():
        if name not in names and name not in protected:
            row.archived = True
    await db.commit()
    return {"sheets": [name for name in names if name not in protected and (name not in existing or not existing[name].archived)]}


class LeadSheetActionIn(BaseModel):
    action: Literal["create", "rename", "duplicate", "archive", "restore", "move"]
    sheet_id: str | None = Field(default=None, max_length=36)
    name: str | None = Field(default=None, min_length=1, max_length=240)
    expected_name: str | None = Field(default=None, max_length=240)
    expected_archived: bool | None = None
    expected_revisions: dict[str, int] = Field(default_factory=dict, max_length=10000)


@router.post("/lead-sheets/action")
async def manage_lead_sheet(data: LeadSheetActionIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    row = None
    if data.action != "create":
        await require_browsable_sheet(db, user, data.sheet_id, for_write=data.action in {"rename", "archive", "restore"})
        row = await db.get(LeadSheet, data.sheet_id, with_for_update=True, populate_existing=True) if data.sheet_id else None
        if not row:
            raise HTTPException(404, "Sheet not found")
        if data.expected_name != row.name or data.expected_archived != row.archived:
            raise HTTPException(409, "Sheet changed. Reload before editing.")
        if data.action in {"rename", "archive", "restore"}:
            # A sheet-wide edit must not indirectly change protected leads.
            protected = await db.scalar(select(Lead.id).where(
                Lead.sheet_name == row.name, ~lead_scope(user)).limit(1))
            if protected is not None:
                raise HTTPException(409, "Sheet-wide edit is unavailable. Move visible leads individually.")
    name = (data.name or "").strip()
    if data.action in {"create", "rename", "duplicate"}:
        if not name:
            raise HTTPException(422, "Sheet name is required")
        duplicate = await db.scalar(select(LeadSheet.id).where(LeadSheet.name == name))
        if duplicate and (data.action != "rename" or duplicate != row.id):
            raise HTTPException(409, "Sheet name already exists")
        if data.action in {"create", "duplicate"}:
            row = LeadSheet(name=name, created_by_user_id=user.id)
            db.add(row)
        elif name != row.name:
            leads = (await db.scalars(select(Lead).where(Lead.sheet_name == row.name).order_by(Lead.id).with_for_update())).all()
            for lead in leads:
                if not await lead_accessible(db, user, lead):
                    raise HTTPException(409, "Sheet-wide edit is unavailable. Move visible leads individually.")
            for lead in leads:
                lead.sheet_name = name
                lead.revision += 1
            row.name = name
    elif data.action == "archive":
        row.archived = True
    elif data.action == "restore":
        row.archived = False
    elif data.action == "move":
        if row.archived or not data.expected_revisions:
            raise HTTPException(422, "Select an active destination and leads")
        leads = (await db.scalars(select(Lead).where(Lead.external_id.in_(data.expected_revisions), lead_scope(user)).order_by(Lead.id).with_for_update().execution_options(populate_existing=True))).all()
        if len(leads) != len(data.expected_revisions) or any(lead.revision != data.expected_revisions[lead.external_id] for lead in leads):
            raise HTTPException(409, "Lead selection changed. Reload before moving.")
        for lead in leads:
            if not await lead_accessible(db, user, lead):
                raise HTTPException(409, "Lead selection changed. Reload before moving.")
        for lead in leads:
            if lead.sheet_name != row.name:
                lead.sheet_name = row.name
                lead.revision += 1
    try:
        await db.flush()
        db.add(ActivityEvent(actor_user_id=user.id, event_type="lead_sheet_changed", summary="Updated lead sheet",
                             metadata_json={"sheet_id": row.id, "action": data.action}))
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "Sheet changed or name already exists") from exc
    return {"sheet": {"id": row.id, "name": row.name, "archived": row.archived}}

@router.post("/leads/registry/state")
async def lead_registry_state(data: LeadRegistryStateIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    ids = [value.strip() for value in data.external_ids if value.strip()]
    if not ids:
        return {"leads": []}
    query = select(Lead).where(Lead.external_id.in_(ids))
    query = query.where(lead_scope(user))
    rows = list((await db.scalars(query)).all())
    return {"leads": await hydrated_lead_states(db, rows)}

@router.get("/leads/{external_id}/sensitive")
async def read_lead_sensitive(external_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    """Return decrypted high-risk lead PII only through an explicit Owner-only call."""
    lead = await require_lead_access(db, user, external_id)
    if not lead:
        raise HTTPException(404, "Lead not found")
    return {
        "external_id": lead.external_id,
        "dob": decrypt_lead_pii(lead.date_of_birth),
        "ein": decrypt_lead_pii(lead.ein),
        "ssn": decrypt_lead_pii(lead.ssn),
        "bank_account": decrypt_lead_pii(lead.bank_account),
        "routing_number": decrypt_lead_pii(lead.routing_number),
    }


@router.get("/leads/{external_id}/documents")
async def list_lead_documents(external_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    lead = await require_lead_access(db, user, external_id)
    if not lead:
        raise HTTPException(404, "Lead not found")
    rows = (await db.scalars(select(LeadDocument).where(LeadDocument.lead_id == lead.id, LeadDocument.deleted_at.is_(None)).order_by(LeadDocument.category, LeadDocument.statement_month.desc(), LeadDocument.created_at))).all()
    return {"documents": [document_state(row) for row in rows]}

@router.post("/leads/{external_id}/documents")
async def upload_lead_document(
    external_id: str,
    file: UploadFile = File(...),
    category: str = "other",
    statement_month: str | None = None,
    source_name: str | None = None,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(db_session),
):
    lead = await require_lead_access(db, user, external_id)
    if not lead:
        raise HTTPException(404, "Lead not found")
    normalized_category = category.strip().lower()
    if normalized_category not in {"application", "statement", "mtd", "other"}:
        raise HTTPException(422, "Invalid document category")
    resolved_content_type = content_type_for(file.filename or "document", file.content_type)
    if resolved_content_type not in LEAD_DOCUMENT_ALLOWED_CONTENT_TYPES:
        # Matches the forge-documents Supabase bucket's own allowed_mime_types
        # (supabase/migrations/20260803213006 + the widening in 20260917020000)
        # so local storage enforces the same policy Supabase Storage enforces
        # server-side for the real backend, instead of trusting whatever
        # content-type the uploader claims.
        raise HTTPException(422, f"Unsupported file type: {resolved_content_type}")
    try:
        verified_content_type(file.file, file.filename or "document", resolved_content_type)
    except (ValueError, OSError):
        raise HTTPException(422, "File contents do not match the claimed type")
    # sha256 and size_bytes are NOT NULL, so the file is stored and hashed
    # before the row exists. The identifier is generated up front to build the
    # object key without an incomplete insert.
    document_id = str(uuid4())
    filename = safe_filename(file.filename or "document")
    key = object_key(lead.external_id, document_id, filename)
    storage = get_object_storage()
    try:
        stored = await run_in_threadpool(storage.put, key, file.file, resolved_content_type)
    except StorageError as exc:
        raise HTTPException(503, str(exc)) from exc
    duplicate = await db.scalar(select(LeadDocument).where(LeadDocument.lead_id == lead.id, LeadDocument.sha256 == stored.sha256, LeadDocument.deleted_at.is_(None)))
    if duplicate:
        await run_in_threadpool(storage.delete, stored.key)
        return {"document": document_state(duplicate), "duplicate": True}
    document = LeadDocument(
        id=document_id,
        lead_id=lead.id,
        uploaded_by_user_id=user.id,
        object_key=key,
        original_name=filename,
        display_name=filename,
        category=normalized_category,
        statement_month=(statement_month or "").strip()[:20] or None,
        mime_type=stored.content_type,
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        storage_backend=stored.backend,
        source_name=(source_name or "").strip()[:500] or None,
    )
    db.add(document)
    db.add(ActivityEvent(actor_user_id=user.id, event_type="document_uploaded", summary=f"Uploaded {document.display_name}", lead_id=lead.external_id, metadata_json={"document_id": document.id, "category": document.category, "size_bytes": document.size_bytes}))
    await db.commit()
    return {"document": document_state(document), "duplicate": False}

@router.get("/documents/{document_id}/content")
async def stream_document(document_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session), range_header: str | None = Header(default=None, alias="Range")):
    document = await db.get(LeadDocument, document_id)
    if not document or document.deleted_at is not None:
        raise HTTPException(404, "Document not found")
    lead = await db.get(Lead, document.lead_id)
    if not lead or (not await lead_accessible(db, user, lead)):
        raise HTTPException(404, "Document not found")
    storage = get_object_storage()
    requested_range = parse_range_header(range_header)
    if range_header is not None and requested_range is None:
        raise HTTPException(416, "Invalid byte range", headers={"Accept-Ranges": "bytes"})
    try:
        iterator, total, start, end = await run_in_threadpool(storage.open, document.object_key, requested_range)
    except RangeNotSatisfiable as exc:
        headers = {"Accept-Ranges": "bytes"}
        if exc.total is not None:
            headers["Content-Range"] = f"bytes */{exc.total}"
        raise HTTPException(416, str(exc), headers=headers) from exc
    except StorageError as exc:
        raise HTTPException(404, str(exc)) from exc
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Disposition": f'inline; filename="{safe_filename(document.original_name)}"',
        "X-Content-Type-Options": "nosniff",
        "Content-Length": str(end - start + 1),
        "Cache-Control": "private, max-age=300",
    }
    status_code = 200
    if requested_range is not None:
        status_code = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{total}"
    return StreamingResponse(iterator, media_type=document.mime_type, headers=headers, status_code=status_code)

@router.delete("/documents/{document_id}")
async def delete_document(document_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    document = await db.get(LeadDocument, document_id)
    if not document or document.deleted_at is not None:
        raise HTTPException(404, "Document not found")
    lead = await require_lead_access(db, user, document.lead_id)
    if lead is None:
        raise HTTPException(404, "Document not found")
    storage = get_object_storage()
    try:
        await run_in_threadpool(storage.delete, document.object_key)
    except StorageError as exc:
        raise HTTPException(503, str(exc)) from exc
    document.deleted_at = utcnow()
    db.add(ActivityEvent(actor_user_id=user.id, event_type="document_deleted", summary=f"Deleted {document.display_name}", lead_id=lead.external_id if lead else None, metadata_json={"document_id": document.id}))
    await db.commit()
    return {"deleted": True}

class ContactIn(BaseModel):
    expected_revision: int = Field(ge=1)
    kind: str
    value: str = Field(min_length=1, max_length=320)
    phone_type: str = ""
    contact_name: str = Field(default="", max_length=240)
    is_primary: bool = False

    @field_validator("kind")
    @classmethod
    def valid_kind(cls, value: str) -> str:
        if value not in {"phone", "email"}:
            raise ValueError("Contact must be a phone or email")
        return value

    @field_validator("phone_type")
    @classmethod
    def valid_phone_type(cls, value: str) -> str:
        if value not in {"", "mobile", "landline"}:
            raise ValueError("Phone type must be mobile or landline")
        return value

    @field_validator("contact_name")
    @classmethod
    def trim_contact_name(cls, value: str) -> str:
        return value.strip()


class ContactDeleteIn(BaseModel):
    expected_revision: int = Field(ge=1)


def contact_fields(data: ContactIn) -> tuple[str, str]:
    if data.kind == "email":
        if data.phone_type:
            raise HTTPException(422, "Email cannot have a phone type")
        value = normalize_email(data.value)
        if value.count("@") != 1 or not value.split("@", 1)[0] or "." not in value.split("@", 1)[1] or any(ch.isspace() for ch in value):
            raise HTTPException(422, "Enter a valid email address")
        return value, data.value.strip()
    value = normalize_phone(data.value)
    if len(value) != 12 or not value.startswith("+1") or not value[2:].isdigit() or value[2] in "01" or value[5] in "01":
        raise HTTPException(422, "Enter a valid US phone number")
    return value, value


async def contact_lead(db: AsyncSession, user: User, external_id: str, revision: int) -> Lead:
    lead = await require_lead_access(db, user, external_id, for_update=True)
    if not lead:
        raise HTTPException(404, "Lead not found")
    if lead.revision != revision:
        raise HTTPException(409, "Lead changed. Reload before editing contacts.")
    return lead


async def contact_result(db: AsyncSession, lead: Lead, user: User, action: str, identity_id: str) -> dict:
    lead.revision += 1
    lead.last_activity_type = "lead_contact_" + action
    lead.last_activity_at = datetime.now(timezone.utc)
    db.add(ActivityEvent(actor_user_id=user.id, event_type="lead_contact_" + action,
                         summary="Lead contact " + action, lead_id=lead.external_id,
                         metadata_json={"contact_id": identity_id}))
    await db.commit()
    return {"lead": (await hydrated_lead_states(db, [lead]))[0]}


@router.post("/leads/{external_id}/contacts")
async def add_lead_contact(external_id: str, data: ContactIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    lead = await contact_lead(db, user, external_id, data.expected_revision)
    normalized, display = contact_fields(data)
    existing = await db.scalar(select(LeadContactIdentity).where(LeadContactIdentity.kind == data.kind, LeadContactIdentity.normalized_value == normalized))
    if existing:
        raise HTTPException(409, "Contact already exists")
    same_kind = list((await db.scalars(select(LeadContactIdentity).where(LeadContactIdentity.lead_id == lead.id, LeadContactIdentity.kind == data.kind).order_by(LeadContactIdentity.created_at, LeadContactIdentity.id))).all())
    if data.is_primary:
        for contact in same_kind:
            contact.is_primary = False
    identity = LeadContactIdentity(lead_id=lead.id, kind=data.kind, normalized_value=normalized,
                                   display_value=display, phone_type=data.phone_type, contact_name=data.contact_name,
                                   is_primary=data.is_primary or not same_kind, source="crm")
    db.add(identity)
    try:
        await db.flush()
        return await contact_result(db, lead, user, "added", identity.id)
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "Contact already exists") from exc


@router.put("/leads/{external_id}/contacts/{contact_id}")
async def edit_lead_contact(external_id: str, contact_id: str, data: ContactIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    lead = await contact_lead(db, user, external_id, data.expected_revision)
    identity = await db.get(LeadContactIdentity, contact_id)
    if not identity or identity.lead_id != lead.id:
        raise HTTPException(404, "Contact not found")
    if identity.kind != data.kind:
        raise HTTPException(422, "Contact kind cannot change")
    normalized, display = contact_fields(data)
    if normalized != identity.normalized_value:
        existing = await db.scalar(select(LeadContactIdentity).where(LeadContactIdentity.kind == data.kind, LeadContactIdentity.normalized_value == normalized))
        if existing:
            raise HTTPException(409, "Contact already exists")
        # A new address or number never inherits validation, consent or verification from the old one.
        identity.verified = False
        identity.invalid = False
        identity.invalid_reason = None
        identity.invalid_at = None
        identity.whatsapp_checked_at = None
        identity.whatsapp_exists = None
    changes = (identity.normalized_value != normalized or identity.display_value != display or identity.phone_type != data.phone_type or
               identity.contact_name != data.contact_name or identity.is_primary != data.is_primary)
    if data.is_primary:
        siblings = (await db.scalars(select(LeadContactIdentity).where(LeadContactIdentity.lead_id == lead.id, LeadContactIdentity.kind == data.kind))).all()
        for sibling in siblings:
            sibling.is_primary = sibling.id == identity.id
    elif identity.is_primary:
        raise HTTPException(422, "Select another primary contact before clearing this one")
    if not changes:
        return {"lead": (await hydrated_lead_states(db, [lead]))[0]}
    identity.normalized_value = normalized
    identity.display_value = display
    identity.phone_type = data.phone_type
    identity.contact_name = data.contact_name
    identity.is_primary = data.is_primary
    try:
        await db.flush()
        return await contact_result(db, lead, user, "updated", identity.id)
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "Contact already exists") from exc


@router.delete("/leads/{external_id}/contacts/{contact_id}")
async def delete_lead_contact(external_id: str, contact_id: str, data: ContactDeleteIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    lead = await contact_lead(db, user, external_id, data.expected_revision)
    identity = await db.get(LeadContactIdentity, contact_id)
    if not identity or identity.lead_id != lead.id:
        raise HTTPException(404, "Contact not found")
    if identity.is_primary:
        replacement = await db.scalar(select(LeadContactIdentity).where(LeadContactIdentity.lead_id == lead.id,
                                LeadContactIdentity.kind == identity.kind, LeadContactIdentity.id != identity.id)
                                .order_by(LeadContactIdentity.created_at, LeadContactIdentity.id))
        if replacement:
            replacement.is_primary = True
    await db.delete(identity)
    await db.flush()
    return await contact_result(db, lead, user, "deleted", contact_id)


class LeadFavoriteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1)
    favorite: bool


class LeadProfileIn(BaseModel):
    expected_revision: int = Field(ge=1)
    company: str = Field(min_length=1, max_length=320)
    name: str = Field(max_length=240)
    dba: str = Field(max_length=320)
    bank_name: str | None = Field(default=None, max_length=240)
    revenue_amount: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    monthly_deposits_amount: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    ending_balance_amount: float | None = Field(default=None, allow_inf_nan=False)

    address: str | None = Field(default=None, max_length=700)
    city: str | None = Field(default=None, max_length=160)
    state: str | None = Field(default=None, max_length=40)
    zip_code: str | None = Field(default=None, max_length=20)
    approval_amount: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    favorite: bool | None = None

    @field_validator("company", "name", "dba", "bank_name")
    @classmethod
    def trim_profile(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None

    @field_validator("company")
    @classmethod
    def require_company(cls, value: str) -> str:
        if not value:
            raise ValueError("Company name is required")
        return value


@router.put("/leads/{external_id}/profile")
async def update_lead_profile(external_id: str, data: LeadProfileIn | LeadFavoriteIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    row = await require_lead_access(db, user, external_id, for_update=True)
    if not row:
        raise HTTPException(404, "Lead not found")
    if row.revision != data.expected_revision:
        raise HTTPException(409, "Lead changed. Reload before editing.")
    if isinstance(data, LeadFavoriteIn):
        values = {"favorite": data.favorite}
    else:
        values = {"company_name": data.company, "contact_name": data.name, "dba": data.dba}
        for key in ("address", "city", "state", "zip_code", "favorite", "approval_amount", "bank_name", "revenue_amount", "monthly_deposits_amount", "ending_balance_amount"):
            if key not in data.model_fields_set:
                continue
            value = getattr(data, key)
            if value is None and key not in {"approval_amount", "revenue_amount", "monthly_deposits_amount", "ending_balance_amount"}:
                raise HTTPException(422, f"{key} cannot be null")
            values[key] = value.strip() if isinstance(value, str) else value
        if "approval_amount" in values and row.approval_amount != values["approval_amount"]:
            values["approval_text"] = str(values["approval_amount"]) if values["approval_amount"] is not None else ""
    changed = [key for key, value in values.items() if getattr(row, key) != value]
    for key in changed:
        setattr(row, key, values[key])
    if "revenue_amount" in changed:
        row.revenue_text = str(data.revenue_amount) if data.revenue_amount is not None else ""
        row.revenue_source = "manual" if data.revenue_amount is not None else ""
    financial_changes = set(changed) & {"approval_amount", "revenue_amount", "monthly_deposits_amount", "ending_balance_amount"}
    if financial_changes:
        provenance = dict(row.scanner_provenance_json or {})
        overrides = dict(provenance.get("manual_profile_corrections") or {})
        for key in financial_changes:
            overrides[key] = {"source": "manual_profile", "actor_user_id": user.id,
                              "corrected_at": utcnow().isoformat()}
        provenance["manual_profile_corrections"] = overrides
        row.scanner_provenance_json = provenance
    if changed:
        row.revision += 1
        row.last_activity_type = "lead_profile_updated"
        row.last_activity_at = utcnow()
        db.add(ActivityEvent(actor_user_id=user.id, event_type="lead_profile_updated",
                             summary="Updated lead profile", lead_id=row.external_id,
                             metadata_json={"fields": changed}))
    await db.commit()
    return {"lead": (await hydrated_lead_states(db, [row]))[0]}


@router.post("/leads/{external_id}/status")
async def update_lead_status(external_id: str, data: LeadStatusIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    row = await require_lead_access(db, user, external_id, for_update=True)
    if not row:
        raise HTTPException(404, "Lead not found in the identity registry")
    try:
        await apply_manual_status(db, row, data.status, user.id, expected_revision=data.expected_revision)
    except StatusChangeError as exc:
        raise HTTPException(409, str(exc)) from exc
    await db.commit()
    return lead_state(row)

class LeadNoteIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    author: str | None = Field(default=None, max_length=120)


@router.post("/leads/{external_id}/notes")
async def add_lead_note(external_id: str, data: LeadNoteIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    """Appends a note (e.g. from a phone Shortcut's voice dictation) without
    touching the rest of the record. /leads/registry/sync overwrites the
    whole notes field, which is wrong for this: two quick voice notes in a
    row would silently lose the first."""
    row = await require_lead_access(db, user, external_id, for_update=True)
    if not row:
        raise HTTPException(404, "Lead not found in the identity registry")
    author = (data.author or user.display_name).strip()
    stamp = utcnow().strftime("%Y-%m-%d %H:%M UTC")
    entry = f"[{stamp}] {author}: {data.text.strip()}"
    row.notes = f"{row.notes}\n{entry}".strip() if row.notes else entry
    row.last_activity_type = "note_added"
    row.last_activity_at = utcnow()
    row.revision = max(1, int(row.revision or 0) + 1)
    db.add(ActivityEvent(actor_user_id=user.id, event_type="lead_note_added", summary=f"Note added by {author}", lead_id=row.external_id, metadata_json={"text": data.text.strip()}))
    await db.commit()
    return lead_state(row)

@router.post("/leads/{external_id}/outbound-attempt")
async def lead_outbound_attempt(external_id: str, data: LeadAttemptIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    row = await require_lead_access(db, user, external_id)
    if not row:
        raise HTTPException(404, "Lead not found in the identity registry")
    reason = await campaign_block_reason(db, row.id, data.channel)
    if reason:
        raise HTTPException(422, reason)
    await mark_outbound_attempt(db, row, user.id, data.channel)
    await db.commit()
    return lead_state(row)


class EmailInvalidIn(BaseModel):
    invalid: bool
    reason: str | None = Field(default=None, max_length=300)


@router.post("/leads/{external_id}/emails/{identity_id}/invalid")
async def set_lead_email_invalid(external_id: str, identity_id: str, data: EmailInvalidIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    """Flag an email as invalid by hand, or clear a flag that was wrong. Never deletes it."""
    row = await require_lead_access(db, user, external_id)
    if not row:
        raise HTTPException(404, "Lead not found in the identity registry")
    identity = await db.get(LeadContactIdentity, identity_id)
    if not identity or identity.lead_id != row.id or identity.kind != "email":
        raise HTTPException(404, "Email not found on this lead")
    await set_email_invalid(db, identity, row, invalid=data.invalid, reason=data.reason, actor_user_id=user.id)
    await db.commit()
    return {"id": identity.id, "value": identity.display_value, "invalid": identity.invalid, "invalid_reason": identity.invalid_reason}

@router.post("/leads/assign")
async def assign_leads(data: LeadAssignmentIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    if len(data.external_ids) != len(set(data.external_ids)):
        raise HTTPException(422, "Select each lead only once")
    if data.mode == "direct" and not (data.assignee_id or data.assignee_name):
        raise HTTPException(422, "Select an assignee")
    new_modes = {"single-rep", "even-split", "odd-even", "number-range", "fixed-quantity", "percentage-split", "manual-remainder", "revenue-balanced"}
    if data.mode in new_modes and data.expected_revisions is None:
        raise HTTPException(409, "Reload leads before distributing")
    options = {"assignee_name": data.assignee_name, "assignee_id": data.assignee_id,
               "round_robin_names": data.round_robin_names, "assignee_ids": data.assignee_ids,
               "ranges": data.ranges, "quantities": data.quantities, "percentages": data.percentages,
               "manual_assignments": data.manual_assignments, "remainder_assignee_id": data.remainder_assignee_id}
    allowed = {"direct": {"assignee_name", "assignee_id"}, "single-rep": {"assignee_id"},
               "round-robin": {"round_robin_names", "assignee_ids"},
               "even-split": {"assignee_ids"}, "odd-even": {"assignee_ids"},
               "number-range": {"ranges"}, "fixed-quantity": {"quantities"},
               "percentage-split": {"percentages"},
               "manual-remainder": {"manual_assignments", "remainder_assignee_id"},
               "revenue-balanced": {"assignee_ids"}, "take-back": set(), "unassign": set()}
    if any(value and key not in allowed[data.mode] for key, value in options.items()):
        raise HTTPException(422, "Unexpected assignment options for mode")
    if len(data.round_robin_names) != len(set(data.round_robin_names)):
        raise HTTPException(422, "Select each representative once")
    rows = list((await db.scalars(select(Lead).where(Lead.external_id.in_(data.external_ids), lead_scope(user)).order_by(Lead.external_id).with_for_update().execution_options(populate_existing=True))).all())
    if len(rows) != len(data.external_ids):
        raise HTTPException(409, "One or more leads are not synchronized with the backend")
    if data.expected_revisions is not None:
        if set(data.expected_revisions) != {row.external_id for row in rows} or any(
            row.revision != data.expected_revisions[row.external_id] for row in rows
        ):
            raise HTTPException(409, "Lead assignment changed. Reload before assigning.")
    by_id = {row.external_id: row for row in rows}
    ordered = [by_id[external_id] for external_id in data.external_ids]
    if (data.assignee_name and data.assignee_id) or (data.round_robin_names and data.assignee_ids):
        raise HTTPException(422, "Select one representative format")
    named = {}
    for name in set(data.round_robin_names + ([data.assignee_name] if data.assignee_name else [])):
        named[name] = await resolve_owner_id(db, name)
        if named[name] is None:
            raise HTTPException(422, f"Representative {name} does not uniquely match a member of this organization")
    recipients = set(data.assignee_ids) | set(data.quantities) | set(data.percentages) | set(data.manual_assignments.values())
    recipients |= {entry.assignee_id for entry in data.ranges}
    recipients |= {value for value in (data.assignee_id, data.remainder_assignee_id) if value}
    for recipient in sorted(recipients):
        await require_active_member(db, recipient, include_deactivated=True)
    if data.mode in new_modes and (data.assignee_name or data.round_robin_names):
        raise HTTPException(422, "Use member IDs for distribution")
    if data.assignee_ids and len(data.assignee_ids) != len(set(data.assignee_ids)):
        raise HTTPException(422, "Select each representative once")
    count = len(ordered)
    if data.mode in {"direct", "single-rep"}:
        if data.mode == "single-rep" and not data.assignee_id or data.mode == "direct" and not (data.assignee_id or data.assignee_name):
            raise HTTPException(422, "Select an assignee")
        if data.assignee_id and data.expected_revisions is None:
            raise HTTPException(409, "Reload leads before assigning by member ID")
        target = data.assignee_id or named[data.assignee_name]
        plan = [target] * count
    elif data.mode == "round-robin":
        targets = data.assignee_ids or [named[name] for name in data.round_robin_names]
        if not targets:
            raise HTTPException(422, "Select at least one representative")
        if data.assignee_ids and data.expected_revisions is None:
            raise HTTPException(409, "Reload leads before distributing")
        plan = [targets[index % len(targets)] for index in range(count)]
    elif data.mode == "even-split":
        if not data.assignee_ids:
            raise HTTPException(422, "Select representatives")
        plan = [recipient for index, recipient in enumerate(data.assignee_ids)
                for _ in range(count // len(data.assignee_ids) + (index < count % len(data.assignee_ids)))]
    elif data.mode == "revenue-balanced":
        from forge_backend.services.lead_assignment import revenue_balanced_plan
        if not data.assignee_ids:
            raise HTTPException(422, "Select representatives")
        plan = revenue_balanced_plan(ordered, data.assignee_ids)
    elif data.mode == "odd-even":
        if len(data.assignee_ids) != 2:
            raise HTTPException(422, "Select two representatives")
        plan = [data.assignee_ids[index % 2] for index in range(count)]
    elif data.mode == "number-range":
        plan = [None] * count
        for entry in data.ranges:
            if entry.end < entry.start or entry.end > count:
                raise HTTPException(422, "Invalid lead number range")
            for index in range(entry.start - 1, entry.end):
                if plan[index] is not None:
                    raise HTTPException(422, "Overlapping lead number ranges")
                plan[index] = entry.assignee_id
        if any(target is None for target in plan):
            raise HTTPException(422, "Every lead needs a range")
    elif data.mode in {"fixed-quantity", "percentage-split"}:
        allocation = data.quantities if data.mode == "fixed-quantity" else data.percentages
        if not allocation or any(value < 0 for value in allocation.values()):
            raise HTTPException(422, "Select nonnegative allocations")
        if data.mode == "fixed-quantity":
            if sum(allocation.values()) != count:
                raise HTTPException(422, "Quantities must cover every lead")
            sizes = list(allocation.values())
        else:
            if sum(allocation.values()) != 100:
                raise HTTPException(422, "Percentages must total 100")
            raw = [count * value for value in allocation.values()]
            sizes = [value // 100 for value in raw]
            for index in sorted(range(len(raw)), key=lambda i: (-(raw[i] % 100), i))[:count - sum(sizes)]:
                sizes[index] += 1
        plan = [recipient for recipient, size in zip(allocation, sizes) for _ in range(size)]
    elif data.mode == "manual-remainder":
        if set(data.manual_assignments) - set(data.external_ids):
            raise HTTPException(422, "Manual assignment references an unselected lead")
        if any(external_id not in data.manual_assignments for external_id in data.external_ids) and not data.remainder_assignee_id:
            raise HTTPException(422, "Select a remainder representative")
        plan = [data.manual_assignments.get(external_id, data.remainder_assignee_id) for external_id in data.external_ids]
    else:
        plan = [user.id if data.mode == "take-back" else None] * count
    if data.expected_plan is not None:
        actual = [(row.external_id, target, row.revision) for row, target in zip(ordered, plan)]
        if actual != [(item.external_id, item.assignee_id, item.revision) for item in data.expected_plan]:
            raise HTTPException(409, "Assignment plan changed. Preview again.")
    if data.preview:
        from forge_backend.services.lead_assignment import assignment_totals
        return {"preview": True, "mode": data.mode, "count": count,
                "assignments": [{"external_id": row.external_id, "assignee_id": target,
                                 "revision": row.revision} for row, target in zip(ordered, plan)],
                "totals": assignment_totals(ordered, plan)}
    changed = 0
    for row, target in zip(ordered, plan):
        if row.owner_user_id != target:
            row.owner_user_id = target
            row.revision = max(1, int(row.revision or 0) + 1)
            changed += 1
    db.add(ActivityEvent(actor_user_id=user.id, event_type="lead_assignment_changed", summary=f"Updated assignment for {changed} leads", metadata_json={"mode": data.mode, "count": len(rows), "changed": changed}))
    await db.commit()
    return {"updated": len(rows), "mode": data.mode}

@router.post("/communications/inbound")
async def communication_inbound(data: InboundCommunicationIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    kind = "phone" if data.channel in {"sms", "whatsapp"} else "email"
    lead = await resolve_lead_by_contact(db, kind, data.contact)
    if not lead:
        return {"matched": False, "status": None}
    if not await lead_accessible(db, user, lead):
        raise HTTPException(404, "Lead not found")
    status = await mark_inbound_response(db, lead, user.id, data.channel, data.body)
    await db.commit()
    return {"matched": True, **lead_state(lead), "status": status}

@router.post("/email/tracking")
async def create_email_tracking(data: TrackingCreateIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    lead = await require_lead_access(db, user, data.lead_id)
    if not lead:
        raise HTTPException(404, "Lead not found")
    normalized = normalize_email(data.recipient_email)
    identity = await db.scalar(select(LeadContactIdentity).where(LeadContactIdentity.lead_id == lead.id, LeadContactIdentity.kind == "email", LeadContactIdentity.normalized_value == normalized))
    if not identity:
        raise HTTPException(422, "Recipient email is not attached to this lead")
    tracking = EmailTracking(lead_id=lead.id, message_id=data.message_id, recipient_email=normalized)
    db.add(tracking)
    await db.commit()
    return {"token": tracking.token, "pixel_path": tracking_path(tracking.token, db.info.get("organization_id"))}

_TRACKING_PIXEL = bytes.fromhex("47494638396101000100800000000000ffffff21f90401000000002c00000000010001000002024401003b")

@router.get("/email/tracking/{token}.gif")
async def open_email_tracking(token: str, db: AsyncSession = Depends(db_session)):
    identity = parse_tracking_token(token)
    tracking = None
    if identity is not None:
        token, organization_id = identity
        if organization_id is not None:
            await set_request_context(db, organization_id=organization_id)
        tracking = await db.scalar(select(EmailTracking).where(EmailTracking.token == token).with_for_update().execution_options(populate_existing=True))
    if tracking:
        now = utcnow()
        tracking.first_opened_at = tracking.first_opened_at or now
        tracking.last_opened_at = now
        tracking.open_count += 1
        lead = await db.get(Lead, tracking.lead_id)
        if lead:
            await mark_email_open(db, lead, lead.owner_user_id)
        await db.commit()
    return Response(content=_TRACKING_PIXEL, media_type="image/gif", headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"})

class CallDispositionIn(BaseModel):
    disposition: str
    callback_at: datetime | None = None

    @field_validator("disposition")
    @classmethod
    def valid_disposition(cls, value: str) -> str:
        allowed = {"answered", "no_answer", "callback", "voicemail", "bad_number", "do_not_engage"}
        if value not in allowed:
            raise ValueError("Invalid call disposition")
        return value

@router.post("/communications/calls/{call_id}/disposition")
async def communication_call_disposition(call_id: str, data: CallDispositionIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    call = await db.scalar(select(CallSession).where(CallSession.id == call_id).with_for_update().execution_options(populate_existing=True))
    if not call:
        raise HTTPException(404, "Call not found")
    await require_phone_recipient_access(db, user, call.lead_id, call.remote_number)
    if call.state not in {"ended", "completed"} or call.ended_at is None:
        raise HTTPException(409, "End the call before saving its result")
    lead = await require_lead_access(db, user, call.lead_id, for_update=True)
    if data.callback_at is not None:
        if data.disposition != "callback" or data.callback_at.utcoffset() is None or not lead:
            raise HTTPException(422, "A scheduled callback requires a lead and timezone-aware callback date")
    def result():
        return {"call_id": call.id, "disposition": call.disposition, "state": call.state, "lead_status": lead.status if lead else None, "unsubscribed": lead.unsubscribed if lead else False, "do_not_engage": lead.do_not_engage if lead else False, "callback_at": as_utc(lead.followup_at).isoformat() if lead and lead.followup_at else None}
    if call.disposition:
        if call.disposition == data.disposition and (data.callback_at is None or (lead and lead.followup_at and as_utc(lead.followup_at)==as_utc(data.callback_at))):
            return result()
        raise HTTPException(409, "Call result already recorded. Refresh the call history.")
    if data.callback_at is not None:
        if as_utc(data.callback_at) <= utcnow() or lead.do_not_engage or lead.unsubscribed or lead.status in {"ignore", "closed"}:
            raise HTTPException(422, "Callback date or lead status is not eligible")
        lead.followup_at = data.callback_at
    call.disposition = data.disposition
    call.state = "completed"
    if lead:
        lead.attempted = True
        if data.disposition == "answered" and lead.status not in {"contract", "closed", "ignore"}:
            lead.status = "engaging"
        elif data.disposition == "do_not_engage":
            lead.status = "ignore"
            lead.do_not_engage = True
            await cancel_pending_campaign_recipients(db, lead, "Call marked Do Not Engage")
        lead.last_activity_type = f"call_{data.disposition}"
        lead.last_activity_at = utcnow()
        lead.revision += 1
    db.add(ActivityEvent(actor_user_id=user.id, event_type="call_disposition_saved", summary=f"Call result: {data.disposition.replace('_', ' ')}", lead_id=call.lead_id, metadata_json={"call_id": call.id, "disposition": data.disposition, "callback_at": data.callback_at.isoformat() if data.callback_at else None}))
    await db.commit()
    return result()


@router.get("/communications/calls/sessions")
async def list_crm_call_sessions(user: User = Depends(current_user), db: AsyncSession = Depends(db_session),
                                 limit: int = Query(100, ge=1, le=100), offset: int = Query(0, ge=0)):
    """Stored CRM commands only; phone history remains a separate source."""
    query = select(CallSession).where(lead_reference_scope(user, CallSession.lead_id), phone_reference_scope(user, CallSession.remote_number))
    rows = list((await db.scalars(query.order_by(CallSession.started_at.desc(), CallSession.id).offset(offset).limit(limit+1))).all())
    return {"rows": [{"id": row.id, "phone_number": row.remote_number, "lead_id": row.lead_id,
                       "started_at": row.started_at.isoformat() if row.started_at else None,
                       "ended_at": row.ended_at.isoformat() if row.ended_at else None,
                       "state": row.state, "disposition": row.disposition} for row in rows[:limit]],
            "next_offset": offset+limit if len(rows)>limit else None}


@router.get("/communications/calls/history")
async def list_phone_call_history(
    user: User = Depends(current_user), db: AsyncSession = Depends(db_session),
    device_id: str | None = Query(default=None, max_length=256),
    phone_number: str | None = Query(default=None, max_length=32),
    lead_id: str | None = Query(default=None, max_length=64),
    direction: str | None = Query(default=None, max_length=16),
    matched_only: bool = Query(default=False),
    search: str | None = Query(default=None, max_length=200),
    limit: int = Query(100, ge=1, le=500),
):
    """Real call history pulled off the connected phones' own PBAP call log --
    every call on the phone, not just ones placed from the CRM. Mirrors
    /communications/sms/messages's shape and scoping exactly."""
    query = select(PhoneCallLog)
    if user.role != "owner":
        # Exclude hidden leads and numbers associated with them.
        query = query.where(lead_reference_scope(user, PhoneCallLog.lead_id),
                            PhoneCallLog.phone_number.not_in(await hidden_phone_numbers(db, user)))
    if device_id:
        query = query.where(PhoneCallLog.device_id == device_id)
    if phone_number:
        query = query.where(PhoneCallLog.phone_number == (normalize_phone(phone_number) or phone_number))
    if lead_id:
        query = query.where(PhoneCallLog.lead_id == lead_id)
    if direction:
        query = query.where(PhoneCallLog.direction == direction)
    if matched_only:
        query = query.where(PhoneCallLog.lead_id.is_not(None))
    if search:
        query = query.where(func.lower(PhoneCallLog.remote_name).like(f"%{search.strip().lower()}%"))
    rows = (await db.scalars(query.order_by(PhoneCallLog.occurred_at.desc().nullslast(), PhoneCallLog.imported_at.desc()).limit(limit))).all()
    return [{"id": row.id, "device_id": row.device_id, "direction": row.direction,
             "phone_number": row.phone_number, "remote_name": row.remote_name, "lead_id": row.lead_id,
             "occurred_at": row.occurred_at.isoformat() if row.occurred_at else None,
             "imported_at": row.imported_at.isoformat() if row.imported_at else None} for row in rows]

@router.post("/communications/sms")
async def communication_sms(data: CommunicationSmsIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session), idempotency_key: ManualSendKey = None):
    normalized_number = normalize_phone(data.phone_number)
    lead = await require_phone_recipient_access(db, user, data.lead_id, normalized_number, validate_identity=True)
    reason = await campaign_block_reason(db, lead.id if lead else data.lead_id, "sms", normalized_number)
    if reason:
        raise HTTPException(422, reason)
    # Explicit opt-outs are checked above. The phone engine determines
    # whether an otherwise eligible number can actually receive a text.
    send_key = await reserve_manual_send(db, user, "sms", idempotency_key)
    try:
        engine = await phone_request("POST", "/send-sms", {"phone": normalized_number, "message": data.body, "deviceMode": f"device:{data.device_id}"}, user_id=user.id, shared_device=True)
    except PhoneEngineError as exc:
        detail = await manual_phone_failure(db, user, channel="sms", lead=lead, device_id=data.device_id,
                                            send_key=send_key, definitive=isinstance(exc, PhoneRouteUnavailable), detail=str(exc))
        raise HTTPException(503, detail) from exc
    if engine.get("ok") is False:
        detail = await manual_phone_failure(db, user, channel="sms", lead=lead, device_id=data.device_id,
                                            send_key=send_key, definitive=True, detail=engine.get("error") or "SMS send failed")
        raise HTTPException(502, detail)
    await record_sms_acceptance(db, engine=engine, user_id=user.id, destination=normalized_number,
                                lead=lead, device_id=data.device_id,
                                bridge_user_id=engine.get("_bridge_user_id"))
    await finish_manual_send(db, send_key)
    await db.commit()
    return {"sent": False, "accepted_by_phone": True, "device_id": engine.get("deviceId") or data.device_id, "engine": engine, "lead": lead_state(lead) if lead else None}

@router.post("/communications/whatsapp")
async def communication_whatsapp(data: CommunicationWhatsAppIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session), idempotency_key: ManualSendKey = None):
    normalized_number = normalize_phone(data.phone_number)
    lead = await require_phone_recipient_access(db, user, data.lead_id, normalized_number, validate_identity=True)
    reason = await campaign_block_reason(db, lead.id if lead else data.lead_id, "whatsapp", normalized_number)
    if reason:
        raise HTTPException(422, reason)
    if data.from_user_id and data.from_user_id != user.id:
        raise HTTPException(403, "Use your own linked WhatsApp account")
    sender = user
    send_key = await reserve_manual_send(db, user, "whatsapp", idempotency_key)
    try:
        engine = await wa_request("POST", "/send", {"to": normalized_number, "message": data.body}, user_id=sender.id,
                                  connection_id=data.connection_id)
    except WaEngineError as exc:
        raise HTTPException(503, str(exc)) from exc
    await record_whatsapp_acceptance(db, engine=engine, user_id=sender.id, destination=normalized_number,
                                     body=data.body, lead=lead, connection_id=data.connection_id)
    await finish_manual_send(db, send_key)
    await db.commit()
    return {"sent": False, "accepted": True, "wa_message_id": engine.get("id"), "status": "accepted", "from_user_id": sender.id, "lead": lead_state(lead) if lead else None}

async def require_email_recipient_access(db: AsyncSession, user: User, lead_id: str | None,
                                         to: str, cc: str | None, bcc: str | None) -> Lead | None:
    """Check the entire SMTP envelope before any recipient can be contacted."""
    try:
        recipients = recipient_addresses(to, cc, bcc)
    except EmailTransportError as exc:
        raise HTTPException(422, "At least one valid email recipient is required") from exc
    lead = await require_lead_access(db, user, lead_id)
    for address in dict.fromkeys(normalize_email(value) for value in recipients):
        contact_lead = await resolve_lead_by_contact(db, "email", address)
        if contact_lead and not await lead_accessible(db, user, contact_lead):
            raise HTTPException(404, "Lead not found")
        reason = await campaign_block_reason(db, contact_lead.id if contact_lead else (lead.id if lead else lead_id), "email", address)
        if reason:
            raise HTTPException(422, reason)
        if lead is None:
            lead = contact_lead
    return lead


def verified_email_attachment(filename: str, content_type: str | None, content: bytes):
    filename = safe_filename(filename)
    try:
        mime_type = verified_content_type(BytesIO(content), filename, content_type)
    except (ValueError, OSError):
        raise HTTPException(415, "File contents do not match the claimed attachment type") from None
    return filename, mime_type, content


def decode_email_attachments(uploads: list[EmailAttachmentIn]):
    """JSON attachments are decoded in memory, never into multipart temp files."""
    attachments = []
    total = 0
    for upload in uploads:
        remaining = settings.max_upload_bytes - total
        if len(upload.content_base64) > 4 * ((remaining + 2) // 3):
            raise HTTPException(413, "Attachments exceed the configured upload limit")
        try:
            content = b64decode(upload.content_base64, validate=True)
        except (Base64Error, ValueError):
            raise HTTPException(422, "Invalid attachment encoding") from None
        total += len(content)
        if total > settings.max_upload_bytes:
            raise HTTPException(413, "Attachments exceed the configured upload limit")
        attachments.append(verified_email_attachment(upload.filename, upload.content_type, content))
    return attachments


async def manual_email_failure(db, exc: EmailTransportError, send_key: str | None, *, private: bool = False,
                               work_context: dict | None = None) -> HTTPException:
    await db.rollback()
    definitive = isinstance(exc, (EmailRejected, EmailPartialDelivery))
    outcome = "partial" if isinstance(exc, EmailPartialDelivery) else "failed" if definitive else "unknown"
    if definitive and send_key is not None:
        await finish_manual_send(db, send_key)
    if not private and work_context:
        metadata = {"mailbox_id": work_context["mailbox_id"], "outcome": outcome}
        if isinstance(exc, EmailPartialDelivery):
            metadata.update(message_id=exc.message_id, refused_addresses=list(exc.refused))
            refused = {normalize_email(address) for address in exc.refused}
            metadata["recipient_outcomes"] = [
                {"address": address, "status": "failed" if normalize_email(address) in refused else "accepted"}
                for address in work_context.get("recipients", [])
            ]
        else:
            metadata["recipient_outcomes"] = [
                {"address": address, "status": outcome}
                for address in work_context.get("recipients", [])
            ]
        db.add(ActivityEvent(actor_user_id=work_context["actor_user_id"],
                             event_type=f"email_{outcome}", summary=str(exc),
                             lead_id=work_context["lead_id"], metadata_json=metadata))
    if (definitive and send_key is not None) or (not private and work_context):
        await db.commit()
    if isinstance(exc, EmailRecipientsRefused) and not private:
        return await refused_recipient_exception(db, exc)
    if isinstance(exc, EmailRejected):
        return HTTPException(422, str(exc))
    if isinstance(exc, EmailPartialDelivery):
        return HTTPException(409, str(exc))
    return HTTPException(503, str(exc))


async def send_private_message(db, user, mailbox, data, idempotency_key):
    if mailbox.owner_user_id != user.id or not mailbox.enabled:
        raise HTTPException(404, "Private mailbox not found")
    if data.lead_id:
        raise HTTPException(422, "Private email cannot be linked to a company lead")
    if mailbox.smtp_port != 465 and not mailbox.smtp_use_tls:
        raise HTTPException(409, "Private email requires encrypted SMTP")
    # Read-only recipient checks, with no lead history writes.
    await require_email_recipient_access(db, user, None, data.to, data.cc, data.bcc)
    attachments = decode_email_attachments(data.attachments)
    password = decrypt_secret(mailbox.password_encrypted)
    send_key = await reserve_manual_send(db, user, "email", idempotency_key, private=True)
    copied = False

    def save_sent(message):
        nonlocal copied
        copied = append_private_sent(mailbox, password, message, data.bcc)

    try:
        message_id = await run_in_threadpool(send_email, sender_name=mailbox.display_name,
            sender_address=mailbox.email_address, to=data.to, cc=data.cc, bcc=data.bcc,
            subject=data.subject, body=data.body, smtp_host=mailbox.smtp_host, smtp_port=mailbox.smtp_port,
            smtp_use_tls=mailbox.smtp_use_tls, smtp_username=mailbox.login_username or mailbox.email_address,
            smtp_password=password, attachments=attachments, sent_copy=save_sent)
    except EmailTransportError as exc:
        raise await manual_email_failure(db, exc, send_key, private=True) from None
    except ValueError:
        raise HTTPException(422, "Invalid email message") from None
    if send_key is not None:
        await finish_manual_send(db, send_key)
        await db.commit()
    return {"sent": False, "accepted": True, "message_id": message_id, "lead": None, "provider_sent_copy": copied}


async def finish_work_email_acceptance(db, user, mailbox, lead, lead_id, message_id, subject, send_key, *, attachments=0, recipients=()):
    await mark_outbound_attempt(db, lead, user.id, "email", mailbox_id=mailbox.id)
    metadata = {"message_id": message_id, "subject": subject, "mailbox_id": mailbox.id,
                "outcome": "accepted",
                "recipient_outcomes": [{"address": address, "status": "accepted"} for address in recipients]}
    if attachments:
        metadata["attachments"] = attachments
    db.add(ActivityEvent(actor_user_id=user.id, event_type="email_accepted",
                         summary="Mail server accepted email",
                         lead_id=lead.external_id if lead else lead_id, metadata_json=metadata))
    await finish_manual_send(db, send_key)
    await db.commit()
    return {"sent": False, "accepted": True, "message_id": message_id, "lead": lead_state(lead) if lead else None}


@router.post("/communications/email/send")
async def communication_email_send(data: CommunicationEmailIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session), idempotency_key: ManualSendKey = None):
    mailbox = await resolve_sending_mailbox(db, user, data.from_mailbox)
    if not is_company_mailbox(mailbox.email_address):
        return await send_private_message(db, user, mailbox, data, idempotency_key)
    if data.attachments:
        raise HTTPException(422, "Use the multipart endpoint for work-mail attachments")
    lead = await require_email_recipient_access(db, user, data.lead_id, data.to, data.cc, data.bcc)
    send_key = await reserve_manual_send(db, user, "email", idempotency_key)
    work_context = {"mailbox_id": mailbox.id, "actor_user_id": user.id,
                    "lead_id": (lead.external_id or lead.id) if lead else None,
                    "recipients": recipient_addresses(data.to, data.cc, data.bcc)}
    tracking = None
    html = None
    if data.track and lead and settings.public_base_url:
        tracking = EmailTracking(lead_id=lead.id, recipient_email=normalize_email(data.to))
        db.add(tracking)
        await db.flush()
        pixel = settings.public_base_url.rstrip("/") + tracking_path(tracking.token, db.info.get("organization_id"))
        html = f"<div>{html_escape(data.body).replace(chr(10), '<br>')}</div><img src=\"{pixel}\" width=\"1\" height=\"1\" alt=\"\">"
    try:
        message_id = await run_in_threadpool(
            send_email, sender_name=mailbox.display_name, sender_address=mailbox.email_address,
            to=data.to, cc=data.cc, bcc=data.bcc, subject=data.subject, body=data.body, html=html,
            smtp_host=mailbox.smtp_host, smtp_port=mailbox.smtp_port, smtp_use_tls=mailbox.smtp_use_tls,
            smtp_username=mailbox.login_username or mailbox.email_address, smtp_password=decrypt_secret(mailbox.password_encrypted),
        )
    except EmailTransportError as exc:
        raise await manual_email_failure(db, exc, send_key, work_context=work_context) from None
    if tracking:
        tracking.message_id = message_id
    return await finish_work_email_acceptance(
        db, user, mailbox, lead, data.lead_id, message_id, data.subject, send_key,
        recipients=work_context["recipients"])


@router.post("/communications/email/send-multipart")
async def communication_email_send_multipart(
    from_mailbox: str = Form(...), to: str = Form(...), cc: str | None = Form(default=None), bcc: str | None = Form(default=None),
    subject: str = Form(default=""), body: str = Form(...), html: str | None = Form(default=None), lead_id: str | None = Form(default=None), track: bool = Form(default=True),
    files: list[UploadFile] | None = File(default=None), user: User = Depends(current_user), db: AsyncSession = Depends(db_session),
    idempotency_key: ManualSendKey = None,
):
    mailbox = await resolve_sending_mailbox(db, user, from_mailbox)
    if not is_company_mailbox(mailbox.email_address):
        raise HTTPException(409, "Private attachment sending requires a memory-only upload path")
    lead = await require_email_recipient_access(db, user, lead_id, to, cc, bcc)
    uploads = files or []
    if len(uploads) > 20:
        raise HTTPException(422, "A maximum of 20 attachments is allowed")
    attachments = []
    total = 0
    for upload in uploads:
        content = await upload.read(settings.max_upload_bytes - total + 1)
        total += len(content)
        if total > settings.max_upload_bytes:
            raise HTTPException(413, "Attachments exceed the configured upload limit")
        attachments.append(verified_email_attachment(upload.filename or "attachment", upload.content_type, content))
    send_key = await reserve_manual_send(db, user, "email", idempotency_key)
    work_context = {"mailbox_id": mailbox.id, "actor_user_id": user.id,
                    "lead_id": (lead.external_id or lead.id) if lead else None,
                    "recipients": recipient_addresses(to, cc, bcc)}
    tracking = None
    rendered_html = html
    if track and lead and settings.public_base_url:
        tracking = EmailTracking(lead_id=lead.id, recipient_email=normalize_email(to))
        db.add(tracking)
        await db.flush()
        pixel = settings.public_base_url.rstrip("/") + tracking_path(tracking.token, db.info.get("organization_id"))
        rendered_html = (rendered_html or f"<div>{html_escape(body).replace(chr(10), '<br>')}</div>") + f"<img src=\"{pixel}\" width=\"1\" height=\"1\" alt=\"\">"
    try:
        message_id = await run_in_threadpool(
            send_email, sender_name=mailbox.display_name, sender_address=mailbox.email_address,
            to=to, cc=cc, bcc=bcc, subject=subject, body=body, html=rendered_html, attachments=attachments,
            smtp_host=mailbox.smtp_host, smtp_port=mailbox.smtp_port, smtp_use_tls=mailbox.smtp_use_tls,
            smtp_username=mailbox.login_username or mailbox.email_address, smtp_password=decrypt_secret(mailbox.password_encrypted),
        )
    except EmailTransportError as exc:
        raise await manual_email_failure(db, exc, send_key, work_context=work_context) from None
    if tracking:
        tracking.message_id = message_id
    return await finish_work_email_acceptance(
        db, user, mailbox, lead, lead_id, message_id, subject, send_key, attachments=len(attachments),
        recipients=work_context["recipients"])
