from __future__ import annotations
from forge_backend.services.lead_access import campaign_scope, campaign_recipient_scope, phone_reference_scope, lead_accessible, lead_scope, lead_reference_scope
from forge_backend.services.scanner_intake import is_ocr_recommended
from forge_backend.services.scanner_commit import round_up_revenue, statement_amount

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.services.mailbox_access import activity_mailbox_scope, mailbox_scope, campaign_mailboxes_accessible, company_mailbox_scope, is_company_mailbox
from forge_backend.services.private_mail import read_private_mail
from forge_backend.api.dependencies import current_user
from forge_backend.core.database import db_session
from forge_backend.models import (
    ActivityEvent,
    EmailTracking,
    EmailCampaign,
    EmailCampaignRecipient,
    Lead,
    LeadContactIdentity,
    LeadSheet,
    Mailbox,
    MailFolder,
    MailMessage,
    MessageTemplate,
    Notification,
    PhoneCallLog,
    PhoneMessage,
    ScanCompanyResult,
    ScanDocument,
    ScanJob,
    SmsCampaign,
    SmsCampaignRecipient,
    SmsTemplate,
    User,
)
from forge_backend.services.aurora_lead_history import cached_selected_lead_history, merge_cached_history
from forge_backend.services.campaign_engine import get_phone_devices
from forge_backend.services.inbound_sync import WA_DEVICE_ID
from forge_backend.services.mail_sync import mail_folder_kind, addresses
from forge_backend.services.phone_engine import PhoneEngineError

router = APIRouter(prefix="/api/v1/ui", tags=["web-ui"])


def iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def first_address(value: Any) -> str:
    values = addresses(value)
    return values[0] if values else ""


def contact_values(value: Any) -> list[str]:
    """Scanner V44 stores typed contact objects; old imports may store strings."""
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(raw.strip() for item in value
                              if isinstance(raw := item.get("value") if isinstance(item, dict) else item, str) and raw.strip()))


def attachment_size(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (ValueError, TypeError, OverflowError):
        return 0


def folder_kind(folder: MailFolder | None) -> str:
    return mail_folder_kind(folder, unknown="archive")


def thread_key(message: MailMessage) -> str:
    refs = [str(item).strip() for item in (message.references_json or []) if str(item).strip()]
    if refs:
        return refs[0].lower()
    if message.in_reply_to:
        return message.in_reply_to.strip().lower()
    if message.message_id:
        return message.message_id.strip().lower()
    return message.id


ACTIVITY_KIND_RULES = (
    ("call", ("call",)),
    ("text", ("sms", "text", "whatsapp")),
    ("email", ("mail", "email")),
    ("campaign", ("campaign", "blast")),
    ("lead", ("lead",)),
)


def activity_type(event_type: str) -> str:
    value = event_type.lower()
    return next((kind for kind, tokens in ACTIVITY_KIND_RULES if any(token in value for token in tokens)), "system")


def activity_channel_expression():
    event_type = func.lower(ActivityEvent.event_type)
    inferred = case(*[(or_(*(event_type.contains(token, autoescape=True) for token in tokens)), kind)
                      for kind, tokens in ACTIVITY_KIND_RULES], else_="system")
    return func.lower(func.coalesce(func.nullif(ActivityEvent.metadata_json["channel"].as_string(), ""), inferred))


async def accessible_mailboxes(db: AsyncSession, user: User, *, sendable: bool = False) -> list[Mailbox]:
    query = select(Mailbox).where(Mailbox.enabled.is_(True))
    query = query.where(mailbox_scope(user))
    if sendable:
        query = query.where(company_mailbox_scope(), Mailbox.smtp_host != "", Mailbox.password_encrypted != "")
    return list((await db.scalars(query.order_by(Mailbox.display_name))).all())


class LeadNoteIn(BaseModel):
    note: str = Field(default="", max_length=100_000)
    expected_revision: int | None = Field(default=None, ge=1)


@router.put("/leads/{external_id}/note", status_code=204)
async def replace_lead_note(
    external_id: str,
    data: LeadNoteIn,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(db_session),
):
    lead = await db.scalar(select(Lead).where(Lead.external_id == external_id)
                           .with_for_update().execution_options(populate_existing=True))
    if not lead or (not await lead_accessible(db, user, lead)):
        raise HTTPException(404, "Lead not found")
    if lead.notes == data.note:
        return None
    if data.expected_revision is not None and lead.revision != data.expected_revision:
        raise HTTPException(409, "Lead changed. Refresh before replacing notes.")
    lead.notes = data.note
    lead.last_activity_type = "note_updated"
    lead.last_activity_at = datetime.now(timezone.utc)
    lead.revision = max(1, int(lead.revision or 0) + 1)
    db.add(ActivityEvent(
        actor_user_id=user.id,
        event_type="lead_note_updated",
        summary="Updated lead notes",
        lead_id=lead.external_id,
        metadata_json={"lead_id": lead.id},
    ))
    await db.commit()
    return None


@router.get("/leads/{external_id}/messages")
async def lead_messages(
    external_id: str,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(db_session),
    selected_phone_id: Annotated[str | None, Query(min_length=1, max_length=512)] = None,
):
    lead = await db.scalar(select(Lead).where(Lead.external_id == external_id))
    if not lead or (not await lead_accessible(db, user, lead)):
        raise HTTPException(404, "Lead not found")
    rows = list((await db.scalars(
        select(PhoneMessage)
        .where(PhoneMessage.lead_id == lead.id)
        .order_by(func.coalesce(PhoneMessage.occurred_at, PhoneMessage.imported_at).desc(), PhoneMessage.id.desc())
        .limit(500)
    )).all())
    persisted = [{
        "id": row.id,
        "leadId": lead.external_id,
        "direction": row.direction,
        "phone": row.phone_number,
        "channel": "whatsapp" if row.device_id == WA_DEVICE_ID else "sms",
        "body": row.body,
        "createdAt": iso(row.occurred_at or row.imported_at),
        "status": row.folder,
    } for row in rows]
    cached = await cached_selected_lead_history(db, user, lead, selected_phone_id, "messages", rows)
    return merge_cached_history(persisted, cached, "createdAt")


@router.get("/leads/{external_id}/calls")
async def lead_calls(
    external_id: str,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(db_session),
    selected_phone_id: Annotated[str | None, Query(min_length=1, max_length=512)] = None,
):
    lead = await db.scalar(select(Lead).where(Lead.external_id == external_id))
    if not lead or (not await lead_accessible(db, user, lead)):
        raise HTTPException(404, "Lead not found")
    rows = list((await db.scalars(
        select(PhoneCallLog)
        .where(PhoneCallLog.lead_id == lead.id)
        .order_by(func.coalesce(PhoneCallLog.occurred_at, PhoneCallLog.imported_at).desc(), PhoneCallLog.id.desc())
        .limit(500)
    )).all())
    persisted = [{
        "id": row.id,
        "leadId": lead.external_id,
        "direction": row.direction,
        "phone": row.phone_number,
        "startedAt": iso(row.occurred_at or row.imported_at),
        "status": row.remote_name or row.direction,
    } for row in rows]
    cached = await cached_selected_lead_history(db, user, lead, selected_phone_id, "calls", rows)
    return merge_cached_history(persisted, cached, "startedAt")


@router.get("/email/accounts")
async def email_accounts(user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    rows = await accessible_mailboxes(db, user)
    return [{"id": row.id, "email": row.email_address, "name": row.display_name, "provider": row.provider_label, "sync_state": row.sync_state, "company": is_company_mailbox(row.email_address)} for row in rows]


@router.get("/email/templates")
async def email_templates(_: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    rows = list((await db.scalars(
        select(MessageTemplate)
        .where(MessageTemplate.channel == "email", MessageTemplate.archived.is_(False))
        .order_by(MessageTemplate.name)
    )).all())
    return [{"id": row.id, "name": row.name, "subject": row.subject, "body": row.body} for row in rows]


@router.get("/email/threads")
async def email_threads(user: User = Depends(current_user), db: AsyncSession = Depends(db_session), mailbox_id: str | None = None,
                        page: Annotated[int, Query(ge=0)] = 0):
    mailboxes = await accessible_mailboxes(db, user)
    readable = [row for row in mailboxes if row.id == mailbox_id] if mailbox_id else [row for row in mailboxes if is_company_mailbox(row.email_address)]
    if mailbox_id and not readable:
        raise HTTPException(404, "Mailbox not found")
    if not readable:
        return []
    mailbox_map = {row.id: row for row in readable}
    mailbox_ids = [row.id for row in readable if is_company_mailbox(row.email_address)]
    folders = list((await db.scalars(select(MailFolder).where(MailFolder.mailbox_id.in_(mailbox_ids)))).all())
    folder_map = {row.id: row for row in folders}
    rows = list((await db.scalars(
        select(MailMessage)
        .where(MailMessage.mailbox_id.in_(mailbox_ids), lead_reference_scope(user, MailMessage.lead_id))
        .order_by(func.coalesce(MailMessage.received_at, MailMessage.sent_at, MailMessage.imported_at).desc(), MailMessage.id.desc())
        .offset(page * 2000).limit(2000)
    )).all())
    tracking_ids = [row.message_id for row in rows if row.message_id]
    tracking_rows = list((await db.scalars(select(EmailTracking).where(EmailTracking.message_id.in_(tracking_ids)))).all()) if tracking_ids else []
    tracking_by_message: dict[str, list[EmailTracking]] = defaultdict(list)
    for track in tracking_rows:
        if track.message_id:
            tracking_by_message[track.message_id].append(track)

    for mailbox in readable:
        if not is_company_mailbox(mailbox.email_address):
            remote_folders, remote_messages = await read_private_mail(mailbox, user, page=page)
            folder_map.update({row.id: row for row in remote_folders})
            rows.extend(sorted(remote_messages, key=lambda row: row.received_at or row.imported_at, reverse=True))

    grouped: dict[tuple[str, str], list[MailMessage]] = defaultdict(list)
    for row in reversed(rows):
        grouped[(row.mailbox_id, thread_key(row))].append(row)

    result = []
    for (mailbox_id, key), messages in grouped.items():
        mailbox = mailbox_map[mailbox_id]
        ui_messages = []
        for message in messages:
            sender = first_address(message.sender_json)
            folder = folder_kind(folder_map.get(message.folder_id))
            outbound = sender.lower() == mailbox.email_address.lower() or folder == "sent"
            recipients = message.recipients_json or {}
            to = addresses(recipients.get("to")) if isinstance(recipients, dict) else addresses(recipients)
            cc = addresses(recipients.get("cc")) if isinstance(recipients, dict) else []
            bcc = addresses(recipients.get("bcc")) if isinstance(recipients, dict) else []
            peer = first_address(message.recipients_json) if outbound else first_address(message.sender_json)
            flags = {str(flag).lower() for flag in (message.flags_json or [])}
            opens: list[str] = []
            for track in tracking_by_message.get(message.message_id or "", []):
                if not outbound or not message.lead_id or track.lead_id != message.lead_id or track.recipient_email.lower() not in {addr.lower() for addr in to + cc + bcc}:
                    continue
                for value in (track.first_opened_at, track.last_opened_at):
                    rendered = iso(value)
                    if rendered and rendered not in opens:
                        opens.append(rendered)
            attachments = []
            for index, item in enumerate(message.attachments_json or []):
                if isinstance(item, dict):
                    attachments.append({
                        "id": str(item.get("id") or f"{message.id}-{index}"),
                        "name": str(item.get("name") or item.get("filename") or "Attachment"),
                        "size": attachment_size(item.get("size") or item.get("size_bytes")),
                        "type": str(item.get("type") or item.get("mime_type") or "application/octet-stream"),
                    })
            ui_messages.append({
                "id": message.id,
                "outbound": outbound,
                "peer": peer,
                "folder": folder,
                "from": sender,
                "fromName": str(message.sender_json.get("name") or "") if isinstance(message.sender_json, dict) else "",
                "to": to, "cc": cc, "bcc": bcc,
                "starred": "\\flagged" in flags or "flagged" in flags,
                "subject": message.subject or "(no subject)",
                "body": message.body_text or "",
                "sentAt": iso(message.sent_at or message.received_at or message.imported_at),
                "unread": not outbound and "\\seen" not in flags and "seen" not in flags,
                "draft": folder == "drafts",
                "savedAt": message.imported_at.isoformat() if (message.remote_uid or "").startswith("local-draft-") and message.imported_at else None,
                "attachments": attachments,
                "openedAt": opens,
            })
        latest = messages[-1]
        result.append({
            "id": f"{mailbox_id}:{key}",
            "accountId": mailbox_id,
            "folder": folder_kind(folder_map.get(latest.folder_id)),
            "messages": ui_messages,
        })
    result.sort(key=lambda item: item["messages"][-1]["sentAt"] or "", reverse=True)
    return result


@router.get("/campaigns")
async def campaigns(user: User = Depends(current_user), db: AsyncSession = Depends(db_session), limit: int = Query(100, ge=1, le=200)):
    query = select(SmsCampaign).where(campaign_scope(user, SmsCampaign.id, SmsCampaignRecipient, summary=True)).order_by(SmsCampaign.created_at.desc(), SmsCampaign.id.desc()).limit(limit)
    rows = list((await db.scalars(query)).all())
    # One grouped query, instead of loading every recipient for every campaign.
    recipient = SmsCampaignRecipient
    counts = (await db.execute(select(
        recipient.campaign_id,
        func.count(recipient.id),
        func.count(recipient.id).filter(recipient.status.in_(["sent", "delivered", "completed"])),
        func.count(recipient.id).filter(recipient.status == "accepted"),
        func.count(recipient.id).filter(recipient.status.in_(["delivered", "completed"])),
        func.count(recipient.id).filter(recipient.status == "failed"),
        func.count(recipient.id).filter(recipient.status == "uncertain"),
    ).where(recipient.campaign_id.in_([row.id for row in rows]), campaign_recipient_scope(user, recipient)).group_by(recipient.campaign_id))).all()
    by_campaign = {campaign_id: (total, sent, accepted, delivered, failed, uncertain) for campaign_id, total, sent, accepted, delivered, failed, uncertain in counts}
    result = []
    for row in rows:
        total, sent, accepted, delivered, failed, uncertain = by_campaign.get(row.id, (0, 0, 0, 0, 0, 0))
        result.append({
            "id": row.id,
            "name": row.name,
            "channel": row.channel if row.channel in {"sms", "whatsapp"} else "sms",
            "status": row.state if row.state in {"draft", "scheduled", "running", "paused", "completed", "stopped"} else "draft",
            "sourceChannel": row.channel,
            "sourceStatus": row.state,
            "ownerUserId": row.owner_user_id,
            "senderUserId": row.sender_user_id or row.owner_user_id,
            "templateId": row.template_id,
            "routingMode": row.routing_mode,
            "fixedDeviceId": row.fixed_device_id,
            "phonePool": row.phone_pool_json,
            "audienceCount": total,
            "sentCount": sent,
            "acceptedCount": accepted,
            "deliveredCount": delivered,
            "failedCount": failed,
            "uncertainCount": uncertain,
            "startAt": iso(row.start_at), "timezone": row.timezone, "min_delay_seconds": row.min_delay_seconds, "max_delay_seconds": row.max_delay_seconds,
            "engagementCount": 0,  # legacy response field; not a measured engagement metric
            "createdAt": iso(row.created_at),
        })
    email_query = select(EmailCampaign).where(campaign_scope(user, EmailCampaign.id, EmailCampaignRecipient, summary=True)).order_by(EmailCampaign.created_at.desc(), EmailCampaign.id.desc()).limit(limit)
    email_rows = list((await db.scalars(email_query)).all())
    email_rows = [row for row in email_rows if await campaign_mailboxes_accessible(db, user, row)]
    if email_rows:
        email_recipient = EmailCampaignRecipient
        email_counts = (await db.execute(select(email_recipient.campaign_id,
            func.count(email_recipient.id),
            func.count(email_recipient.id).filter(email_recipient.status == "sent"),
            func.count(email_recipient.id).filter(email_recipient.status == "accepted"),
            func.count(email_recipient.id).filter(email_recipient.status == "failed"),
            func.count(email_recipient.id).filter(email_recipient.status == "uncertain")
        ).where(email_recipient.campaign_id.in_([row.id for row in email_rows]), campaign_recipient_scope(user, email_recipient)).group_by(email_recipient.campaign_id))).all()
        by_email = {campaign_id: (total, sent, accepted, failed, uncertain)
                    for campaign_id, total, sent, accepted, failed, uncertain in email_counts}
        for row in email_rows:
            total, sent, accepted, failed, uncertain = by_email.get(row.id, (0, 0, 0, 0, 0))
            result.append({"id": row.id, "name": row.name, "channel": "email", "status": row.state,
                "sourceChannel": "email", "sourceStatus": row.state,
                "ownerUserId": row.owner_user_id, "senderUserId": row.sender_user_id,
                "templateId": row.template_id, "audienceCount": total, "sentCount": sent,
                "acceptedCount": accepted, "deliveredCount": 0, "failedCount": failed, "uncertainCount": uncertain,
                "startAt": iso(row.start_at), "timezone": row.timezone, "min_delay_seconds": row.min_delay_seconds, "max_delay_seconds": row.max_delay_seconds, "engagementCount": 0, "createdAt": iso(row.created_at)})
    return sorted(result, key=lambda item: item["createdAt"] or "", reverse=True)[:limit]


@router.get("/campaigns/audiences")
async def campaign_audiences(user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    query = select(Lead.sheet_name, func.count(Lead.id)).group_by(Lead.sheet_name).order_by(Lead.sheet_name)
    query = query.where(lead_scope(user))
    rows = (await db.execute(query)).all()
    return [{"id": name or "Lead Sheet", "name": name or "Lead Sheet", "count": int(count)} for name, count in rows]


@router.get("/campaigns/senders")
async def campaign_senders(user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    result = [
        {"id": row.id, "label": row.email_address, "channel": "email"}
        for row in await accessible_mailboxes(db, user, sendable=True)
    ]
    try:
        for item in await get_phone_devices():
            if item.get("connected"):
                result.append({"id": str(item.get("id") or ""), "label": str(item.get("name") or item.get("id") or "Phone"), "channel": "sms"})
    except PhoneEngineError:
        pass
    return result


@router.get("/campaigns/templates")
async def campaign_templates(_: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    rows = list((await db.scalars(
        select(MessageTemplate).where(MessageTemplate.archived.is_(False)).order_by(MessageTemplate.channel, MessageTemplate.name)
    )).all())
    return [{
        "id": row.id,
        "name": row.name,
        "channel": row.channel if row.channel in {"email", "sms"} else "sms",
        "subject": row.subject or None,
        "body": row.body,
    } for row in rows if row.channel in {"email", "sms"}]


@router.get("/campaigns/usable-templates")
async def usable_campaign_templates(_: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    rows = (await db.scalars(select(SmsTemplate).where(SmsTemplate.active.is_(True)).order_by(SmsTemplate.name))).all()
    return [{"id": row.id, "name": row.name, "body": row.body, "version": row.version} for row in rows]


@router.get("/campaigns/usable-email-templates")
async def usable_email_campaign_templates(_: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    rows = (await db.scalars(select(MessageTemplate).where(MessageTemplate.channel == "email",
        MessageTemplate.published.is_(True), MessageTemplate.archived.is_(False))
        .order_by(MessageTemplate.name))).all()
    return [{"id": row.id, "name": row.name, "subject": row.subject,
        "body": row.body, "version": row.version} for row in rows]


@router.get("/campaigns/events")
async def campaign_events(user: User = Depends(current_user), db: AsyncSession = Depends(db_session), limit: int = Query(500, ge=1, le=2000)):
    query = select(SmsCampaignRecipient, SmsCampaign).join(SmsCampaign, SmsCampaign.id == SmsCampaignRecipient.campaign_id).where(campaign_recipient_scope(user, SmsCampaignRecipient))
    activity_at = func.coalesce(SmsCampaignRecipient.sent_at, SmsCampaignRecipient.accepted_at, SmsCampaignRecipient.scheduled_for, SmsCampaign.created_at)
    rows = (await db.execute(query.order_by(activity_at.desc(), SmsCampaignRecipient.id.desc()).limit(limit))).all()
    result = [{
        "id": row.id,
        "campaignId": row.campaign_id,
        "recipient": row.phone_number,
        "sender": row.device_id or "",
        "channel": campaign.channel if campaign.channel in {"sms", "whatsapp"} else "sms",
        "sourceChannel": campaign.channel,
        "status": row.status,
        "failureReason": row.failure_reason,
        "occurredAt": iso(row.sent_at or row.accepted_at or row.scheduled_for or campaign.created_at),
        "acceptedAt": iso(row.accepted_at),
        "sentAt": iso(row.sent_at) if row.status in {"sent", "delivered", "completed"} else None,
        "scheduledFor": iso(row.scheduled_for),
    } for row, campaign in rows]
    email_query = select(EmailCampaignRecipient, EmailCampaign).join(EmailCampaign,
        EmailCampaign.id == EmailCampaignRecipient.campaign_id).where(campaign_recipient_scope(user, EmailCampaignRecipient))
    email_at = func.coalesce(EmailCampaignRecipient.sent_at, EmailCampaignRecipient.accepted_at,
        EmailCampaignRecipient.scheduled_for, EmailCampaign.created_at)
    email_rows = (await db.execute(email_query.order_by(email_at.desc(),
        EmailCampaignRecipient.id.desc()).limit(limit))).all()
    email_rows = [(row, campaign) for row, campaign in email_rows if await campaign_mailboxes_accessible(db, user, campaign)]
    result.extend({"id": row.id, "campaignId": row.campaign_id, "recipient": row.email_address,
        "sender": campaign.sender_user_id, "channel": "email", "sourceChannel": "email",
        "status": row.status, "failureReason": row.failure_reason,
        "occurredAt": iso(row.sent_at or row.accepted_at or row.scheduled_for or campaign.created_at),
        "acceptedAt": iso(row.accepted_at), "sentAt": iso(row.sent_at) if row.status == "sent" else None,
        "scheduledFor": iso(row.scheduled_for)} for row, campaign in email_rows)
    return sorted(result, key=lambda item: item["occurredAt"] or "", reverse=True)[:limit]


def scanner_status(value: str) -> str:
    return {
        "created": "queued",
        "running": "parsing",
        "ocr_running": "parsing",
        "paused": "paused",
        "staged": "ready",
        "committed": "ready",
        "needs_review": "needs-parser",
        "stopped": "stopped",
        "failed": "failed",
    }.get(value, "queued")


def scanner_approval(value: object) -> float | None:
    normalized = round_up_revenue(value)
    return normalized + 150000 if normalized is not None and normalized > 0 else None


def scanner_record(company: ScanCompanyResult, *, v44: bool = False) -> dict:
    staged = dict(company.staged_data_json or {})
    contacts = list(company.contacts_json or [])
    phones: list[str] = []
    emails: list[str] = []
    for contact in contacts:
        if not isinstance(contact, dict):
            continue
        phones.extend(contact_values(contact.get("phones")))
        emails.extend(contact_values(contact.get("emails")))
    return {
        "id": company.id,
        "company": company.company_name or str(staged.get("company") or ""),
        "dba": company.dba or None,
        "owner": staged.get("owner") or None,
        "revenue": staged.get("revenue_amount"),
        "approval": scanner_approval(staged.get("revenue_amount")),
        "applicationAddress": staged.get("application_address") or (staged.get("address") if v44 else None),
        "statements": company.statements_json or [],
        "phones": list(dict.fromkeys(phones)),
        "emails": list(dict.fromkeys(emails)),
        "appDate": staged.get("app_date") or None,
        "businessAddress": staged.get("address") or None,
        "bank": staged.get("bank_name") or None,
        "account": None,
        "mca": staged.get("mca") or [],
        "dailyCashFlow": staged.get("daily_cash_flow"),
        "status": "accepted" if company.committed else ("issue" if company.needs_review else "ready"),
        "issue": "; ".join(str(item) for item in (company.review_reasons_json or [])) or None,
    }


@router.get("/scanner/jobs")
async def scanner_jobs(user: User = Depends(current_user), db: AsyncSession = Depends(db_session), limit: int = Query(50, ge=1, le=200)):
    query = select(ScanJob).order_by(ScanJob.created_at.desc()).limit(limit)
    from forge_backend.services.scanner_authorization import scanner_job_scope
    query = query.where(scanner_job_scope(user))
    jobs = list((await db.scalars(query)).all())
    result = []
    for job in jobs:
        documents = list((await db.scalars(select(ScanDocument).where(ScanDocument.scan_job_id == job.id).order_by(ScanDocument.created_at))).all())
        companies = list((await db.scalars(select(ScanCompanyResult).where(ScanCompanyResult.scan_job_id == job.id).order_by(ScanCompanyResult.created_at))).all())
        filename = documents[0].original_filename if documents else "Scanner job"
        if len(documents) > 1:
            filename = f"{filename} + {len(documents) - 1} more"
        audit = [{
            "id": item.id,
            "document": item.original_filename,
            "company": item.company_key or None,
            "type": item.document_type,
            "text": item.extraction_status,
            "ocr": item.ocr_status,
            "pages": item.page_count,
            "extraction": item.association_status,
            "details": "; ".join(str(value) for value in (item.warnings_json or [])) or None,
        } for item in documents]
        completed = len([item for item in documents if item.extraction_status not in {"pending", "running"}])
        progress = round((completed / len(documents)) * 100) if documents else (100 if job.status in {"staged", "committed", "needs_review"} else 0)
        minimum_revenue = float((job.settings_json or {}).get("minimum_revenue") or 0)
        visible_companies = [item for item in companies if minimum_revenue <= 0 or
                             ((amount := statement_amount((item.staged_data_json or {}).get("revenue_amount"))) is not None and amount >= minimum_revenue)]
        result.append({
            "id": job.id,
            "filename": filename,
            "size": sum(int(item.size_bytes or 0) for item in documents),
            "type": "application/pdf",
            "status": scanner_status(job.status),
            "sourceStatus": job.status,
            "records": [scanner_record(item, v44=bool((job.settings_json or {}).get("scanner_engine"))) for item in visible_companies],
            "error": job.error_text or None,
            "progress": progress,
            "filesTotal": len(documents) or job.total_files,
            "filesProcessed": completed,
            "ocrProgress": (job.settings_json or {}).get("ocr_pass") if job.status in {"running", "paused"} else None,
            "ocrRecommendedCount": sum(is_ocr_recommended(item.ocr_status) for item in documents),
            "createdAt": iso(job.created_at),
            "startedAt": iso(job.started_at),
            "completedAt": iso(job.completed_at),
            "committedAt": iso(job.committed_at),
            "totalRecords": len(companies),
            "displayMinimumRevenue": minimum_revenue,
            "audit": audit,
        })
    return result


@router.get("/activity")
async def activity(
    user: User = Depends(current_user), db: AsyncSession = Depends(db_session),
    limit: int = Query(500, ge=1, le=1000),
    offset: Annotated[int, Query(ge=0)] = 0,
    q: Annotated[str | None, Query(max_length=120)] = None,
    start: datetime | None = None, end: datetime | None = None,
    channel: Annotated[str | None, Query(max_length=40)] = None,
    action: Annotated[str | None, Query(max_length=80)] = None,
    actor: Annotated[str | None, Query(max_length=120)] = None,
):
    query = select(ActivityEvent, User).join(User, User.id == ActivityEvent.actor_user_id)
    query = query.where(lead_reference_scope(user, ActivityEvent.lead_id), activity_mailbox_scope(user))
    if actor and actor.strip():
        query = query.where(User.display_name.icontains(actor.strip(), autoescape=True))
    if any(value is not None and value.utcoffset() is None for value in (start, end)):
        raise HTTPException(422, "Activity dates must include a time zone")
    if start is not None and end is not None and start >= end:
        raise HTTPException(422, "Activity start must precede end")
    if start is not None:
        query = query.where(ActivityEvent.occurred_at >= start)
    if end is not None:
        query = query.where(ActivityEvent.occurred_at < end)
    if q and q.strip():
        term = q.strip()
        query = query.where(or_(ActivityEvent.summary.icontains(term, autoescape=True),
                                ActivityEvent.event_type.icontains(term, autoescape=True),
                                User.display_name.icontains(term, autoescape=True),
                                activity_channel_expression().icontains(term, autoescape=True)))
    if channel and channel.strip():
        query = query.where(activity_channel_expression() == channel.strip().lower())
    if action and action.strip():
        query = query.where(ActivityEvent.event_type.icontains(action.strip(), autoescape=True))
    rows = (await db.execute(query.order_by(ActivityEvent.occurred_at.desc(), ActivityEvent.id.desc())
                             .offset(offset).limit(limit))).all()
    result = []
    for event, actor in rows:
        metadata = event.metadata_json or {}
        event_kind = activity_type(event.event_type)
        result.append({
            "id": event.id,
            "occurredAt": iso(event.occurred_at),
            "type": event_kind,
            "channel": str(metadata.get("channel") or event_kind),
            "summary": event.summary,
            "detail": event.event_type.replace("_", " "),
            "actor": actor.display_name,
            "contact": str(metadata.get("contact") or metadata.get("recipient") or ""),
            "status": str(metadata.get("status") or ""),
            "entityId": event.lead_id or str(metadata.get("entity_id") or ""),
        })
    return result


@router.get("/notifications")
async def notifications(user: User = Depends(current_user), db: AsyncSession = Depends(db_session), limit: int = Query(100, ge=1, le=200)):
    rows = list((await db.scalars(
        select(Notification).where(Notification.user_id == user.id).order_by(Notification.created_at.desc()).limit(limit)
    )).all())
    return [{
        "id": row.id,
        "title": row.title,
        "body": row.body or None,
        "createdAt": iso(row.created_at),
        "readAt": iso(row.read_at),
        "href": (row.metadata_json or {}).get("href"),
    } for row in rows]
