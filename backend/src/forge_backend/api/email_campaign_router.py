"""Email campaigns use the existing mailbox transport and outbound reservation ledger."""
from forge_backend.services.lead_access import require_campaign_visibility, lead_accessible, lead_scope
from datetime import datetime, timezone
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from forge_backend.api.campaign_schedule import CampaignTimezone
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.api.dependencies import current_user, refresh_member_authorization
from forge_backend.api.router import render_campaign_text
from forge_backend.services.mailbox_access import is_company_mailbox, mailbox_accessible, campaign_mailboxes_accessible
from forge_backend.core.database import db_session
from forge_backend.models import ActivityEvent, EmailCampaign, EmailCampaignRecipient, Lead, LeadContactIdentity, Mailbox, MessageTemplate, User
from forge_backend.services.lead_identity import campaign_block_reason, mark_outbound_attempt, normalize_email, resolve_lead
from forge_backend.services.email_campaign_engine import enqueue_next_email_recipient, sender_pool
from forge_backend.services.campaign_review import audience_snapshot, require_campaign_recipients, reject_partial_commit, campaign_job_replay
from forge_backend.services.email_transport import configured
from forge_backend.models.outbound_entities import OutboundReservation
from forge_backend.services.outbound_reservations import organization_for, record_outbound_send, unresolved_outbound_send, park_uncertain_campaign_jobs
from forge_backend.services.sending_policy import record_send
from forge_backend.services.email_sent_evidence import require_provider_sent_evidence

router = APIRouter(prefix="/api/v1/email/campaigns")


class EmailCampaignStateOut(BaseModel):
    id: str
    state: str


class EmailCampaignIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    owner_user_id: str
    sender_user_id: str
    mailbox_id: str
    template_id: str
    start_at: datetime | None = None
    timezone: CampaignTimezone = "America/New_York"
    min_delay_seconds: int = Field(default=0, ge=0)
    max_delay_seconds: int = Field(default=0, ge=0)
    sender_pool: list[dict[str, str]] = Field(default_factory=list, max_length=100)


class EmailCampaignEdit(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    start_at: datetime | None = None
    timezone: CampaignTimezone | None = None
    min_delay_seconds: int | None = Field(default=None, ge=0)
    max_delay_seconds: int | None = Field(default=None, ge=0)


class EmailRecipientIn(BaseModel):
    job_id: UUID | None = None
    lead_id: str = Field(min_length=1, max_length=64)
    email_address: str = Field(min_length=3, max_length=320)

    @field_validator("email_address")
    @classmethod
    def valid_address(cls, value: str) -> str:
        address = normalize_email(value)
        local, separator, domain = address.partition("@")
        if (not separator or address.count("@") != 1 or not local or not domain or "." not in domain
                or domain.startswith(".") or domain.endswith(".")
                or any(c.isspace() or c in "<>;,\"" for c in address)):
            raise ValueError("Invalid email address")
        return address


class EmailRecipientsIn(BaseModel):
    preview: bool = False
    require_all: bool = False
    recipients: list[EmailRecipientIn] = Field(min_length=1, max_length=1000)


class EmailStateIn(BaseModel):
    action: str

    @field_validator("action")
    @classmethod
    def valid_action(cls, value: str) -> str:
        if value not in {"start", "resume", "pause", "stop", "emergency_stop"}:
            raise ValueError("Invalid campaign action")
        return value


class EmailReconciliationIn(BaseModel):
    confirmed_status: str
    message_id: str | None = Field(default=None, max_length=998)

    @field_validator("confirmed_status")
    @classmethod
    def valid_status(cls, value: str) -> str:
        if value not in {"sent", "failed"}:
            raise ValueError("Confirm sent or failed")
        return value


def event(db: AsyncSession, user: User, action: str, campaign: EmailCampaign, **metadata: object) -> None:
    db.add(ActivityEvent(actor_user_id=user.id, event_type=f"email_campaign_{action}",
        summary=f"{action.replace('_', ' ').title()} email campaign {campaign.name}",
        metadata_json={"campaign_id": campaign.id, **metadata}))


async def get_campaign(db: AsyncSession, user: User, campaign_id: str, *, lock: bool = False) -> EmailCampaign:
    query = select(EmailCampaign).where(EmailCampaign.id == campaign_id)
    if lock:
        query = query.with_for_update()
    campaign = await db.scalar(query)
    if campaign is None:
        raise HTTPException(404, "Campaign not found")
    if not await campaign_mailboxes_accessible(db, user, campaign):
        raise HTTPException(404, "Campaign not found")
    await require_campaign_visibility(db, user, campaign.id, EmailCampaignRecipient)
    return campaign


async def sender_and_mailbox(db: AsyncSession, campaign: EmailCampaign) -> tuple[User, Mailbox]:
    owner = await refresh_member_authorization(db, campaign.owner_user_id)
    sender = await refresh_member_authorization(db, campaign.sender_user_id)
    mailbox = await db.get(Mailbox, campaign.mailbox_id)
    if mailbox is None or not mailbox.enabled or not is_company_mailbox(mailbox.email_address) or not await mailbox_accessible(db, owner, mailbox) or not await mailbox_accessible(db, sender, mailbox):
        raise HTTPException(403, "Campaign mailbox is unavailable to the sender")
    return sender, mailbox


@router.post("", response_model=EmailCampaignStateOut)
async def create_email_campaign(data: EmailCampaignIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    if data.max_delay_seconds < data.min_delay_seconds:
        raise HTTPException(422, "Invalid delay range")
    # The authenticated creator owns the audience; transport selection is separate.
    data = data.model_copy(update={"owner_user_id": user.id})
    owner = await refresh_member_authorization(db, user.id)
    sender = await refresh_member_authorization(db, data.sender_user_id)
    template = await db.get(MessageTemplate, data.template_id)
    if not template or template.channel != "email" or not template.published or template.archived or not template.subject.strip() or not template.body.strip():
        raise HTTPException(422, "Published email template is required")
    mailbox = await db.get(Mailbox, data.mailbox_id)
    if not mailbox or not mailbox.enabled or not is_company_mailbox(mailbox.email_address) or not await mailbox_accessible(db, user, mailbox) or not await mailbox_accessible(db, sender, mailbox):
        raise HTTPException(422, "Selected mailbox is unavailable")
    pool = data.sender_pool or [{"sender_user_id": data.sender_user_id, "mailbox_id": data.mailbox_id}]
    normalized_pool = []
    for entry in pool:
        sender_id = str(entry.get("sender_user_id") or "")
        mailbox_id = str(entry.get("mailbox_id") or "")
        if not sender_id or not mailbox_id:
            raise HTTPException(422, "Every sender pool entry needs sender_user_id and mailbox_id")
        pool_sender = await refresh_member_authorization(db, sender_id)
        pool_mailbox = await db.get(Mailbox, mailbox_id)
        if not pool_mailbox or not pool_mailbox.enabled or not is_company_mailbox(pool_mailbox.email_address) or not await mailbox_accessible(db, user, pool_mailbox) or not await mailbox_accessible(db, pool_sender, pool_mailbox):
            raise HTTPException(422, "A sender pool mailbox is unavailable")
        normalized_pool.append({"sender_user_id": sender_id, "mailbox_id": mailbox_id})
    values = data.model_dump(exclude={"sender_pool"})
    row = EmailCampaign(**{**values, "name": data.name.strip(), "sender_pool_json": normalized_pool})
    if not row.name:
        raise HTTPException(422, "Campaign name is required")
    db.add(row)
    await db.flush()
    event(db, user, "created", row)
    await db.commit()
    return {"id": row.id, "state": row.state}


@router.patch("/{campaign_id}", response_model=EmailCampaignStateOut)
async def edit_email_campaign(campaign_id: str, data: EmailCampaignEdit, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    row = await get_campaign(db, user, campaign_id, lock=True)
    if row.state != "draft":
        raise HTTPException(409, "Only a draft campaign can be edited")
    values = data.model_dump(exclude_unset=True)
    if any(value is None for key, value in values.items() if key != "start_at"):
        raise HTTPException(422, "Campaign settings cannot be cleared")
    if "name" in values:
        values["name"] = values["name"].strip()
        if not values["name"]:
            raise HTTPException(422, "Campaign name is required")
    if values.get("max_delay_seconds", row.max_delay_seconds) < values.get("min_delay_seconds", row.min_delay_seconds):
        raise HTTPException(422, "Invalid delay range")
    for key, value in values.items():
        setattr(row, key, value)
    if values:
        event(db, user, "edited", row, fields=list(values))
    await db.commit()
    return {"id": row.id, "state": row.state}


async def eligible_email(db: AsyncSession, user: User, lead_id: str, address: str):
    lead = await resolve_lead(db, lead_id)
    if not lead or (not await lead_accessible(db, user, lead)):
        return None, "Lead not found"
    identity = await db.scalar(select(LeadContactIdentity).where(LeadContactIdentity.lead_id == lead.id,
        LeadContactIdentity.kind == "email", LeadContactIdentity.normalized_value == address))
    if identity is None:
        return None, "Email address is not attached to this lead"
    reason = await campaign_block_reason(db, lead.id, "email", address)
    return lead, reason


def rendered_email(template: MessageTemplate, lead: Lead) -> tuple[str, str] | None:
    subject = render_campaign_text(template.subject, lead)
    body = render_campaign_text(template.body, lead)
    if not subject.strip() or len(subject) > 998 or not body.strip() or "\r" in subject or "\n" in subject:
        return None
    return subject, body


@router.post("/{campaign_id}/recipients/bulk")
async def add_email_recipients(campaign_id: str, data: EmailRecipientsIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    row = await get_campaign(db, user, campaign_id, lock=True)
    if row.state != "draft":
        raise HTTPException(409, "Recipients can only be added to drafts")
    template = await db.get(MessageTemplate, row.template_id)
    if not template or template.channel != "email" or not template.published or template.archived:
        raise HTTPException(409, "Campaign template is unavailable")
    sender, _mailbox = await sender_and_mailbox(db, row)
    accepted = 0
    accepted_recipients = []
    rejected = []
    for item in data.recipients:
        address = item.email_address
        lead, reason = await eligible_email(db, user, item.lead_id, address)
        if reason:
            rejected.append({"lead_id": item.lead_id, "reason": reason})
            continue
        rendered = rendered_email(template, lead)
        if rendered is None:
            rejected.append({"lead_id": item.lead_id, "reason": "Personalized email is empty or has an invalid subject"})
            continue
        if not data.preview and await campaign_job_replay(db, EmailCampaignRecipient, row.id, item.job_id,
                lead.id, "email_address", address):
            accepted += 1
            continue
        if data.preview:
            accepted_recipients.append({"lead_id": item.lead_id, "email_address": address})
        else:
            db.add(EmailCampaignRecipient(**({"id": str(item.job_id)} if item.job_id else {}),
                campaign_id=row.id, lead_id=lead.id, email_address=address,
                rendered_subject=rendered[0], rendered_body=rendered[1],
                template_version=template.version))
        accepted += 1
    if data.preview:
        return {"preview": True, "accepted": accepted, "accepted_recipients": accepted_recipients, "rejected": rejected}
    await reject_partial_commit(db, data.require_all, rejected)
    event(db, user, "audience_updated", row, accepted=accepted, rejected=len(rejected))
    await db.commit()
    return {"accepted": accepted, "rejected": rejected}


@router.get("/{campaign_id}/audience-review")
async def review_email_audience(campaign_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    row = await get_campaign(db, user, campaign_id)
    return await audience_snapshot(db, row, EmailCampaignRecipient, "email_address")


@router.post("/{campaign_id}/recipients/refresh-addresses")
async def refresh_email_recipient_addresses(campaign_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    """Add eligible addresses for leads already selected in a draft audience."""
    row = await get_campaign(db, user, campaign_id, lock=True)
    if row.state != "draft":
        raise HTTPException(409, "Recipients can only be refreshed in drafts")
    existing = (await db.execute(select(EmailCampaignRecipient.lead_id, EmailCampaignRecipient.email_address)
        .where(EmailCampaignRecipient.campaign_id == campaign_id))).all()
    selected_leads = {lead_id for lead_id, _address in existing}
    known = {(lead_id, normalize_email(address)) for lead_id, address in existing}
    if not selected_leads:
        return {"accepted": 0, "rejected": []}
    identities = (await db.scalars(select(LeadContactIdentity).where(
        LeadContactIdentity.lead_id.in_(selected_leads), LeadContactIdentity.kind == "email")
        .order_by(LeadContactIdentity.lead_id, LeadContactIdentity.is_primary.desc(),
                  LeadContactIdentity.created_at, LeadContactIdentity.id))).all()
    additions = []
    for identity in identities:
        address = normalize_email(identity.normalized_value)
        key = (identity.lead_id, address)
        if key in known:
            continue
        try:
            additions.append(EmailRecipientIn(lead_id=identity.lead_id, email_address=address))
        except ValueError:
            continue
        known.add(key)
    accepted = 0
    rejected = []
    for offset in range(0, len(additions), 1000):
        result = await add_email_recipients(campaign_id, EmailRecipientsIn(recipients=additions[offset:offset + 1000]), user, db)
        accepted += result["accepted"]
        rejected.extend(result["rejected"])
    return {"accepted": accepted, "rejected": rejected}


@router.post("/{campaign_id}/duplicate")
async def duplicate_email_campaign(campaign_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    source = await get_campaign(db, user, campaign_id)
    await sender_and_mailbox(db, source)
    template = await db.get(MessageTemplate, source.template_id)
    if not template or template.channel != "email" or not template.published or template.archived:
        raise HTTPException(409, "Campaign template is unavailable")
    fields = ("sender_user_id", "mailbox_id", "template_id", "min_delay_seconds", "max_delay_seconds", "timezone", "start_at")
    copy = EmailCampaign(name=f"{source.name} copy"[:160], owner_user_id=user.id,
                         sender_pool_json=[dict(entry) for entry in (source.sender_pool_json or [])],
                         **{field: getattr(source, field) for field in fields})
    db.add(copy)
    await db.flush()
    originals = (await db.scalars(select(EmailCampaignRecipient).where(EmailCampaignRecipient.campaign_id == source.id))).all()
    copied = 0
    for item in originals:
        lead, reason = await eligible_email(db, user, item.lead_id, item.email_address)
        if reason:
            continue
        rendered = rendered_email(template, lead)
        if rendered is None:
            continue
        db.add(EmailCampaignRecipient(campaign_id=copy.id, lead_id=lead.id, email_address=item.email_address,
            rendered_subject=rendered[0], rendered_body=rendered[1],
            template_version=template.version))
        copied += 1
    event(db, user, "duplicated", copy, source_id=source.id, recipients_copied=copied)
    await db.commit()
    return {"id": copy.id, "state": copy.state, "recipients_copied": copied, "recipients_skipped": len(originals) - copied}


@router.delete("/{campaign_id}", status_code=204)
async def delete_email_campaign(campaign_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    row = await get_campaign(db, user, campaign_id, lock=True)
    if row.state != "draft":
        raise HTTPException(409, "Only draft campaigns can be deleted")
    if await db.scalar(select(EmailCampaignRecipient.id).where(EmailCampaignRecipient.campaign_id == row.id, EmailCampaignRecipient.status != "pending").limit(1)):
        raise HTTPException(409, "Campaign contains delivery history")
    event(db, user, "deleted", row)
    await db.execute(delete(EmailCampaignRecipient).where(EmailCampaignRecipient.campaign_id == row.id))
    await db.delete(row)
    await db.commit()


@router.post("/{campaign_id}/state")
async def email_campaign_state(campaign_id: str, data: EmailStateIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    row = await get_campaign(db, user, campaign_id, lock=True)
    transitions = {"start": ({"draft"}, "running"), "resume": ({"paused"}, "running"), "pause": ({"running"}, "paused"),
        "stop": ({"draft", "running", "paused"}, "stopped"), "emergency_stop": ({"draft", "running", "paused"}, "stopped")}
    allowed, target = transitions[data.action]
    if row.state not in allowed:
        raise HTTPException(409, f"Cannot {data.action} campaign from {row.state}")
    if target == "running":
        owner = await refresh_member_authorization(db, row.owner_user_id)
        pool = sender_pool(row)
        if not pool:
            raise HTTPException(422, "Campaign has no eligible sender")
        for entry in pool:
            sender = await refresh_member_authorization(db, entry["sender_user_id"])
            mailbox = await db.get(Mailbox, entry["mailbox_id"])
            if not mailbox or not mailbox.enabled or not is_company_mailbox(mailbox.email_address) or not await mailbox_accessible(db, owner, mailbox) or not await mailbox_accessible(db, sender, mailbox):
                raise HTTPException(403, "Campaign sender pool mailbox is unavailable")
            if not configured(mailbox.smtp_host, mailbox.login_username or mailbox.email_address, mailbox.password_encrypted):
                raise HTTPException(503, "Campaign sender pool mailbox is not configured for sending")
        await require_campaign_recipients(db, row, EmailCampaignRecipient)
    row.state = target
    now = datetime.now(timezone.utc)
    if target == "paused":
        row.paused_at = now
    elif target == "running":
        row.paused_at = None
    else:
        row.stopped_at = now
        await park_uncertain_campaign_jobs(db, row.id, EmailCampaignRecipient)
        await db.execute(update(EmailCampaignRecipient).where(EmailCampaignRecipient.campaign_id == row.id,
            EmailCampaignRecipient.status == "pending").values(status="cancelled", failure_reason="Campaign stopped"))
    event(db, user, data.action, row)
    await db.commit()
    return {"id": row.id, "state": row.state}


@router.post("/{campaign_id}/enqueue-next")
async def enqueue_email_campaign(campaign_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    row = await get_campaign(db, user, campaign_id, lock=True)
    result = await enqueue_next_email_recipient(db, row)
    await db.commit()
    return result


async def accepted_envelope_addresses(db: AsyncSession, campaign_id: str, message_id: str) -> set[str]:
    """Addresses SMTP accepted for this reserved message. Not read from BCC headers."""
    rows = (await db.execute(
        select(EmailCampaignRecipient.email_address)
        .join(OutboundReservation, OutboundReservation.item_id == EmailCampaignRecipient.id)
        .where(
            EmailCampaignRecipient.campaign_id == campaign_id,
            EmailCampaignRecipient.status.in_(("accepted", "sent", "uncertain")),
            OutboundReservation.organization_id == organization_for(db),
            OutboundReservation.scope == "campaign",
            OutboundReservation.parent_id == campaign_id,
            OutboundReservation.channel == "email",
            OutboundReservation.provider_message_id == message_id,
        )
    )).all()
    return {normalize_email(address) for (address,) in rows if address}


@router.post("/{campaign_id}/recipients/{recipient_id}/reconcile")
async def reconcile_email_send(campaign_id: str, recipient_id: str, data: EmailReconciliationIn,
                               user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    campaign = await get_campaign(db, user, campaign_id, lock=True)
    recipient = await db.scalar(select(EmailCampaignRecipient).where(
        EmailCampaignRecipient.id == recipient_id,
        EmailCampaignRecipient.campaign_id == campaign_id).with_for_update())
    if recipient is None or recipient.status not in {"accepted", "uncertain"}:
        raise HTTPException(409, "Recipient is not awaiting reconciliation")
    if recipient.status == "accepted":
        if data.confirmed_status != "sent":
            raise HTTPException(409, "An accepted result requires provider evidence to be marked sent")
        reservation = await db.scalar(select(OutboundReservation).where(
            OutboundReservation.organization_id == organization_for(db),
            OutboundReservation.scope == "campaign",
            OutboundReservation.parent_id == campaign_id,
            OutboundReservation.item_id == recipient_id,
            OutboundReservation.channel == "email",
            OutboundReservation.provider_message_id == recipient.message_id,
            OutboundReservation.state == "recorded"))
    else:
        reservation = await unresolved_outbound_send(db, scope="campaign", parent_id=campaign_id, item_id=recipient_id)
    if reservation is None or reservation.item_id != recipient.id:
        raise HTTPException(409, "Matching send reservation is unavailable")
    # Do not attribute old reservations to the campaign's mutable current sender.
    # The recorded envelope ID is a correlation key, not proof of acceptance.
    sender_id = reservation.sender_user_id or recipient.sender_user_id
    mailbox_id = reservation.sender_mailbox_id or recipient.sender_mailbox_id
    if data.confirmed_status == "sent":
        envelope_id = reservation.provider_message_id
        if not sender_id or not mailbox_id or not envelope_id:
            raise HTTPException(409, "The original sender, mailbox or reserved message ID is missing; outcome remains unknown")
        if data.message_id is not None and data.message_id.strip() != envelope_id:
            raise HTTPException(409, "Provider message ID does not match the reserved message")
        sent_at = await require_provider_sent_evidence(
            db, user, mailbox_id=mailbox_id, message_id=envelope_id,
            recipient_address=recipient.email_address, reserved_at=reservation.created_at,
            envelope_addresses=await accepted_envelope_addresses(db, campaign_id, envelope_id))
        recipient.sender_user_id = sender_id
        recipient.sender_mailbox_id = mailbox_id
        recipient.message_id = envelope_id
        recipient.sent_at = sent_at
        lead = await db.get(Lead, recipient.lead_id)
        if lead:
            await mark_outbound_attempt(db, lead, sender_id, "email", mailbox_id=mailbox_id)
        await record_send(db, channel="email", user_id=sender_id,
            destination=recipient.email_address, lead=lead, mailbox_id=mailbox_id, is_blast=True, moment=sent_at)
    recipient.status = data.confirmed_status
    recipient.failure_reason = None if data.confirmed_status == "sent" else "Failure confirmed by CRM member"
    # Acceptance already recorded the reservation. Confirming Sent-folder evidence
    # must not require a second reserved->recorded transition, and must not send again.
    if reservation.state == "reserved":
        await record_outbound_send(db, key=reservation.operation_key)
    elif reservation.state != "recorded":
        raise HTTPException(409, "Matching send reservation is unavailable")
    event(db, user, "reconciled", campaign, recipient_id=recipient.id, confirmed_status=data.confirmed_status)
    await db.commit()
    return {"id": recipient.id, "status": recipient.status}
