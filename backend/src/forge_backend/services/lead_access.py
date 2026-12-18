"""Canonical team lead visibility. Tenant isolation remains enforced by RLS."""
from fastapi import HTTPException
from sqlalchemy import false, func, or_, select, true
from sqlalchemy.orm import aliased
from forge_backend.models import Lead, LeadContactIdentity, LeadSheet, Organization, OrganizationMembership, Role


def owner_ids(user):
    org = getattr(user, "_forge_organization_id", None)
    return (select(OrganizationMembership.user_id).join(Role, Role.id == OrganizationMembership.role_id)
        .where(OrganizationMembership.organization_id == org, Role.organization_id == org, Role.system_name == "owner"))


def non_owner_lead_scope(user):
    return true() if user.role == "owner" else or_(Lead.owner_user_id.is_(None), Lead.owner_user_id.not_in(owner_ids(user)))


def lead_sheet_scope(user, *, for_write=False):
    if user.role == "owner":
        return true()
    # Owner-created sheets cannot be browsed by reps. Mixed rep sheets may be
    # listed, but their owner rows are excluded by the browse/export policy.
    eligible = or_(LeadSheet.created_by_user_id.is_(None), LeadSheet.created_by_user_id.not_in(owner_ids(user)))
    owner_rows = select(Lead.id).where(Lead.sheet_name == LeadSheet.name, Lead.owner_user_id.in_(owner_ids(user))).exists()
    if for_write:
        return eligible & ~owner_rows
    visible_rows = select(Lead.id).where(Lead.sheet_name == LeadSheet.name, non_owner_lead_scope(user)).exists()
    return eligible & or_(~owner_rows, visible_rows)


async def require_browsable_sheet(db, user, sheet_id, *, for_write=False):
    sheet = await db.scalar(select(LeadSheet).where(LeadSheet.id == sheet_id, lead_sheet_scope(user, for_write=for_write)))
    if sheet is None:
        raise HTTPException(404, "Sheet not found")
    return sheet


def lead_scope(user):
    org = getattr(user, "_forge_organization_id", None)
    if not org or user.role not in {"owner", "rep"}:
        return false()
    if user.role == "owner":
        return true()
    shared = select(Organization.id).where(Organization.id == org, Organization.active.is_(True),
        Organization.owner_leads_private.is_(False)).exists()
    return or_(shared, non_owner_lead_scope(user))


async def lead_accessible(db, user, lead):
    if lead is None:
        return False
    return (await db.scalar(select(Lead.id).where(Lead.id == lead.id, lead_scope(user)))) is not None


async def require_visible_lead_id(db, user, lead_id):
    """Exact primary-key lookup; protected and absent leads return the same error."""
    lead = await db.get(Lead, lead_id)
    if not await lead_accessible(db, user, lead):
        raise HTTPException(404, "Lead not found")
    return lead


def lead_reference_scope(user, reference):
    return or_(reference.is_(None), select(Lead.id).where(
        or_(Lead.id == reference, Lead.external_id == reference), lead_scope(user)).exists())


def campaign_scope(user, campaign_id, recipient_model, *, summary=False):
    """Summaries use visible rows; whole-campaign mutations cannot affect hidden rows."""
    if user.role == "owner":
        return true()
    recipient = aliased(recipient_model)
    if summary:
        any_rows = select(recipient.id).where(recipient.campaign_id == campaign_id).exists()
        visible_rows = select(recipient.id).where(recipient.campaign_id == campaign_id,
            campaign_recipient_scope(user, recipient)).exists()
        return or_(~any_rows, visible_rows)
    return ~select(recipient.id).where(
        recipient.campaign_id == campaign_id,
        ~campaign_recipient_scope(user, recipient)).exists()


async def require_campaign_visibility(db, user, campaign_id, recipient_model):
    if user.role == "owner":
        return
    if not await db.scalar(select(campaign_scope(user, campaign_id, recipient_model))):
        raise HTTPException(404, "Campaign not found")


def hidden_contact_query(user, kind):
    return (select(LeadContactIdentity.normalized_value)
            .join(Lead, Lead.id == LeadContactIdentity.lead_id)
            .where(LeadContactIdentity.kind == kind, ~lead_scope(user)))


def email_reference_scope(user, address):
    return true() if user.role == "owner" else func.lower(func.trim(address)).not_in(hidden_contact_query(user, "email"))


def phone_reference_scope(user, number):
    return true() if user.role == "owner" else number.not_in(hidden_contact_query(user, "phone"))


def campaign_recipient_scope(user, recipient):
    lead_visible = lead_reference_scope(user, recipient.lead_id)
    if hasattr(recipient, "phone_number"):
        return lead_visible & phone_reference_scope(user, recipient.phone_number)
    return lead_visible & email_reference_scope(user, recipient.email_address)


async def hidden_phone_numbers(db, user):
    if user.role == "owner":
        return set()
    return set((await db.scalars(hidden_contact_query(user, "phone"))).all())


def phone_row_visible(row, kind, hidden):
    from forge_backend.services.lead_identity import normalize_phone
    if kind == "contacts":
        numbers = row.get("numbers", row.get("phones", []))
        return isinstance(numbers, list) and not any(normalize_phone(value) in hidden for value in numbers)
    if kind == "messages":
        numbers = (row.get("phone"), row.get("from"), row.get("to"))
    else:
        numbers = (row.get("phone"), row.get("number"))
    return not any(normalize_phone(value) in hidden for value in numbers if value)
