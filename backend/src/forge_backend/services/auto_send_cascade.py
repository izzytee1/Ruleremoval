"""Per-lead multi-channel auto-send cascade (CRM 10 roadmap item).

Manual-trigger only — nothing here ever starts a cascade on its own. Once
triggered, `advance_cascade()` is a single state-machine step (same shape as
campaign_engine.enqueue_next_recipient): call the current phone until one
answers, then text every mobile, then WhatsApp only numbers a real Baileys
lookup confirms are on WhatsApp, then email the primary address with every
other address BCC'd. Every channel is a real send through the same engines
the rest of the backend already uses (phone_engine/wa_engine/email_transport)
— nothing here is simulated.

Explicitly NOT built, and not faked either: automated voicemail-drop. The
phone engine has no capability to detect an answering machine or inject a
pre-recorded message — "voicemail" is a disposition a human sets after
listening to the call themselves. A call that ends up there is treated the
same as a plain no-answer: skip to the next number.
"""
from __future__ import annotations

from forge_backend.services.lead_access import lead_accessible, lead_scope
import asyncio
from datetime import datetime, timedelta, timezone
from email.utils import make_msgid

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.api.dependencies import refresh_member_authorization
from forge_backend.core.database import as_utc
from forge_backend.models import (
    CallSession,
    Lead,
    LeadContactIdentity,
    Mailbox,
    OutboundReservation,
    PhoneClassification,
    User,
)
from forge_backend.models.cascade_entities import CascadeAttempt, CascadeRun, CascadeUserSettings, LeadCascadeSettings, SenderIdentity
from forge_backend.services.email_transport import EmailPartialDelivery, EmailRejected, EmailTransportError, send_email
from forge_backend.services.lead_identity import campaign_block_reason, mark_outbound_attempt, normalize_phone
from forge_backend.services.phone_engine import PhoneEngineError, PhoneRouteUnavailable, phone_request, require_phone_acknowledgment
from forge_backend.services.outbound_reservations import UNCERTAIN_REASON, operation_key, organization_for, reserve_outbound_group, reserve_outbound_send, record_outbound_send, unresolved_outbound_send
from forge_backend.services.sending_policy import record_sms_acceptance, record_whatsapp_acceptance, record_call_request, expire_call_request, CALL_REQUEST_TIMEOUT, observe_crm_call
from forge_backend.services.wa_engine import WaEngineError, wa_request

__all__ = [
    "CascadeError",
    "get_or_create_user_settings",
    "update_user_settings",
    "get_or_create_lead_settings",
    "update_lead_settings",
    "mobile_numbers_for_lead",
    "is_whatsapp_linked",
    "start_cascade",
    "advance_cascade",
    "cascade_state",
]

# How long a placed call is allowed to sit without a disposition before the
# cascade treats it as unanswered and moves on. Never auto-hangs-up the call
# itself — the shared phone can only carry one call at a time, so the
# cascade simply will not place another until this one's CallSession shows
# state == "ended".
NO_LIVE_ANSWER_DISPOSITIONS = {"no_answer", "voicemail", "bad_number", "callback"}
CHANNEL_STATES = (("calling", "call_enabled"), ("texting", "sms_enabled"),
                  ("whatsapp", "whatsapp_enabled"), ("emailing", "email_enabled"))


class CascadeError(RuntimeError):
    pass


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def get_or_create_user_settings(db: AsyncSession, user_id: str) -> CascadeUserSettings:
    row = await db.get(CascadeUserSettings, user_id)
    if row is None:
        row = CascadeUserSettings(user_id=user_id)
        db.add(row)
        await db.flush()
    return row


async def update_user_settings(db: AsyncSession, user_id: str, **changes) -> CascadeUserSettings:
    row = await get_or_create_user_settings(db, user_id)
    for key, value in changes.items():
        setattr(row, key, value)
    await db.commit()
    return row


async def get_or_create_lead_settings(db: AsyncSession, lead: Lead) -> LeadCascadeSettings:
    row = await db.get(LeadCascadeSettings, lead.id)
    if row is None:
        defaults = await get_or_create_user_settings(db, lead.owner_user_id) if lead.owner_user_id else None
        row = LeadCascadeSettings(
            lead_id=lead.id,
            call_enabled=defaults.default_call_enabled if defaults else True,
            sms_enabled=defaults.default_sms_enabled if defaults else True,
            whatsapp_enabled=defaults.default_whatsapp_enabled if defaults else True,
            email_enabled=defaults.default_email_enabled if defaults else True,
        )
        db.add(row)
        await db.flush()
    return row


async def update_lead_settings(db: AsyncSession, lead_id: str, **changes) -> LeadCascadeSettings:
    row = await db.get(LeadCascadeSettings, lead_id)
    if row is None:
        raise CascadeError("Lead cascade settings not found")
    for key, value in changes.items():
        setattr(row, key, value)
    await db.commit()
    return row


async def mobile_numbers_for_lead(db: AsyncSession, lead_id: str) -> list[str]:
    identities = (await db.scalars(
        select(LeadContactIdentity)
        .where(LeadContactIdentity.lead_id == lead_id, LeadContactIdentity.kind == "phone", LeadContactIdentity.invalid.is_(False))
        .order_by(LeadContactIdentity.created_at)
    )).all()
    numbers = [identity.normalized_value for identity in identities]
    if not numbers:
        return []
    classifications = (await db.scalars(select(PhoneClassification).where(PhoneClassification.phone_number.in_(numbers)))).all()
    # PhoneClassification.do_not_engage is a separate, per-number flag Owner
    # sets deliberately (PUT /phones/classification) -- distinct from the
    # lead-level Lead.do_not_engage/unsubscribed gates start_cascade's own
    # comment refers to, which the user had removed. This one stays: it is
    # the one remaining way to keep a specific bad number (wrong number, a
    # complaint) out of a cascade, and dropping it would silently start
    # calling/texting/WhatsApp-ing a number Owner explicitly excluded.
    mobile = {row.phone_number for row in classifications if row.classification == "mobile" and not row.do_not_engage}
    # A number nobody has classified yet is not excluded outright — dropping
    # every never-classified number would make the cascade do nothing at all
    # for most leads, since classification is opt-in elsewhere in the app.
    unclassified = {row.phone_number for row in classifications}
    return [number for number in numbers if number in mobile or number not in unclassified]


async def is_whatsapp_linked(number: str, *, user_id: str) -> bool:
    """A real Baileys `onWhatsApp` lookup — never assumed. Any failure (wa
    engine offline, not linked in, real error) means "not confirmed", so the
    cascade skips that number rather than guessing it will work."""
    try:
        result = await wa_request("GET", f"/check/{number.lstrip('+')}", user_id=user_id)
    except WaEngineError:
        return False
    return bool(result.get("exists"))


def _sender_id(run: CascadeRun) -> str:
    """Whose accounts a cascade step goes out on: the rep Owner is acting for, else whoever started it."""
    return run.acting_for_user_id or run.triggered_by_user_id


async def authorize_cascade(db: AsyncSession, lead: Lead, actor_id: str, sender_id: str, *, channel: str | None = None) -> User:
    """Resolve live tenant permissions for the requester and actual sender."""
    try:
        lead = await db.get(Lead, lead.id, populate_existing=True)
        if lead is None:
            raise HTTPException(404, "Lead not found")
        actor = await refresh_member_authorization(db, actor_id)
        if sender_id != actor_id and actor.role != "owner":
            raise HTTPException(403, "Only owner can act for another representative")
        if not await lead_accessible(db, actor, lead):
            raise HTTPException(403, "This lead belongs to another rep")
        sender = actor if sender_id == actor_id else await refresh_member_authorization(db, sender_id)
        if not await lead_accessible(db, sender, lead):
            raise HTTPException(404, "Lead not found")
        return sender
    except HTTPException as exc:
        raise CascadeError(str(exc.detail)) from exc


def _next_state(current: str | None, settings: LeadCascadeSettings) -> str:
    """Find the next enabled channel, never dispatch through a disabled one."""
    after_current = current is None
    for state, flag in CHANNEL_STATES:
        if after_current and getattr(settings, flag):
            return state
        if state == current:
            after_current = True
    return "done"


async def _enabled_channels(db: AsyncSession, lead_id: str) -> LeadCascadeSettings:
    settings = await db.get(LeadCascadeSettings, lead_id)
    if settings is None:
        raise CascadeError("Lead cascade settings not found — call get_or_create_lead_settings first")
    return settings


async def start_cascade(db: AsyncSession, lead: Lead, triggered_by: User, *, acting_for: User | None = None) -> CascadeRun:
    await authorize_cascade(db, lead, triggered_by.id, acting_for.id if acting_for else triggered_by.id)
    settings = await get_or_create_lead_settings(db, lead)
    if not settings.enabled:
        raise CascadeError("Auto-send cascade is turned off for this lead")
    # Lock the lead row for this whole check-then-insert: two concurrent
    # start_cascade calls for the same lead (a double-click, or Owner and the
    # owning rep both triggering it) would otherwise both read "no existing
    # run" before either commits, and both insert one -- two live cascades
    # really calling/texting/emailing the same lead at once.
    await db.execute(select(Lead.id).where(Lead.id == lead.id).with_for_update())
    # Recipient-level opt-outs are enforced during each dispatch step.
    # Lead status alone is not yet a channel-wide consent decision.
    existing = await db.scalar(select(CascadeRun).where(CascadeRun.lead_id == lead.id, CascadeRun.outcome.is_(None)))
    if existing:
        raise CascadeError("A cascade is already running for this lead")
    # A finished run is not an active job. A deliberate new run has its own
    # operation identities; uncertain steps in the old run are never replayed.

    first_state = _next_state(None, settings)
    run = CascadeRun(
        lead_id=lead.id, triggered_by_user_id=triggered_by.id,
        acting_for_user_id=acting_for.id if acting_for else None,
        state=first_state, outcome="no_channels_enabled" if first_state == "done" else None,
        completed_at=utcnow() if first_state == "done" else None,
    )
    db.add(run)
    await db.commit()
    return run


def _step_key(run: CascadeRun, channel: str, target: str) -> str:
    # Use the target, not the mutable contact-list position, for replay identity.
    return operation_key("cascade", run.id, channel, target)


async def _reserve_step(db: AsyncSession, run: CascadeRun, channel: str, target: str) -> bool:
    return await reserve_outbound_send(db, key=_step_key(run, channel, target), channel=channel,
        scope="cascade", parent_id=run.id, item_id=run.id)


async def _record_step(db: AsyncSession, run: CascadeRun, channel: str, target: str) -> None:
    await record_outbound_send(db, key=_step_key(run, channel, target))


def _uncertain_step(db: AsyncSession, run: CascadeRun, channel: str, target: str, moment: datetime) -> dict:
    db.add(CascadeAttempt(run_id=run.id, channel=channel, target=target, status="uncertain",
                          reason=UNCERTAIN_REASON, attempted_at=moment))
    # An uncertain operation must never be replayed automatically. Other
    # targets and channels in this run remain eligible on subsequent ticks.
    if channel == "call":
        run.call_index += 1
    elif channel == "email":
        return _park_cascade_email(run, moment)
    return {"advanced": True, "reason": "send_outcome_uncertain"}


async def _reconcile_active_call(db: AsyncSession, run: CascadeRun, moment: datetime) -> dict | None:
    """Reconcile an already dispatched call without authorizing a new one."""
    if run.active_call_session_id:
        call = await db.get(CallSession, run.active_call_session_id)
        if call is not None:
            if call.state in {"requested", "active"} and await observe_crm_call(db, call) == "unknown":
                call = await db.scalar(select(CallSession).where(
                    CallSession.id == run.active_call_session_id,
                ).with_for_update().execution_options(populate_existing=True))
                if call is not None:
                    expire_call_request(call, moment)
        if call is None or call.state in {"ended", "completed", "failed", "unknown"}:
            disposition = call.disposition if call else None
            if disposition == "answered":
                run.outcome = "connected"
                run.state = "done"
                run.completed_at = moment
                return {"advanced": True, "outcome": "connected"}
            # The call ended one way or another (hung up, no answer, or
            # answered but nobody has set a disposition yet) without the one
            # outcome that stops the cascade. Resolve the "in_progress"
            # attempt this same call placed instead of leaving it stuck: the
            # cascade already can't tell "went to voicemail" from "a human
            # answered and hung up" without a human disposition (CRM 21's
            # design), so it still moves on to the next channel either way —
            # but the record of what actually happened on the call itself
            # should not just say "in_progress" forever.
            if call is not None:
                attempt = await db.scalar(select(CascadeAttempt).where(CascadeAttempt.call_session_id == call.id))
                if attempt is not None and attempt.status == "in_progress":
                    attempt.status = "failed" if call.state == "failed" else "no_answer" if disposition == "no_answer" else "uncertain"
                    attempt.reason = f"Call ended, disposition: {disposition}" if disposition else "Call outcome not confirmed"
            run.active_call_session_id = None
            run.call_index += 1
        elif as_utc(call.started_at) and (moment - as_utc(call.started_at)) < CALL_REQUEST_TIMEOUT:
            return {"advanced": False, "reason": "call_in_progress"}
        else:
            # Still ringing/active past the timeout: never auto-hang-up a
            # live call on a shared single-line phone. Wait for it to end.
            return {"advanced": False, "reason": "call_still_active_past_timeout"}
    return None


async def _advance_calling(db: AsyncSession, run: CascadeRun, lead: Lead, settings: LeadCascadeSettings, moment: datetime, sender: User) -> dict:
    numbers = await mobile_numbers_for_lead(db, lead.id)
    if run.call_index >= len(numbers):
        run.state = _next_state("calling", settings)
        if run.state == "done":
            run.outcome = "exhausted"
            run.completed_at = moment
        return {"advanced": True, "reason": "no_more_mobiles"}

    number = numbers[run.call_index]
    block = await campaign_block_reason(db, lead.id, "call", number)
    if block:
        db.add(CascadeAttempt(run_id=run.id, channel="call", target=number, status="skipped", reason=block, attempted_at=moment))
        run.call_index += 1
        return {"advanced": True, "reason": "blocked"}
    if not await _reserve_step(db, run, "call", number):
        return _uncertain_step(db, run, "call", number, moment)
    try:
        engine = await phone_request("POST", "/call", {"phone": number, "deviceMode": "selected"}, user_id=sender.id)
    except PhoneRouteUnavailable as exc:
        engine = {"ok": False, "error": str(exc)}
    except PhoneEngineError:
        return _uncertain_step(db, run, "call", number, moment)
    if engine.get("ok") is False:
        db.add(CascadeAttempt(run_id=run.id, channel="call", target=number, status="failed", reason=str(engine.get("error") or "call failed"), attempted_at=moment))
        run.call_index += 1
        await _record_step(db, run, "call", number)
        return {"advanced": True, "reason": "engine_rejected"}
    try:
        require_phone_acknowledgment(engine, "call")
    except PhoneEngineError:
        return _uncertain_step(db, run, "call", number, moment)
    call = await record_call_request(db, user_id=sender.id, destination=number,
                                     device_id=str(engine.get("deviceId") or ""), lead=lead, moment=moment, dial_attempt_id=engine.get("dialAttemptId"))
    run.active_call_session_id = call.id
    db.add(CascadeAttempt(run_id=run.id, channel="call", target=number, status="in_progress", call_session_id=call.id, attempted_at=moment))
    await _record_step(db, run, "call", number)
    return {"advanced": True, "reason": "call_placed"}


async def completed_cascade_targets(db: AsyncSession, run_id: str, channel: str) -> set[str]:
    return set((await db.scalars(select(CascadeAttempt.target).where(
        CascadeAttempt.run_id == run_id, CascadeAttempt.channel == channel,
        CascadeAttempt.status.in_(("accepted", "sent", "failed", "skipped", "uncertain")),
    ))).all())


async def _advance_texting(db: AsyncSession, run: CascadeRun, lead: Lead, settings: LeadCascadeSettings, moment: datetime, sender: User) -> dict:
    numbers = await mobile_numbers_for_lead(db, lead.id)
    completed = await completed_cascade_targets(db, run.id, "sms")
    for number in numbers:
        if number in completed:
            continue
        sender = await authorize_cascade(db, lead, run.triggered_by_user_id, _sender_id(run), channel="sms")
        block = await campaign_block_reason(db, lead.id, "sms", number)
        if block:
            db.add(CascadeAttempt(run_id=run.id, channel="sms", target=number, status="skipped", reason=block, attempted_at=moment))
            continue
        if not await _reserve_step(db, run, "sms", number):
            return _uncertain_step(db, run, "sms", number, moment)
        try:
            engine = await phone_request("POST", "/send-sms", {"phone": number, "message": _cascade_sms_body(lead), "deviceMode": "selected"}, user_id=sender.id)
        except PhoneRouteUnavailable as exc:
            engine = {"ok": False, "error": str(exc)}
        except PhoneEngineError:
            return _uncertain_step(db, run, "sms", number, moment)
        if engine.get("ok") is False:
            db.add(CascadeAttempt(run_id=run.id, channel="sms", target=number, status="failed", reason=str(engine.get("error") or "send failed"), attempted_at=moment))
            await _record_step(db, run, "sms", number)
            continue
        try:
            require_phone_acknowledgment(engine, "send-sms")
        except PhoneEngineError:
            return _uncertain_step(db, run, "sms", number, moment)
        attempt = CascadeAttempt(run_id=run.id, channel="sms", target=number, status="accepted", attempted_at=moment)
        db.add(attempt)
        await db.flush()
        await record_sms_acceptance(db, engine=engine, user_id=sender.id, destination=number,
                                    lead=lead, cascade_attempt_id=attempt.id, moment=moment)
        await _record_step(db, run, "sms", number)
    run.state = _next_state("texting", settings)
    if run.state == "done":
        run.outcome = "exhausted"
        run.completed_at = moment
    return {"advanced": True}


async def _advance_whatsapp(db: AsyncSession, run: CascadeRun, lead: Lead, settings: LeadCascadeSettings, moment: datetime, sender: User) -> dict:
    numbers = await mobile_numbers_for_lead(db, lead.id)
    completed = await completed_cascade_targets(db, run.id, "whatsapp")
    for number in numbers:
        if number in completed:
            continue
        sender = await authorize_cascade(db, lead, run.triggered_by_user_id, _sender_id(run), channel="whatsapp")
        block = await campaign_block_reason(db, lead.id, "whatsapp", number)
        if block:
            db.add(CascadeAttempt(run_id=run.id, channel="whatsapp", target=number, status="skipped", reason=block, attempted_at=moment))
            continue
        if not await is_whatsapp_linked(number, user_id=sender.id):
            db.add(CascadeAttempt(run_id=run.id, channel="whatsapp", target=number, status="skipped", reason="Not confirmed on WhatsApp", attempted_at=moment))
            continue
        sender = await authorize_cascade(db, lead, run.triggered_by_user_id, _sender_id(run), channel="whatsapp")
        body = _cascade_sms_body(lead)
        if not await _reserve_step(db, run, "whatsapp", number):
            return _uncertain_step(db, run, "whatsapp", number, moment)
        try:
            result = await wa_request("POST", "/send", {"to": number, "message": body}, user_id=sender.id)
        except WaEngineError:
            return _uncertain_step(db, run, "whatsapp", number, moment)
        attempt = CascadeAttempt(run_id=run.id, channel="whatsapp", target=number,
                                 status="accepted", attempted_at=moment)
        db.add(attempt)
        await db.flush()
        await record_whatsapp_acceptance(db, engine=result, user_id=run.triggered_by_user_id, bridge_user_id=sender.id, destination=number,
                                         body=body, lead=lead, cascade_attempt_id=attempt.id,
                                         moment=moment)
        await _record_step(db, run, "whatsapp", number)
    run.state = _next_state("whatsapp", settings)
    if run.state == "done":
        run.outcome = "exhausted"
        run.completed_at = moment
    return {"advanced": True}


def _park_cascade_email(run: CascadeRun, moment: datetime) -> dict:
    run.state = "done"
    run.outcome = "send_uncertain"
    run.completed_at = moment
    return {"advanced": True, "reason": "send_outcome_uncertain"}


async def _advance_emailing(db: AsyncSession, run: CascadeRun, lead: Lead, settings: LeadCascadeSettings, moment: datetime, sender: User) -> dict:
    group_key = _step_key(run, "email", "primary-email")
    previous = await db.get(OutboundReservation, (organization_for(db), group_key))
    if previous is not None:
        # The old envelope cannot be reconstructed from today's contacts.
        # Do not replay it or attribute the outcome to the currently selected roster.
        return _park_cascade_email(run, moment)
    identities = (await db.scalars(
        select(LeadContactIdentity)
        .where(LeadContactIdentity.lead_id == lead.id, LeadContactIdentity.kind == "email")
        .order_by(LeadContactIdentity.is_primary.desc(), LeadContactIdentity.created_at, LeadContactIdentity.id)
    )).all()
    if not identities:
        run.state = "done"
        run.outcome = "exhausted"
        run.completed_at = moment
        return {"advanced": True, "reason": "no_email_on_file"}

    eligible = []
    seen_addresses = set()
    for identity in identities:
        address = identity.normalized_value.casefold()
        if address in seen_addresses:
            continue
        seen_addresses.add(address)
        reason = await campaign_block_reason(db, lead.id, "email", identity.normalized_value)
        if reason:
            db.add(CascadeAttempt(run_id=run.id, channel="email", target=identity.normalized_value,
                                  status="skipped", reason=reason, attempted_at=moment))
        else:
            eligible.append(identity)
    if not eligible:
        run.state = "done"
        run.outcome = "exhausted"
        run.completed_at = moment
        return {"advanced": True, "reason": "no_eligible_email"}
    primary, rest = eligible[0], eligible[1:]
    from forge_backend.services.mailbox_access import company_mailbox_scope
    await refresh_member_authorization(db, run.triggered_by_user_id)
    from forge_backend.services.email_transport import configured
    mailboxes = (await db.scalars(select(Mailbox).where(company_mailbox_scope(), Mailbox.enabled.is_(True))
                                 .order_by((Mailbox.owner_user_id == sender.id).desc(), Mailbox.id))).all()
    mailbox = next((item for item in mailboxes if configured(item.smtp_host, item.login_username or item.email_address, item.password_encrypted)), None)
    if mailbox is None:
        for identity in eligible:
            db.add(CascadeAttempt(run_id=run.id, channel="email", target=identity.normalized_value, status="skipped", reason="No connected mailbox", attempted_at=moment))
    else:
        from forge_backend.core.crypto import decrypt_secret
        planned_message_id = make_msgid(domain=mailbox.email_address.rsplit("@", 1)[-1])
        reserved = await reserve_outbound_group(db, jobs=[(group_key, run.id)], channel="email",
            scope="cascade", parent_id=run.id, sender_user_id=sender.id,
            sender_mailbox_id=mailbox.id, provider_message_id=planned_message_id)
        if group_key not in reserved:
            return _park_cascade_email(run, moment)
        refused_addresses = set()
        refusal_reason = "SMTP refused this recipient"
        try:
            await asyncio.to_thread(
                send_email, sender_name=mailbox.display_name, sender_address=mailbox.email_address,
                to=primary.normalized_value, cc=None, bcc=", ".join(i.normalized_value for i in rest) or None,
                subject=f"Following up, {lead.company_name}".strip(), body=_cascade_sms_body(lead),
                message_id=planned_message_id,
                smtp_host=mailbox.smtp_host, smtp_port=mailbox.smtp_port, smtp_use_tls=mailbox.smtp_use_tls,
                smtp_username=mailbox.login_username or mailbox.email_address, smtp_password=decrypt_secret(mailbox.password_encrypted),
            )
        except EmailPartialDelivery as exc:
            refused_addresses = {address.casefold() for address in exc.refused}
        except EmailRejected as exc:
            refusal_reason = str(exc)[:500]
            refused_addresses = {identity.normalized_value.casefold() for identity in eligible}
        except EmailTransportError:
            for identity in rest:
                db.add(CascadeAttempt(run_id=run.id, channel="email", target=identity.normalized_value, status="uncertain", reason=UNCERTAIN_REASON, attempted_at=moment))
            return _uncertain_step(db, run, "email", primary.normalized_value, moment)
        accepted = False
        for identity in eligible:
            address = identity.normalized_value
            if address.casefold() in refused_addresses:
                db.add(CascadeAttempt(run_id=run.id, channel="email", target=address, status="failed", reason=refusal_reason, attempted_at=moment))
            else:
                accepted = True
                # SMTP acceptance is not confirmed delivery or provider Sent evidence.
                db.add(CascadeAttempt(run_id=run.id, channel="email", target=address, status="accepted", attempted_at=moment))
        if accepted:
            await mark_outbound_attempt(db, lead, sender.id, "email", mailbox_id=mailbox.id)
        await record_outbound_send(db, key=group_key)
    run.state = "done"
    run.outcome = "exhausted"
    run.completed_at = moment
    return {"advanced": True}


def _cascade_sms_body(lead: Lead) -> str:
    name = lead.contact_name.strip() or lead.company_name.strip() or "there"
    return f"Hi {name}, following up on our conversation — let me know a good time to connect."


async def advance_cascade(db: AsyncSession, run: CascadeRun, *, moment: datetime | None = None) -> dict:
    moment = moment or utcnow()
    if run.outcome is not None:
        return {"advanced": False, "reason": "already_finished"}
    lead = await db.get(Lead, run.lead_id, populate_existing=True)
    if lead is None:
        run.outcome = "exhausted"
        run.state = "done"
        run.completed_at = moment
        await db.commit()
        return {"advanced": True, "reason": "lead_missing"}

    settings = await _enabled_channels(db, run.lead_id)
    handlers = {"calling": _advance_calling, "texting": _advance_texting, "whatsapp": _advance_whatsapp, "emailing": _advance_emailing}
    handler = handlers.get(run.state)
    if handler is None:
        return {"advanced": False, "reason": "done"}
    if run.state == "calling" and run.active_call_session_id:
        reconciled = await _reconcile_active_call(db, run, moment)
        if reconciled is not None:
            await db.commit()
            return reconciled
    # A completed call must not permit a new dispatch while paused or revoked.
    if not settings.enabled:
        await db.commit()
        return {"advanced": False, "reason": "cascade_disabled"}
    if not getattr(settings, dict(CHANNEL_STATES)[run.state]):
        run.state = _next_state(run.state, settings)
        if run.state == "done":
            run.outcome = "exhausted"
            run.completed_at = moment
        result = {"advanced": True, "reason": "channel_disabled"}
    else:
        result = None
    if result is None:
        try:
            sender = await authorize_cascade(db, lead, run.triggered_by_user_id, _sender_id(run), channel={"calling": "call", "texting": "sms", "whatsapp": "whatsapp", "emailing": "email"}[run.state])
        except CascadeError as exc:
            await db.commit()
            return {"advanced": False, "reason": "permission_denied", "detail": str(exc)}
        try:
            result = await handler(db, run, lead, settings, moment, sender)
        except CascadeError as exc:
            result = {"advanced": False, "reason": "permission_denied", "detail": str(exc)}
    if run.outcome == "exhausted":
        # Preserve a truthful final outcome even if a reserved target vanished
        # from the contact list before recovery. This never gates dispatch.
        await db.flush()
        uncertain = await db.scalar(select(CascadeAttempt.id).where(
            CascadeAttempt.run_id == run.id, CascadeAttempt.status == "uncertain").limit(1))
        if uncertain is not None or await unresolved_outbound_send(db, scope="cascade", parent_id=run.id) is not None:
            run.outcome = "send_uncertain"
    await db.commit()
    return result


async def cascade_state(db: AsyncSession, run_id: str) -> dict:
    run = await db.get(CascadeRun, run_id)
    if run is None:
        raise CascadeError("Cascade run not found")
    attempts = (await db.scalars(select(CascadeAttempt).where(CascadeAttempt.run_id == run_id).order_by(CascadeAttempt.attempted_at))).all()
    return {
        "id": run.id, "lead_id": run.lead_id, "state": run.state, "outcome": run.outcome,
        "started_at": run.started_at.isoformat(), "completed_at": run.completed_at.isoformat() if run.completed_at else None,
        "attempts": [{"channel": a.channel, "target": a.target, "status": a.status, "reason": a.reason, "attempted_at": a.attempted_at.isoformat()} for a in attempts],
    }
