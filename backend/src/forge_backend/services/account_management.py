"""Canonical CRM account provisioning. Callers must authorize the operation."""
from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from uuid import uuid4
from forge_backend.core.database import set_request_context
from forge_backend.models import ActivityEvent, OrganizationMembership, Role, User


async def provision_account(db, actor, *, username, email, display_name, password_hash, role_name):
    org = actor._forge_organization_id
    roles = (await db.scalars(select(Role).where(Role.organization_id == org, Role.system_name == role_name))).all()
    default_name = "Owner" if role_name == "owner" else "Representative"
    role = next((r for r in roles if r.name == default_name), None)
    if role is None and len(roles) == 1:
        role = roles[0]
    if role is None:
        # A clean local database may contain only the first owner role. Create
        # the canonical representative role during the first account creation so
        # account creation does not depend on an out-of-band seed row.
        role = Role(id=str(uuid4()), organization_id=org,
                    name=default_name, system_name=role_name)
        db.add(role)
        await db.flush()
    # New identities do not yet have a membership. The system flag is confined
    # to this owner-authorized insert; tenant scope is restored before audit.
    await set_request_context(db, system_job=True)
    try:
        if await db.scalar(select(User.id).where(or_(func.lower(User.username) == username, func.lower(User.email) == email))):
            raise HTTPException(409, "Username or email already exists")
        row = User(username=username, email=email, display_name=display_name, password_hash=password_hash,
                   role=role_name, profile_completed_at=None)
        db.add(row)
        try:
            await db.flush()
        except IntegrityError:
            await db.rollback()
            raise HTTPException(409, "Username or email already exists") from None
        db.add(OrganizationMembership(organization_id=org, user_id=row.id, role_id=role.id, active=True))
        await db.flush()
    finally:
        await set_request_context(db, organization_id=org, system_job=False)
    db.add(ActivityEvent(actor_user_id=actor.id, event_type="user_created", summary=f"Created {row.role} account for {row.display_name}", metadata_json={"user_id": row.id, "role": row.role}))
    return row


def change_password(db, actor, target, password_hash):
    # User's existing before_update hook increments token_version, invalidating
    # every old bearer/cookie session, including sessions in other organizations.
    target.password_hash = password_hash
    db.add(ActivityEvent(actor_user_id=actor.id, event_type="password_reset", summary=f"Reset password for {target.display_name}", metadata_json={"user_id": target.id}))
