"""One guarded email dispatch per lead; ambiguous SMTP outcomes stay parked."""
from datetime import datetime, timezone
from email.utils import make_msgid
from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from forge_backend.services.mailbox_access import is_company_mailbox, mailbox_accessible
from forge_backend.api.dependencies import refresh_member_authorization, require_lead_access
from forge_backend.core.crypto import decrypt_secret
from forge_backend.core.database import as_utc
from forge_backend.models import ActivityEvent, EmailCampaign, EmailCampaignRecipient, LeadContactIdentity, Mailbox, MessageTemplate
from forge_backend.services.campaign_engine import schedule_next_pending
from forge_backend.services.email_transport import EmailNotTransmitted, EmailPartialDelivery, EmailRecipientsRefused, EmailRejected, EmailTransportError, configured, send_email
from forge_backend.services.lead_identity import campaign_block_reason, mark_email_invalid, mark_outbound_attempt, normalize_email
from forge_backend.services.outbound_reservations import UNCERTAIN_REASON, operation_key, record_outbound_send, reserve_outbound_group, park_uncertain_campaign_jobs


def sender_pool(campaign: EmailCampaign) -> list[dict[str, str]]:
    pool = campaign.sender_pool_json or []
    if not pool:
        return [{"sender_user_id": campaign.sender_user_id, "mailbox_id": campaign.mailbox_id}]
    return [entry for entry in pool if isinstance(entry, dict) and entry.get("sender_user_id") and entry.get("mailbox_id")]


async def enqueue_next_email_recipient(db: AsyncSession, campaign: EmailCampaign, moment: datetime | None = None) -> dict:
    moment = moment or datetime.now(timezone.utc)
    if campaign.state != "running":
        return {"sent": False, "reason": "campaign_not_running"}
    await park_uncertain_campaign_jobs(db, campaign.id, EmailCampaignRecipient)
    if campaign.start_at and as_utc(campaign.start_at) > moment:
        return {"sent": False, "reason": "campaign_not_started"}
    try:
        owner = await refresh_member_authorization(db, campaign.owner_user_id)
        pool = sender_pool(campaign)
        if not pool:
            campaign.state = "paused"
            campaign.paused_at = moment
            return {"sent": False, "reason": "no_eligible_sender"}
        slot = campaign.routing_index % len(pool)
        sender_user_id = pool[slot]["sender_user_id"]
        mailbox_id = pool[slot]["mailbox_id"]
        sender = await refresh_member_authorization(db, sender_user_id)
    except HTTPException:
        campaign.state = "paused"
        campaign.paused_at = moment
        return {"sent": False, "reason": "permission_denied"}
    mailbox = await db.get(Mailbox, mailbox_id)
    if not mailbox or not mailbox.enabled or not is_company_mailbox(mailbox.email_address) or not await mailbox_accessible(db, owner, mailbox) or not await mailbox_accessible(db, sender, mailbox):
        campaign.state = "paused"
        campaign.paused_at = moment
        return {"sent": False, "reason": "mailbox_unavailable"}
    if not configured(mailbox.smtp_host, mailbox.login_username or mailbox.email_address, mailbox.password_encrypted):
        campaign.state = "paused"
        campaign.paused_at = moment
        return {"sent": False, "reason": "mailbox_not_configured"}
    template = await db.get(MessageTemplate, campaign.template_id)
    if not template or template.channel != "email" or not template.published or template.archived:
        campaign.state = "paused"
        campaign.paused_at = moment
        return {"sent": False, "reason": "template_unavailable"}
    recipient = await db.scalar(select(EmailCampaignRecipient).where(
        EmailCampaignRecipient.campaign_id == campaign.id, EmailCampaignRecipient.status == "pending",
        or_(EmailCampaignRecipient.scheduled_for.is_(None), EmailCampaignRecipient.scheduled_for <= moment))
        .order_by(EmailCampaignRecipient.scheduled_for.nullsfirst(), EmailCampaignRecipient.id).with_for_update(skip_locked=True))
    if recipient is None:
        pending = await db.scalar(select(EmailCampaignRecipient.id).where(
            EmailCampaignRecipient.campaign_id == campaign.id, EmailCampaignRecipient.status == "pending").limit(1))
        if not pending:
            campaign.state = "completed"
            campaign.completed_at = moment
        return {"sent": False, "reason": "recipient_not_due" if pending else "no_pending_recipient"}
    # A lead's addresses share a message only when their rendered content
    # matches. Duplicate jobs for an address remain separate intended sends.
    candidates = (await db.scalars(select(EmailCampaignRecipient).where(
        EmailCampaignRecipient.campaign_id == campaign.id,
        EmailCampaignRecipient.lead_id == recipient.lead_id,
        EmailCampaignRecipient.rendered_subject == recipient.rendered_subject,
        EmailCampaignRecipient.rendered_body == recipient.rendered_body,
        EmailCampaignRecipient.template_version == recipient.template_version,
        EmailCampaignRecipient.status == "pending",
        or_(EmailCampaignRecipient.scheduled_for.is_(None), EmailCampaignRecipient.scheduled_for <= moment))
        .order_by(EmailCampaignRecipient.id).with_for_update(skip_locked=True))).all()
    identities = (await db.scalars(select(LeadContactIdentity).where(
        LeadContactIdentity.lead_id == recipient.lead_id, LeadContactIdentity.kind == "email")
        .order_by(LeadContactIdentity.is_primary.desc(), LeadContactIdentity.created_at, LeadContactIdentity.id))).all()
    identity_order = {}
    for index, identity in enumerate(identities):
        address = normalize_email(identity.normalized_value)
        if address:
            identity_order.setdefault(address, index)
    candidates.sort(key=lambda row: (identity_order.get(normalize_email(row.email_address), len(identity_order)), row.id))
    try:
        lead = await require_lead_access(db, owner, recipient.lead_id)
    except HTTPException:
        lead = None
    ready = []
    seen_addresses = set()
    suppressed_count = 0
    for item in candidates:
        address = normalize_email(item.email_address)
        if address in seen_addresses:
            continue
        seen_addresses.add(address)
        if lead is None or address not in identity_order:
            item.status = "skipped"
            item.failure_reason = "Lead or email address is unavailable"
            continue
        block = await campaign_block_reason(db, lead.id, "email", address)
        if block:
            item.status = "skipped"
            item.failure_reason = block[:500]
            suppressed_count += 1
            continue
        ready.append(item)
    planned_message_id = make_msgid(domain=mailbox.email_address.rsplit("@", 1)[-1])
    attempt_keys = {}
    jobs = []
    for item in ready:
        attempt = item.attempt_count + 1
        # The first attempt keeps the historical key. A definite pre-transmission
        # failure records that key, so a later attempt must use a new step.
        step = "" if attempt == 1 else str(attempt)
        key = operation_key("campaign", item.id, "email", step=step)
        attempt_keys[item.id] = key
        jobs.append((key, item.id))
    keys = await reserve_outbound_group(db, jobs=jobs,
        channel="email", scope="campaign", parent_id=campaign.id, sender_user_id=sender.id,
        sender_mailbox_id=mailbox.id, provider_message_id=planned_message_id)
    reserved = []
    for item in ready:
        key = attempt_keys[item.id]
        if key not in keys:
            item.status = "uncertain"
            item.failure_reason = UNCERTAIN_REASON
            item.scheduled_for = None
            continue
        item.attempt_count += 1
        # Preserve the actual planned sender for reconciliation even if the provider times out.
        item.sender_user_id = sender.id
        item.sender_mailbox_id = mailbox.id
        item.message_id = planned_message_id
        reserved.append(item)
    ready = reserved
    if not ready:
        await schedule_next_pending(db, campaign, moment, recipient_model=EmailCampaignRecipient)
        return {"sent": False, "reason": "recipient_suppressed" if suppressed_count else "no_eligible_recipient"}

    def advance_sender() -> None:
        # A finished attempt, including a refusal or an uncertain outcome, uses the next
        # pool mailbox for a later job. The job itself stays parked and is not resent.
        campaign.routing_index += 1

    primary = ready[0]
    bcc = ", ".join(item.email_address for item in ready[1:]) or None
    refused_addresses = set()
    invalid_addresses = set()
    try:
        message_id = await run_in_threadpool(send_email, sender_name=mailbox.display_name,
            sender_address=mailbox.email_address, to=primary.email_address, cc=None, bcc=bcc,
            subject=primary.rendered_subject, body=primary.rendered_body, message_id=planned_message_id,
            smtp_host=mailbox.smtp_host, smtp_port=mailbox.smtp_port, smtp_use_tls=mailbox.smtp_use_tls,
            smtp_username=mailbox.login_username or mailbox.email_address,
            smtp_password=decrypt_secret(mailbox.password_encrypted))
    except EmailPartialDelivery as exc:
        message_id = exc.message_id
        refused_addresses = {address.casefold() for address in exc.refused}
        invalid_addresses = {address.casefold() for address in EmailRecipientsRefused(exc.refused).invalid_addresses()}
    except EmailRecipientsRefused as exc:
        invalid = {address.casefold() for address in exc.invalid_addresses()}
        for item in ready:
            item.status = "failed"
            item.failure_reason = str(exc)[:500]
            item.scheduled_for = None
            if item.email_address.casefold() in invalid:
                await mark_email_invalid(db, item.email_address, "SMTP mailbox not found")
            await record_outbound_send(db, key=attempt_keys[item.id])
        db.add(ActivityEvent(actor_user_id=sender.id, event_type="email_campaign_failed",
            summary="Campaign recipients refused", lead_id=lead.external_id,
            metadata_json={"campaign_id": campaign.id, "recipient_ids": [item.id for item in ready]}))
        advance_sender()
        await schedule_next_pending(db, campaign, moment, recipient_model=EmailCampaignRecipient)
        return {"sent": False, "reason": "recipient_refused", "recipient_id": primary.id}
    except EmailNotTransmitted as exc:
        for item in ready:
            item.status = "pending"
            item.failure_reason = str(exc)[:500]
            item.message_id = None
            item.sent_at = None
            item.accepted_at = None
            await record_outbound_send(db, key=attempt_keys[item.id])
        advance_sender()
        await schedule_next_pending(db, campaign, moment, recipient_model=EmailCampaignRecipient)
        return {"sent": False, "accepted": False, "reason": "not_transmitted", "recipient_id": primary.id}
    except EmailRejected as exc:
        for item in ready:
            item.status = "failed"
            item.failure_reason = str(exc)[:500]
            item.scheduled_for = None
            await record_outbound_send(db, key=attempt_keys[item.id])
        advance_sender()
        await schedule_next_pending(db, campaign, moment, recipient_model=EmailCampaignRecipient)
        return {"sent": False, "reason": "smtp_rejected", "recipient_id": primary.id}
    except EmailTransportError:
        for item in ready:
            item.status = "uncertain"
            item.failure_reason = UNCERTAIN_REASON
            item.scheduled_for = None
        advance_sender()
        await schedule_next_pending(db, campaign, moment, recipient_model=EmailCampaignRecipient)
        return {"sent": False, "reason": "send_outcome_uncertain", "recipient_id": primary.id}
    accepted, failed = [], []
    accepted_at = datetime.now(timezone.utc)
    for item in ready:
        if item.email_address.casefold() in refused_addresses:
            item.status = "failed"
            item.failure_reason = "SMTP refused this recipient"
            item.scheduled_for = None
            if item.email_address.casefold() in invalid_addresses:
                await mark_email_invalid(db, item.email_address, "SMTP mailbox not found")
            await record_outbound_send(db, key=attempt_keys[item.id])
            failed.append(item.id)
            continue
        accepted.append(item.id)
        item.status = "accepted"
        item.accepted_at = accepted_at
        item.sent_at = None
        item.scheduled_for = None
        item.failure_reason = None
        item.sender_user_id = sender.id
        item.sender_mailbox_id = mailbox.id
        await record_outbound_send(db, key=attempt_keys[item.id])
    if accepted:
        await mark_outbound_attempt(db, lead, sender.id, "email", mailbox_id=mailbox.id)
    db.add(ActivityEvent(actor_user_id=sender.id, event_type="email_campaign_accepted" if accepted else "email_campaign_failed",
        summary="Campaign email partially accepted" if failed and accepted else "Mail server accepted campaign email" if accepted else "Campaign recipients refused",
        lead_id=lead.external_id, metadata_json={"campaign_id": campaign.id, "recipient_ids": accepted, "failed_recipient_ids": failed, "message_id": message_id, "mailbox_id": mailbox.id}))
    advance_sender()
    await schedule_next_pending(db, campaign, moment, recipient_model=EmailCampaignRecipient)
    return {"sent": False, "accepted": bool(accepted), "recipient_id": primary.id, "grouped_recipient_ids": accepted,
            "failed_recipient_ids": failed, "message_id": message_id}
