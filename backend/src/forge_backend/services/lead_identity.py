from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from typing import Any

from forge_backend.services.lead_access import lead_accessible
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.core.crypto import encrypt_lead_pii
from forge_backend.models import (
    ActivityEvent,
    EmailOptOut,
    Lead,
    LeadContactIdentity,
    OrganizationMembership,
    SmsCampaignRecipient,
    SmsOptOut,
    User,
)

STATUS_NEW = "new"
STATUS_ATTEMPTED = "attempted"
STATUS_ENGAGING = "engaging"
STATUS_IGNORE = "ignore"
REPLY_PROTECTED_STATUSES = {"contract", "closed", STATUS_IGNORE}
UNSUBSCRIBE_WORDS = {"stop", "unsubscribe", "cancel", "end", "quit", "remove", "optout", "opt-out"}
# Ordinary email prose routinely contains one of the single UNSUBSCRIBE_WORDS
# ("cancel the second policy", "remove the extra line", "end my lease") --
# for email, only a short SMS-style reply or an explicit opt-out phrase
# should count, never an incidental word inside a real sentence.
EMAIL_UNSUBSCRIBE_PHRASES = (
    "unsubscribe me", "unsubscribe from", "remove me from", "take me off",
    "stop emailing", "stop sending", "stop contacting", "opt me out", "opt out",
    "no longer wish", "do not email", "don't email",
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ProtectedFinancialError(ValueError):
    pass


def financial_fields_protected(lead: Lead) -> bool:
    return bool(lead.statements_json or lead.statement_text or lead.scanner_provenance_json
                or (lead.revenue_source and lead.revenue_source != "manual"))


def protect_financial_fields(lead: Lead, values: dict) -> None:
    """Registry snapshots cannot replace extracted statement evidence."""
    if not financial_fields_protected(lead):
        return
    fields = {"statements_json", "statement_text"}
    for field in fields.intersection(values):
        old = getattr(lead, field)
        if old != values[field]:
            raise ProtectedFinancialError("Statement-derived financial fields require the authorized evidence review workflow")


def normalize_phone(value: str | None) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return f"+1{digits}" if len(digits) == 10 else digits


def normalize_email(value: str | None) -> str:
    return str(value or "").strip().lower()


STATUS_ORDER = (STATUS_NEW, STATUS_ATTEMPTED, STATUS_ENGAGING, "contract", "closed", STATUS_IGNORE)
VALID_STATUSES = set(STATUS_ORDER)
STATUS_ALIASES = {"engaged": STATUS_ENGAGING, "clear": STATUS_NEW, "do not engage": STATUS_IGNORE}


def parse_status(value: str | None) -> str | None:
    """None means the word didn't match any known status -- unlike
    normalize_status's lenient default, a caller that can't just ignore a
    bad value (a voice command mutating real lead state on a mishearing)
    needs to tell "unrecognized" apart from a genuine "new"."""
    raw = str(value or "").strip().lower()
    normalized = STATUS_ALIASES.get(raw, raw)
    return normalized if normalized in VALID_STATUSES else None


def normalize_status(value: str | None) -> str:
    return parse_status(value) or STATUS_NEW


def message_requests_unsubscribe(body: str | None, *, channel: str = "sms") -> bool:
    cleaned = re.sub(r"[^a-z-]", " ", str(body or "").lower())
    words = cleaned.split()
    if channel == "email":
        joined = " ".join(words)
        if any(phrase in joined for phrase in EMAIL_UNSUBSCRIBE_PHRASES):
            return True
        # Otherwise only a short, SMS-style reply counts -- not a stray word
        # inside an ordinary sentence.
        return len(words) <= 3 and bool(set(words) & UNSUBSCRIBE_WORDS)
    return bool(set(words) & UNSUBSCRIBE_WORDS)


async def resolve_owner_id(db: AsyncSession, owner_name: str | None) -> str | None:
    if not owner_name:
        return None
    # An ambiguous display name must never select an arbitrary representative.
    query = select(func.min(User.id)).where(User.display_name == owner_name)
    organization_id = getattr(db, "info", {}).get("organization_id")
    if organization_id:
        query = query.join(OrganizationMembership, OrganizationMembership.user_id == User.id).where(
            OrganizationMembership.organization_id == organization_id,
            OrganizationMembership.active.is_(True),
        )
    return await db.scalar(query.having(func.count(User.id) == 1))


class LeadRegistryAccessError(ValueError):
    pass


class LeadRegistryOwnerError(ValueError):
    pass


class LeadRegistryConflictError(ValueError):
    """A create-only operation conflicts with an existing record or identity."""


async def upsert_lead_registry(
    db: AsyncSession,
    records: list[dict[str, Any]],
    actor_user_id: str,
    owner_user_id_override: str | None = None,
    *, create_only: bool = False, actor=None,
) -> list[Lead]:
    output: list[Lead] = []
    for record in records:
        external_id = str(record.get("external_id") or "").strip()
        if not external_id:
            continue
        row = await db.scalar(select(Lead).where(Lead.external_id == external_id)
                              .with_for_update().execution_options(populate_existing=True))
        is_new = row is None
        if create_only and not is_new:
            raise LeadRegistryConflictError("Lead creation request already exists")
        # Revalidate under the same lock that protects the mutation. A prior
        # read cannot authorize a write after a concurrent reassignment.
        if row is not None and actor is not None and not await lead_accessible(db, actor, row):
            raise LeadRegistryAccessError("Lead not found")
        if row is not None and actor is None and owner_user_id_override is not None and row.owner_user_id != owner_user_id_override:
            raise LeadRegistryAccessError("Lead not found")
        if row is None:
            row = Lead(external_id=external_id)
            db.add(row)
            await db.flush()
        # A partial import must not erase omitted fields. Explicit empty values
        # retain the existing import contract for editable profile fields.
        def supplied(*keys: str) -> bool:
            return is_new or any(key in record for key in keys)

        if not is_new:
            financial_values = {}
            for field, keys in (
                ("statements_json", ("statement_details", "statementDetails")),
                ("statement_text", ("statement_text", "statementText")),
            ):
                if supplied(*keys):
                    value = next((record.get(key) for key in keys if record.get(key)), None)
                    financial_values[field] = list(value or []) if field == "statements_json" else str(value or "").strip()
            protect_financial_fields(row, financial_values)

        if supplied("company", "company_name"):
            row.company_name = str(record.get("company") or record.get("company_name") or "").strip()
        if supplied("name", "contact_name"):
            row.contact_name = str(record.get("name") or record.get("contact_name") or "").strip()
        # Registry snapshots are not manual status changes. Keep the server
        # status on reimport, but always honor incoming Ignore suppression.
        incoming_status = parse_status(record.get("status"))
        if is_new:
            row.status = incoming_status or STATUS_NEW
        elif incoming_status == STATUS_IGNORE:
            row.status = STATUS_IGNORE
        if supplied("sheet"):
            row.sheet_name = str(record.get("sheet") or "Lead Sheet").strip() or "Lead Sheet"
        if owner_user_id_override is not None:
            if is_new:
                row.owner_user_id = owner_user_id_override
        elif supplied("owner"):
            owner_name = str(record.get("owner") or "").strip()
            owner_id = await resolve_owner_id(db, owner_name)
            if owner_name and owner_id is None:
                raise LeadRegistryOwnerError("Representative must uniquely match a member of this organization")
            row.owner_user_id = owner_id
        if supplied("approval"):
            row.approval_text = str(record.get("approval") or "").strip()
        if supplied("revenue"):
            revenue_text = str(record.get("revenue") or "").strip()
            if revenue_text != (row.revenue_text or ""):
                # Keep the display text and numeric value consistent. A range or
                # other non-exact text is not an authoritative numeric amount.
                plain = revenue_text.removeprefix("$").replace(",", "").strip()
                try:
                    amount = float(plain) if plain else None
                except (ValueError, OverflowError):
                    amount = None
                if amount is not None and (not math.isfinite(amount) or amount < 0):
                    amount = None
                row.revenue_text = revenue_text
                row.revenue_amount = amount
                row.revenue_source = "manual" if amount is not None else ""
        if supplied("statement_details", "statementDetails"):
            row.statements_json = list(record.get("statement_details") or record.get("statementDetails") or [])
        if supplied("statement_text", "statementText"):
            row.statement_text = str(record.get("statement_text") or record.get("statementText") or "").strip()
        if supplied("dob"):
            row.date_of_birth = encrypt_lead_pii(str(record.get("dob") or "").strip())
        if supplied("address"):
            row.address = str(record.get("address") or "").strip()
        if supplied("start", "start_date"):
            row.start_date = str(record.get("start") or record.get("start_date") or "").strip()
        if supplied("ein"):
            row.ein = encrypt_lead_pii(str(record.get("ein") or "").strip())
        if supplied("ssn"):
            row.ssn = encrypt_lead_pii(str(record.get("ssn") or "").strip())
        if supplied("bank_name", "bankName"):
            row.bank_name = str(record.get("bank_name") or record.get("bankName") or "").strip()
        if supplied("bank_account", "bankAccount"):
            row.bank_account = encrypt_lead_pii(str(record.get("bank_account") or record.get("bankAccount") or "").strip())
        if supplied("notes"):
            row.notes = str(record.get("notes") or "")
        if supplied("favorite"):
            row.favorite = bool(record.get("favorite"))
        if supplied("followup"):
            followup = str(record.get("followup") or "").strip()
            if followup:
                try:
                    row.followup_at = datetime.fromisoformat(followup.replace("Z", "+00:00"))
                    if row.followup_at.tzinfo is None:
                        row.followup_at = row.followup_at.replace(tzinfo=timezone.utc)
                except ValueError:
                    row.followup_at = None
            else:
                row.followup_at = None
        if supplied("imported"):
            row.imported = bool(record.get("imported"))
        if supplied("quality_issues", "qualityIssues"):
            row.quality_issues = list(record.get("quality_issues") or record.get("qualityIssues") or [])
        if supplied("duplicate_candidates", "duplicateCandidates"):
            row.duplicate_candidates = list(record.get("duplicate_candidates") or record.get("duplicateCandidates") or [])
        # Reimport cannot revoke consent restrictions or erase outreach history.
        row.attempted = bool(row.attempted or record.get("attempted")) or row.status in {STATUS_ATTEMPTED, STATUS_ENGAGING, "contract", "closed"}
        row.unsubscribed = bool(row.unsubscribed or record.get("unsubscribed"))
        row.do_not_engage = bool(row.do_not_engage or record.get("do_not_engage")) or row.status == STATUS_IGNORE
        row.email_opened = bool(record.get("opened")) or row.email_opened
        row.last_activity_type = str(record.get("activity") or row.last_activity_type or "").strip() or None
        row.revision = max(1, int(row.revision or 0) + 1)
        row.updated_at = utcnow()
        if create_only:
            await upsert_contact_identities(db, row, record, strict_conflicts=True)
        else:
            await upsert_contact_identities(db, row, record)
        if row.unsubscribed or row.do_not_engage:
            await cancel_pending_campaign_recipients(db, row, "Lead is unsubscribed or Ignore")
        output.append(row)
    if records:
        db.add(ActivityEvent(actor_user_id=actor_user_id, event_type="lead_registry_synced", summary=f"Synchronized {len(output)} lead records", metadata_json={"count": len(output)}))
    return output


async def upsert_contact_identities(db: AsyncSession, lead: Lead, record: dict[str, Any], *, strict_conflicts: bool = False) -> None:
    values: list[tuple[str, str, str]] = []
    for value in record.get("phones") or []:
        normalized = normalize_phone(value)
        if normalized:
            values.append(("phone", normalized, str(value).strip()))
    for value in record.get("emails") or []:
        normalized = normalize_email(value)
        if normalized and "@" in normalized:
            values.append(("email", normalized, str(value).strip()))
    for kind, normalized, display in values:
        identity = await db.scalar(select(LeadContactIdentity).where(LeadContactIdentity.kind == kind, LeadContactIdentity.normalized_value == normalized))
        if identity is None:
            identity = LeadContactIdentity(lead_id=lead.id, kind=kind, normalized_value=normalized, display_value=display, source="crm")
            db.add(identity)
        elif identity.lead_id == lead.id:
            identity.display_value = display
            identity.updated_at = utcnow()
        else:
            if strict_conflicts:
                raise LeadRegistryConflictError("A supplied contact belongs to an existing lead")
            # Never silently move a phone or email between leads. The backend
            # quality audit reports the collision as a possible duplicate.
            continue


async def resolve_lead_by_contact(db: AsyncSession, kind: str, value: str | None) -> Lead | None:
    normalized = normalize_phone(value) if kind == "phone" else normalize_email(value)
    if not normalized:
        return None
    identity = await db.scalar(select(LeadContactIdentity).where(LeadContactIdentity.kind == kind, LeadContactIdentity.normalized_value == normalized))
    return await db.get(Lead, identity.lead_id) if identity else None


async def resolve_lead(db: AsyncSession, lead_id: str | None) -> Lead | None:
    if not lead_id:
        return None
    row = await db.get(Lead, lead_id)
    if row:
        return row
    return await db.scalar(select(Lead).where(Lead.external_id == lead_id))


async def cancel_pending_campaign_recipients(db: AsyncSession, lead: Lead, reason: str) -> None:
    await db.execute(
        update(SmsCampaignRecipient)
        .where(
            SmsCampaignRecipient.lead_id.in_([lead.id, lead.external_id]),
            SmsCampaignRecipient.status.in_(["pending", "queued"]),
        )
        .values(status="skipped", failure_reason=reason)
    )


class StatusChangeError(ValueError):
    pass


async def apply_manual_status(db: AsyncSession, lead: Lead, status: str, actor_user_id: str, *,
                              expected_revision: int | None = None, source: str = "manual") -> None:
    """Apply one authorized manual transition. Caller must hold the lead row lock."""
    normalized = parse_status(status)
    if normalized is None:
        raise StatusChangeError("Invalid lead status")
    if expected_revision is not None and lead.revision != expected_revision:
        raise StatusChangeError("Lead changed. Refresh before changing status.")
    # A stage change is not evidence of renewed consent. A dedicated, audited
    # opt-in workflow is required to reopen a suppressed/ignored record.
    if normalized != STATUS_IGNORE and (lead.status == STATUS_IGNORE or lead.do_not_engage or lead.unsubscribed):
        raise StatusChangeError("Suppressed lead requires a separate authorized opt-in review")
    previous = lead.status
    if previous == normalized and (normalized != STATUS_IGNORE or lead.do_not_engage):
        if normalized == STATUS_IGNORE:
            await cancel_pending_campaign_recipients(db, lead, "Lead status is Ignore")
        return
    lead.status = normalized
    lead.attempted = bool(lead.attempted) or normalized in {STATUS_ATTEMPTED, STATUS_ENGAGING, "contract", "closed"}
    if normalized == STATUS_IGNORE:
        lead.do_not_engage = True
        await cancel_pending_campaign_recipients(db, lead, "Lead status is Ignore")
    lead.last_activity_type = "status_changed"
    lead.last_activity_at = utcnow()
    lead.revision = max(1, int(lead.revision or 0) + 1)
    db.add(ActivityEvent(actor_user_id=actor_user_id, event_type="lead_status_changed",
                         summary=f"Lead status changed to {normalized}", lead_id=lead.external_id,
                         metadata_json={"previous_status": previous, "status": normalized, "source": source}))


async def mark_outbound_attempt(db: AsyncSession, lead: Lead | None, actor_user_id: str, channel: str, *, mailbox_id: str | None = None) -> None:
    if not lead:
        return
    if lead.status == STATUS_NEW:
        lead.status = STATUS_ATTEMPTED
    lead.attempted = True
    lead.last_activity_type = f"{channel}_attempted"
    lead.last_activity_at = utcnow()
    db.add(ActivityEvent(actor_user_id=actor_user_id, event_type=f"{channel}_attempted", summary=f"{channel.upper()} attempt recorded", lead_id=lead.external_id, metadata_json={"status": lead.status, **({"mailbox_id": mailbox_id} if mailbox_id else {})}))


async def mark_inbound_response(db: AsyncSession, lead: Lead | None, actor_user_id: str, channel: str, body: str | None = None, *, mailbox_id: str | None = None) -> str | None:
    if not lead:
        return None
    unsubscribed = message_requests_unsubscribe(body, channel=channel)
    if unsubscribed:
        lead.status = STATUS_IGNORE
        lead.unsubscribed = True
        lead.do_not_engage = True
        if channel in {"sms", "whatsapp"}:
            for identity in (await db.scalars(select(LeadContactIdentity).where(LeadContactIdentity.lead_id == lead.id, LeadContactIdentity.kind == "phone"))).all():
                if await db.get(SmsOptOut, identity.normalized_value) is None:
                    db.add(SmsOptOut(phone_number=identity.normalized_value, source="inbound_reply"))
        elif channel == "email":
            for identity in (await db.scalars(select(LeadContactIdentity).where(LeadContactIdentity.lead_id == lead.id, LeadContactIdentity.kind == "email"))).all():
                opt_out = await db.get(EmailOptOut, identity.normalized_value)
                if opt_out is None:
                    db.add(EmailOptOut(email_address=identity.normalized_value, lead_id=lead.id, source="inbound_reply"))
                elif opt_out.source in {"invalid_contact_replaced", "invalid_contact_deleted"}:
                    opt_out.source = "inbound_reply"
        await cancel_pending_campaign_recipients(db, lead, "Lead unsubscribed")
        event_type = f"{channel}_unsubscribe_received"
        summary = f"{channel.upper()} unsubscribe received"
    else:
        if lead.status not in REPLY_PROTECTED_STATUSES:
            lead.status = STATUS_ENGAGING
        lead.attempted = True
        event_type = f"{channel}_reply_received"
        summary = f"Inbound {channel.upper()} reply received"
    lead.last_activity_type = event_type
    lead.last_activity_at = utcnow()
    db.add(ActivityEvent(actor_user_id=actor_user_id, event_type=event_type, summary=summary, lead_id=lead.external_id, metadata_json={"status": lead.status, "unsubscribed": unsubscribed, **({"mailbox_id": mailbox_id} if mailbox_id else {})}))
    return lead.status


async def mark_email_open(db: AsyncSession, lead: Lead, actor_user_id: str | None) -> None:
    lead.email_opened = True
    if lead.status == STATUS_NEW:
        lead.status = STATUS_ATTEMPTED
        lead.attempted = True
    lead.last_activity_type = "email_opened"
    lead.last_activity_at = utcnow()
    if actor_user_id:
        db.add(ActivityEvent(actor_user_id=actor_user_id, event_type="email_opened", summary="Tracked email opened", lead_id=lead.external_id, metadata_json={"status": lead.status, "opened": True}))


async def campaign_block_reason(db: AsyncSession, lead_id: str | None, channel: str, destination: str | None = None) -> str | None:
    """Enforce explicit recipient opt-outs before dispatch.

    SMS and WhatsApp share the recorded phone-message opt-out table.
    Email uses the address opt-out records. Invalid-address flags are informational. Lead stages
    alone are not a channel consent decision; broader call/lead suppression
    requires a separately reviewed rule.
    """
    if channel in {"sms", "whatsapp"} and destination:
        normalized_phone = normalize_phone(destination)
        if normalized_phone and await db.get(SmsOptOut, normalized_phone):
            return "Phone number is opted out of messaging"
    if channel == "email" and destination:
        normalized = normalize_email(destination)
        if normalized and await db.get(EmailOptOut, normalized):
            return "Email address is unsubscribed"
    return None


async def set_email_invalid(
    db: AsyncSession, identity: LeadContactIdentity, lead: Lead | None, *,
    invalid: bool, reason: str | None = None, actor_user_id: str | None = None,
) -> None:
    """Flag or clear an email as invalid. The address stays on the lead either way."""
    if identity.invalid == invalid:
        return
    identity.invalid = invalid
    identity.invalid_reason = reason[:300] if (invalid and reason) else None
    identity.invalid_at = utcnow() if invalid else None
    identity.updated_at = utcnow()
    actor = actor_user_id or (lead.owner_user_id if lead else None)
    if actor:
        event_type = "email_marked_invalid" if invalid else "email_marked_valid"
        db.add(ActivityEvent(
            actor_user_id=actor, event_type=event_type,
            summary=f"{identity.display_value} marked {'invalid' if invalid else 'valid'}",
            lead_id=lead.external_id if lead else None,
            metadata_json={"identity_id": identity.id, "reason": reason},
        ))


async def mark_email_invalid(db: AsyncSession, address: str | None, reason: str) -> tuple[LeadContactIdentity, Lead | None] | None:
    """Look up the lead's stored copy of this address and flag it, by address alone."""
    normalized = normalize_email(address)
    if not normalized:
        return None
    identity = await db.scalar(select(LeadContactIdentity).where(
        LeadContactIdentity.kind == "email", LeadContactIdentity.normalized_value == normalized))
    if identity is None:
        return None
    lead = await db.get(Lead, identity.lead_id)
    await set_email_invalid(db, identity, lead, invalid=True, reason=reason)
    return identity, lead
