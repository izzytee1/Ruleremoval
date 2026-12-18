"""Mailbox access within the tenant already bound to the database session."""
from fastapi import HTTPException
from sqlalchemy import false, func, not_, or_, select, text
from forge_backend.models import ActivityEvent, Mailbox, Notification, OrganizationMembership

COMPANY_DOMAIN = "scottdaleinvestments.com"

def is_company_mailbox(address: str) -> bool:
    local, separator, domain = (address or "").strip(" ").lower().partition("@")
    return bool(local and separator and domain == COMPANY_DOMAIN)


def company_mailbox_scope():
    address = func.lower(func.trim(Mailbox.email_address))
    company = (address.like("%@" + COMPANY_DOMAIN) &
               (func.length(address) - func.length(func.replace(address, "@", "")) == 1) &
               (func.length(address) > len(COMPANY_DOMAIN) + 1))
    return company


def personal_email_scope(user):
    if getattr(user, "_forge_work_actor_id", None):
        return false()
    return select(OrganizationMembership.user_id).where(
        OrganizationMembership.organization_id == getattr(user, "_forge_organization_id", None),
        OrganizationMembership.user_id == user.id,
        OrganizationMembership.active.is_(True),
        OrganizationMembership.personal_email_allowed.is_(True)).exists()


async def require_mailbox_connection_allowed(db, user, address):
    if is_company_mailbox(address):
        return
    if getattr(user, "_forge_work_actor_id", None):
        raise HTTPException(403, "Personal email is unavailable in a switched work account")
    member = await db.scalar(select(OrganizationMembership).where(
        OrganizationMembership.organization_id == getattr(user, "_forge_organization_id", None),
        OrganizationMembership.user_id == user.id,
        OrganizationMembership.active.is_(True),
        OrganizationMembership.personal_email_allowed.is_(True)).with_for_update())
    if member is None:
        raise HTTPException(403, "Personal email connections are disabled for this account")


def mailbox_scope(user):
    return or_(company_mailbox_scope(), (Mailbox.owner_user_id == user.id) & personal_email_scope(user))

async def mailbox_accessible(db, user, mailbox):
    if mailbox is None:
        return False
    return (await db.scalar(select(Mailbox.id).where(Mailbox.id == mailbox.id, mailbox_scope(user)))) is not None


async def resolve_sending_mailbox(db, user, reference: str):
    """Prefer the exact address; a legacy display label must be unambiguous.

    Never choose a mailbox outside the actor's existing access scope or
    silently substitute another sender when more than one label matches.
    """
    scope = select(Mailbox).where(mailbox_scope(user), Mailbox.enabled.is_(True))
    reference = reference.strip()
    if not reference:
        raise HTTPException(503, "That mailbox is not registered")
    matches = (await db.scalars(scope.where(func.lower(Mailbox.email_address) == reference.lower()).limit(2))).all()
    if len(matches) > 1:
        raise HTTPException(409, "Ambiguous sender address; resolve the duplicate mailbox records before sending")
    if matches:
        return matches[0]
    if "@" in reference:
        raise HTTPException(503, "That mailbox is not registered")
    matches = (await db.scalars(scope.where(Mailbox.display_name == reference).limit(2))).all()
    if len(matches) > 1:
        raise HTTPException(409, "Ambiguous sender name; select its exact email address")
    if not matches:
        raise HTTPException(503, "That mailbox is not registered")
    return matches[0]


async def campaign_mailboxes_accessible(db, user, campaign):
    ids = {campaign.mailbox_id, *(entry["mailbox_id"] for entry in (campaign.sender_pool_json or []))}
    accessible = set((await db.scalars(select(Mailbox.id).where(Mailbox.id.in_(ids), company_mailbox_scope()))).all())
    return ids == accessible


def _mailbox_reference_scope(user, reference):
    return select(Mailbox.id).where(Mailbox.id == reference, company_mailbox_scope()).exists()


def activity_mailbox_scope(user):
    reference = ActivityEvent.metadata_json["mailbox_id"].as_string()
    mail_related = or_(ActivityEvent.event_type.startswith("email_"), ActivityEvent.event_type.startswith("mailbox_"))
    return or_(not_(mail_related), _mailbox_reference_scope(user, reference))


def notification_mailbox_scope(user):
    return or_(Notification.channel.is_(None), Notification.channel != "email",
               _mailbox_reference_scope(user, Notification.metadata_json["mailbox_id"].as_string()))


async def clear_personal_mailbox_credentials(db, user_id: str, *, mailbox_id: str | None = None):
    await db.execute(text("SELECT public.aurora_clear_personal_mail_credentials(:target, :mailbox)"),
                     {"target": user_id, "mailbox": mailbox_id})
