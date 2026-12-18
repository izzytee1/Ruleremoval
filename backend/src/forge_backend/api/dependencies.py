from __future__ import annotations

from forge_backend.services.lead_access import lead_accessible, lead_scope
from datetime import datetime, timezone

from fastapi import Cookie, Depends, Header, HTTPException, Request
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from forge_backend.core.config import settings
from forge_backend.core.database import db_session, set_request_context
from forge_backend.core.security import verify_token_claims
from forge_backend.services.crm_sessions import revoke_statement, session_is_live, touch_statement
from forge_backend.services.lead_identity import resolve_lead_by_contact
from forge_backend.models import ActivityEvent, CrmSession, Lead, Organization, OrganizationMembership, Role, User


async def identity_user(
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(db_session),
    session_cookie: str | None = Cookie(default=None, alias=settings.session_cookie_name),
) -> User:
    """Authenticate the human identity without choosing an organization yet."""
    # CRM-managed credentials use a signed HttpOnly session cookie. The
    # password itself is never retained in the browser after login.
    if authorization or (isinstance(session_cookie, str) and session_cookie):
        if authorization and not authorization.startswith("Bearer "):
            raise HTTPException(401, "Sign in required")
        credential = authorization.removeprefix("Bearer ").strip() if authorization else session_cookie
        claims = verify_token_claims(credential, settings.secret_key)
        if not claims:
            raise HTTPException(401, "Session expired or invalid — sign in again")
        user_id, token_version, session_id = claims
        await set_request_context(db, user_id=user_id)
        user = await db.get(User, user_id)
        if not user or not user.active or (user.token_version or 0) != token_version:
            raise HTTPException(401, "Sign in required")
        session = await db.get(CrmSession, session_id)
        if not session_is_live(session, claims, datetime.now(timezone.utc)):
            raise HTTPException(401, "Session expired or revoked — sign in again")
        user._forge_session = session
        return user

    raise HTTPException(401, "Sign in required")


async def current_user(
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(db_session),
    session_cookie: str | None = Cookie(default=None, alias=settings.session_cookie_name),
    organization_id: str | None = Header(default=None, alias="X-Organization-ID"),
    passive: str | None = Header(default=None, alias="X-CRM-Passive"),
    request: Request = None,
) -> User:
    """Authenticate the user, resolve the active tenant, and bind PostgreSQL RLS."""
    user = await identity_user(authorization=authorization, db=db, session_cookie=session_cookie)
    memberships = list((await db.scalars(
        select(OrganizationMembership).where(
            OrganizationMembership.user_id == user.id,
            OrganizationMembership.active.is_(True),
        )
    )).all())
    if not memberships:
        raise HTTPException(403, "No active organization membership is configured")

    selected = None
    session = getattr(user, "_forge_session", None)
    if session is not None and session.organization_id:
        if organization_id and organization_id != session.organization_id:
            raise HTTPException(403, "Organization access denied")
        organization_id = session.organization_id
    if organization_id:
        selected = next((row for row in memberships if row.organization_id == organization_id), None)
        if selected is None:
            raise HTTPException(403, "Organization access denied")
    elif len(memberships) == 1:
        selected = memberships[0]
    else:
        raise HTTPException(409, "Organization selection required")

    await set_request_context(db, organization_id=selected.organization_id)
    role = await db.get(Role, selected.role_id)
    organization = await db.get(Organization, selected.organization_id)
    if not role or not organization or not organization.active or role.organization_id != selected.organization_id:
        raise HTTPException(403, "Organization role is invalid")

    if session is not None:
        moment = datetime.now(timezone.utc)
        if passive != "1":
            result = await db.execute(touch_statement(session.id, user.id, moment))
            if result.rowcount != 1:
                await db.execute(revoke_statement(session.id, user.id, moment))
                await db.commit()
                raise HTTPException(401, "Session expired or revoked — sign in again")
            await db.commit()

    actor = bind_member_context(user, selected.organization_id, role.id, role.system_name)
    work_id = request.headers.get("X-Work-Account-ID") if request is not None else None
    if not work_id:
        return actor
    if actor.role != "owner" or session is None or work_id == actor.id or len(work_id) > 36:
        raise HTTPException(403, "Only the owner may switch to an active representative work account")
    target = await refresh_member_authorization(db, work_id)
    if target.role != "rep":
        raise HTTPException(403, "Select an active representative work account")
    # Audit the authenticated human independently of the effective work identity.
    # Store route templates, never request bodies, query strings or personal mail.
    route = getattr(request.scope.get("route"), "path", "CRM API")
    audit = ActivityEvent(actor_user_id=actor.id, event_type="work_account_access",
        summary="Owner accessed representative work account",
        metadata_json={"effective_user_id": target.id, "method": request.method, "route": route})
    db.add(audit)
    await db.commit()
    db.info["work_account_audit_id"] = audit.id
    await set_request_context(db, user_id=target.id, work_account_actor_id=actor.id)
    target._forge_work_actor_id = actor.id
    target._forge_work_actor_version = actor.token_version or 0
    target._forge_session = session
    return target


def bind_member_context(user: User, organization_id: str,
                                  role_id: str, role_name: str) -> User:
    """Bind the effective organization role without changing the stored user role."""
    if role_name not in {"owner", "rep"}:
        raise HTTPException(403, "Organization role requires migration")
    set_committed_value(user, "role", role_name)
    user._forge_organization_id = organization_id
    user._forge_role_id = role_id
    return user


async def owner_only(user: User = Depends(current_user)) -> User:
    if user.role != "owner":
        raise HTTPException(403, "Owner access required")
    return user


def active_members(db: AsyncSession, *, include_deactivated: bool = False):
    """One authoritative active-membership query for owner operations."""
    organization_id = db.info.get("organization_id")
    if not organization_id:
        raise HTTPException(403, "No active CRM organization is configured")
    query = (select(User, Role.system_name)
            .join(OrganizationMembership, OrganizationMembership.user_id == User.id)
            .join(Role, Role.id == OrganizationMembership.role_id)
            .join(Organization, Organization.id == OrganizationMembership.organization_id)
            .where(OrganizationMembership.organization_id == organization_id,
                   OrganizationMembership.active.is_(True),
                   Organization.active.is_(True), Role.organization_id == organization_id,
                   Role.system_name.in_(("owner", "rep"))))
    return query if include_deactivated else query.where(User.active.is_(True))


async def require_active_member(db: AsyncSession, user_id: str, *, include_deactivated: bool = False) -> User:
    query = (active_members(db, include_deactivated=include_deactivated).with_only_columns(User).where(User.id == user_id)
             .with_for_update(of=(User, OrganizationMembership))
             .execution_options(populate_existing=True))
    target = await db.scalar(query)
    if target is None:
        raise HTTPException(404, "User not found")
    return target


async def refresh_member_authorization(db: AsyncSession, user_id: str) -> User:
    """Resolve a deferred action's principal in the already-bound tenant, not a cached global role."""
    query = (active_members(db).with_only_columns(User, Role.id, Role.system_name)
             .where(User.id == user_id)
             .execution_options(populate_existing=True))
    rows = (await db.execute(query)).all()
    if len(rows) != 1:
        raise HTTPException(403, "Active organization membership required")
    user, role_id, role_name = rows[0]
    return bind_member_context(user, db.info["organization_id"], role_id, role_name)


async def require_lead_access(db: AsyncSession, user: User, lead_reference: str | None, *, for_update: bool = False) -> Lead | None:
    if not lead_reference:
        return None
    query = select(Lead).where(or_(Lead.id == lead_reference, Lead.external_id == lead_reference))
    if for_update:
        query = query.with_for_update().execution_options(populate_existing=True)
    lead = await db.scalar(query)
    if not lead:
        return None
    if not await lead_accessible(db, user, lead):
        raise HTTPException(404, "Lead not found")
    return lead


async def require_phone_recipient_access(db: AsyncSession, user: User, lead_id: str | None, number: str, *, validate_identity: bool = False) -> Lead | None:
    lead = await require_lead_access(db, user, lead_id)
    contact_lead = await resolve_lead_by_contact(db, "phone", number)
    if contact_lead and not await lead_accessible(db, user, contact_lead):
        raise HTTPException(404, "Lead not found")
    if validate_identity:
        if lead_id and lead is None:
            raise HTTPException(404, "Lead not found")
        if lead and contact_lead and lead.id != contact_lead.id:
            raise HTTPException(422, "Selected phone number belongs to a different lead")
    return lead or contact_lead
