"""Schedule private email without storing messages, recipients or mailbox history in CRM."""
from datetime import datetime, timedelta, timezone
import hmac

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from forge_backend.api.dependencies import refresh_member_authorization, require_lead_access
from forge_backend.core.config import settings
from forge_backend.core.crypto import decrypt_secret
from forge_backend.core.database import get_session_factory, set_request_context
from forge_backend.models import LeadContactIdentity, Mailbox, OrganizationMembership, User
from forge_backend.models.outbound_entities import PrivateScheduleFence
from forge_backend.services.email_transport import EmailPartialDelivery, EmailRejected, EmailTransportError, send_email
from forge_backend.services.lead_identity import campaign_block_reason, normalize_email
from forge_backend.services.mailbox_access import company_mailbox_scope, require_mailbox_connection_allowed
from forge_backend.services.private_mail import append_private_sent
from forge_backend.services.private_schedule_store import get_private_schedule, list_private_schedules, put_private_schedule


async def locked_private_mailbox(db: AsyncSession, user: User, mailbox_id: str) -> Mailbox:
    if getattr(user, "_forge_work_actor_id", None) or not user.active:
        raise HTTPException(404, "Private mailbox not found")
    query = select(Mailbox).where(
        Mailbox.id == mailbox_id, Mailbox.owner_user_id == user.id,
        Mailbox.enabled.is_(True), ~company_mailbox_scope(),
    )
    reference = await db.scalar(query.with_only_columns(Mailbox.email_address))
    if reference is None:
        raise HTTPException(404, "Private mailbox not found")
    await require_mailbox_connection_allowed(db, user, reference)
    mailbox = await db.scalar(query.with_for_update().execution_options(populate_existing=True))
    if mailbox is None:
        raise HTTPException(404, "Private mailbox not found")
    if (not mailbox.imap_host or mailbox.send_only or not mailbox.imap_use_ssl or not mailbox.smtp_host
            or (mailbox.smtp_port != 465 and not mailbox.smtp_use_tls)):
        raise HTTPException(409, "Scheduled private mail needs secure incoming and outgoing mail")
    return mailbox


def _fence_lookup(user: User, mailbox: Mailbox, job_id: str) -> tuple[str, str]:
    org = user._forge_organization_id
    digest = hmac.digest(settings.secret_key.encode(),
        f"private-campaign:{org}:{user.id}:{mailbox.id}:{job_id}".encode(), "sha256").hex()
    return org, digest


async def verify_schedule_fence(db: AsyncSession, mailbox: Mailbox, user: User, record: dict) -> None:
    row = await db.get(PrivateScheduleFence, _fence_lookup(user, mailbox, record["id"]), with_for_update=True)
    if row is None or row.revision != record["revision"]:
        raise HTTPException(409, "Private provider schedule revision does not match; dispatch is paused")


async def save_private_schedule(db: AsyncSession, mailbox: Mailbox, user: User, job_id: str,
                                payload: dict, *, expected_revision: int | None) -> dict:
    org, digest = _fence_lookup(user, mailbox, job_id)
    fence = await db.get(PrivateScheduleFence, (org, digest), with_for_update=True)
    if (fence.revision if fence else None) != expected_revision:
        raise HTTPException(409, "Private provider schedule revision does not match")
    record = await put_private_schedule(mailbox, user, job_id, payload, expected_revision=expected_revision)
    if fence is None:
        db.add(PrivateScheduleFence(organization_id=org, schedule_digest=digest, revision=record["revision"]))
    else:
        fence.revision = record["revision"]
    return record


def scheduled_view(record: dict) -> dict:
    payload = record["payload"]
    groups = payload["groups"]
    next_at = min((group["due"] for group in groups if group["status"] == "pending"), default=None)
    if next_at and payload.get("next_not_before"):
        next_at = max(next_at, payload["next_not_before"])
    return {"id": record["id"], "state": payload["state"], "next_at": next_at,
            "groups": len(groups), "attempted": sum(group["status"] == "attempted" for group in groups),
            "accepted": sum(group["status"] == "accepted" for group in groups),
            "partial": sum(group["status"] == "partial" for group in groups),
            "uncertain": sum(group["status"] == "uncertain" for group in groups),
            "failed": sum(group["status"] == "failed" for group in groups)}


async def _eligible(db: AsyncSession, user: User, group: dict) -> list[str]:
    lead = await require_lead_access(db, user, group["lead_id"])
    if lead is None:
        return []
    identities = set((await db.scalars(select(LeadContactIdentity.normalized_value).where(
        LeadContactIdentity.lead_id == lead.id, LeadContactIdentity.kind == "email",
    ))).all())
    return [address for address in group["addresses"] if address in identities
            and not await campaign_block_reason(db, lead.id, "email", address)]


def _change_group(payload: dict, index: int, status: str, recipient_outcomes: dict | None = None) -> dict:
    groups = [dict(group) for group in payload["groups"]]
    groups[index]["status"] = status
    if recipient_outcomes is not None:
        groups[index]["recipient_outcomes"] = recipient_outcomes
    pending = any(group["status"] == "pending" for group in groups)
    return {**payload, "groups": groups, "state": "scheduled" if pending else "complete"}


async def _dispatch_one(db: AsyncSession, user: User, mailbox: Mailbox) -> None:
    if not mailbox.private_schedule_enabled:
        return
    now = datetime.now(timezone.utc)
    records = await list_private_schedules(mailbox, user)
    if not any(row["payload"]["state"] == "scheduled" for row in records):
        mailbox.private_schedule_enabled = False
        return
    for record in records:
        if record["payload"]["state"] != "scheduled":
            continue
        not_before = record["payload"].get("next_not_before")
        if not_before and datetime.fromisoformat(not_before) > now:
            continue
        try:
            await verify_schedule_fence(db, mailbox, user, record)
        except HTTPException:
            continue
        for index, group in enumerate(record["payload"]["groups"]):
            if group["status"] != "pending" or datetime.fromisoformat(group["due"]) > now:
                continue
            # Publish an attempted revision and commit its opaque fence
            # before SMTP. A crash or a lost response never triggers replay.
            claimed = _change_group(record["payload"], index, "attempted")
            claimed["next_not_before"] = (now + timedelta(seconds=claimed["interval_seconds"])).isoformat()
            claim = await save_private_schedule(db, mailbox, user, record["id"],
                claimed, expected_revision=record["revision"])
            mailbox_id, user_id, job_id = mailbox.id, user.id, record["id"]
            await db.commit()
            user = await refresh_member_authorization(db, user_id)
            mailbox = await locked_private_mailbox(db, user, mailbox_id)
            if not mailbox.private_schedule_enabled:
                return
            current = await get_private_schedule(mailbox, user, job_id)
            if not current or current["revision"] != claim["revision"]:
                return
            await verify_schedule_fence(db, mailbox, user, current)
            payload = current["payload"]
            try:
                recipients = await _eligible(db, user, payload["groups"][index])
            except HTTPException:
                recipients = []
            outcome = "failed"
            recipient_outcomes = {}
            password = decrypt_secret(mailbox.password_encrypted)
            if recipients and password:
                to, *rest = recipients
                bcc = ", ".join(rest) or None

                def sent_copy(message):
                    append_private_sent(mailbox, password, message, bcc)

                try:
                    await run_in_threadpool(send_email, sender_name=mailbox.display_name,
                        sender_address=mailbox.email_address, to=normalize_email(to), cc=None, bcc=bcc,
                        subject=payload["subject"], body=payload["body"], smtp_host=mailbox.smtp_host,
                        smtp_port=mailbox.smtp_port, smtp_use_tls=mailbox.smtp_use_tls,
                        smtp_username=mailbox.login_username or mailbox.email_address,
                        smtp_password=password, sent_copy=sent_copy)
                    outcome = "accepted"
                    recipient_outcomes = {address: "accepted" for address in recipients}
                except EmailRejected:
                    recipient_outcomes = {address: "failed" for address in recipients}
                except EmailPartialDelivery as exc:
                    refused = {address.casefold() for address in exc.refused}
                    recipient_outcomes = {address: "failed" if address.casefold() in refused else "accepted"
                                          for address in recipients}
                    outcome = "partial"
                except (EmailTransportError, ValueError):
                    outcome = "uncertain"
                    recipient_outcomes = {address: "uncertain" for address in recipients}
            completed = _change_group(payload, index, outcome, recipient_outcomes)
            if completed["state"] == "scheduled":
                completed["next_not_before"] = (
                    datetime.now(timezone.utc) + timedelta(seconds=completed["interval_seconds"])
                ).isoformat()
            await save_private_schedule(db, mailbox, user, job_id, completed, expected_revision=current["revision"])
            await db.commit()
            return


async def run_private_campaign_cycle(organization_id: str) -> None:
    """Use each consenting member's own tenant context; never bypass mailbox RLS."""
    factory = get_session_factory()
    async with factory() as db:
        await set_request_context(db, organization_id=organization_id)
        member_ids = (await db.scalars(select(OrganizationMembership.user_id).join(
            User, User.id == OrganizationMembership.user_id,
        ).where(OrganizationMembership.organization_id == organization_id,
                OrganizationMembership.active.is_(True), OrganizationMembership.personal_email_allowed.is_(True),
                User.active.is_(True)).distinct())).all()
    for user_id in member_ids:
        async with factory() as db:
            await set_request_context(db, organization_id=organization_id, user_id=user_id)
            ids = (await db.scalars(select(Mailbox.id).where(Mailbox.owner_user_id == user_id,
                Mailbox.enabled.is_(True), Mailbox.private_schedule_enabled.is_(True),
                ~company_mailbox_scope(), Mailbox.imap_use_ssl.is_(True),
                Mailbox.send_only.is_(False), Mailbox.imap_host != "", Mailbox.smtp_host != "",
            ))).all()
        for mailbox_id in ids:
            # Keep each mailbox in a separate unit of work. A rollback expires
            # ORM objects and must not affect another mailbox's authorization.
            async with factory() as db:
                await set_request_context(db, organization_id=organization_id, user_id=user_id)
                try:
                    actor = await refresh_member_authorization(db, user_id)
                    mailbox = await locked_private_mailbox(db, actor, mailbox_id)
                    await _dispatch_one(db, actor, mailbox)
                    await db.commit()
                except HTTPException:
                    # Expected provider/policy errors stay local to this mailbox.
                    await db.rollback()
