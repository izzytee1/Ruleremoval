"""Provision an owner and matching membership using an explicitly authorized DB administrator.
For this handoff, only disposable localhost *_test databases are accepted.
The privileged URL is used only by this provisioning process, never by the running API.
"""
import argparse
import asyncio
import re
from datetime import datetime, timezone
from getpass import getpass
from urllib.parse import urlsplit


def is_test_database(url: str) -> bool:
    try:
        p = urlsplit(url)
        return (p.scheme == 'postgresql+asyncpg' and p.hostname in {'localhost', '127.0.0.1'}
                and bool(re.fullmatch(r'/[A-Za-z0-9_]+_test', p.path))
                and not p.query and not p.fragment and (p.port is None or 1 <= p.port <= 65535)
                and not any(c.isspace() or ord(c) < 32 for c in url))
    except ValueError:
        return False


async def provision_owner(admin_url, username, email, name, password, organization_slug='crm', replace_existing_username=None):
    """Single owner provisioning path for both the CLI and one-time installer."""
    from forge_backend.core.config import settings
    if settings.env != 'development' or not is_test_database(settings.database_url):
        raise SystemExit('Owner setup is restricted to local development CRM databases ending in _test')
    if not is_test_database(admin_url):
        raise SystemExit('Unsafe administrator URL; no connection made')
    runtime, admin = urlsplit(settings.database_url), urlsplit(admin_url)
    if (runtime.hostname, runtime.port or 5432, runtime.path) != (admin.hostname, admin.port or 5432, admin.path):
        raise SystemExit('Administrator URL must point to the same local test database as the API')
    from sqlalchemy import func, or_, select, text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from forge_backend.core.security import hash_password
    from forge_backend.models import User, Organization, OrganizationMembership, Role, CrmSession
    if not (3 <= len(username) <= 80 and 1 <= len(email) <= 320 and '@' in email and 1 <= len(name) <= 120 and 12 <= len(password) <= 200):
        raise SystemExit('Invalid username, email, display name or password length')
    engine = create_async_engine(admin_url, echo=False, hide_parameters=True)
    try:
        async with AsyncSession(engine) as db, db.begin():
            if not await db.scalar(text('SELECT rolsuper FROM pg_roles WHERE rolname=current_user')):
                raise SystemExit('Use the disposable migration administrator for this one-time provisioning step')
            org = await db.scalar(select(Organization).where(Organization.slug == organization_slug, Organization.active.is_(True)))
            if org is None:
                raise SystemExit('No active migrated organization with that slug')
            roles = (await db.scalars(select(Role).where(Role.organization_id == org.id, Role.system_name == 'owner'))).all()
            if len(roles) != 1:
                raise SystemExit('Expected exactly one Owner role; verify migrations')
            owners = (await db.scalars(select(User).join(OrganizationMembership, OrganizationMembership.user_id == User.id)
                .where(OrganizationMembership.organization_id == org.id, OrganizationMembership.role_id == roles[0].id,
                       OrganizationMembership.active.is_(True)).with_for_update(of=User))).all()
            if owners:
                if len(owners) != 1 or not replace_existing_username or owners[0].username.lower() != replace_existing_username.lower():
                    raise SystemExit('An owner already exists. To transfer that account explicitly, use --replace-existing-owner with its exact username.')
                user = owners[0]
                if await db.scalar(select(OrganizationMembership.organization_id).where(OrganizationMembership.user_id == user.id,
                        OrganizationMembership.organization_id != org.id, OrganizationMembership.active.is_(True)).limit(1)):
                    raise SystemExit('Existing owner belongs to another organization; no changes made')
                if await db.scalar(select(User.id).where(User.id != user.id, or_(func.lower(User.email) == email, func.lower(User.username) == username))):
                    raise SystemExit('Username or email already exists; no account changed')
                user.username, user.email, user.display_name = username, email, name
                user.password_hash, user.active = hash_password(password), True
                user.profile_completed_at = datetime.now(timezone.utc)
                from sqlalchemy import update
                await db.execute(update(CrmSession).where(CrmSession.user_id == user.id, CrmSession.revoked_at.is_(None))
                                 .values(revoked_at=datetime.now(timezone.utc)))
            else:
                if replace_existing_username:
                    raise SystemExit('No matching owner exists; no account changed')
                if await db.scalar(select(User.id).where(or_(func.lower(User.email) == email, func.lower(User.username) == username))):
                    raise SystemExit('Username or email already exists; no account changed')
                user = User(username=username, email=email, display_name=name, role='owner',
                            password_hash=hash_password(password), profile_completed_at=datetime.now(timezone.utc))
                db.add(user)
                await db.flush()
                db.add(OrganizationMembership(organization_id=org.id, user_id=user.id, role_id=roles[0].id))
        print('Test owner and organization membership created. Sign in through the CRM.')
    finally:
        await engine.dispose()


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--organization-slug', default='crm')
    parser.add_argument('--replace-existing-owner', metavar='CURRENT_USERNAME', help='Explicitly transfer the one existing owner; preserves its user ID and history')
    args = parser.parse_args()
    admin_url = getpass('Disposable test database administrator URL (hidden): ').strip()
    username = input('Owner username [ben]: ').strip().lower() or 'ben'
    email = input('Owner email: ').strip().lower()
    name = input('Display name [Ben]: ').strip() or 'Ben'
    password = getpass('Owner password (12+ characters): ')
    if password != getpass('Confirm password: '):
        raise SystemExit('Passwords did not match')
    if args.replace_existing_owner and input('Type TRANSFER to replace the existing owner login: ').strip() != 'TRANSFER':
        raise SystemExit('Transfer cancelled')
    await provision_owner(admin_url, username, email, name, password, args.organization_slug, args.replace_existing_owner)


if __name__ == '__main__':
    asyncio.run(main())
