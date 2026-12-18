"""Create the first CRM owner in an empty, disposable local *_test database.

This developer-only tool reads the administrator URL and password interactively.
It cannot be used against the existing or a remote database.
"""
import argparse
import asyncio
import re
from datetime import datetime, timezone
from getpass import getpass
from urllib.parse import urlsplit

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from forge_backend.core.security import hash_password
from forge_backend.models import Organization, OrganizationMembership, Role, User


def check_url(url: str) -> None:
    parsed = urlsplit(url)
    if (parsed.scheme != 'postgresql+asyncpg' or parsed.hostname not in {'localhost', '127.0.0.1'}
            or not re.fullmatch(r'/[A-Za-z0-9_]+_test', parsed.path)
            or parsed.query or parsed.fragment):
        raise ValueError('A disposable local PostgreSQL database ending in _test is required')


async def bootstrap(url: str, *, organization: str, slug: str, username: str, email: str, name: str, password: str) -> None:
    check_url(url)
    if not (organization and slug and username and name and '@' in email and 12 <= len(password) <= 200):
        raise ValueError('Organization, slug, username, email, display name and a password of at least 12 characters are required')
    engine = create_async_engine(url, hide_parameters=True)
    try:
        async with AsyncSession(engine) as db, db.begin():
            if not await db.scalar(text('SELECT rolsuper FROM pg_roles WHERE rolname=current_user')):
                raise ValueError('Use the disposable database administrator for bootstrap')
            if await db.scalar(select(func.count()).select_from(Organization)) or await db.scalar(select(func.count()).select_from(User)):
                raise ValueError('Bootstrap requires an empty database')
            org = Organization(name=organization, slug=slug)
            db.add(org)
            await db.flush()
            owner_role = Role(organization_id=org.id, name='Owner', system_name='owner')
            rep_role = Role(organization_id=org.id, name='Representative', system_name='rep')
            db.add_all([owner_role, rep_role])
            await db.flush()
            owner = User(username=username, email=email, display_name=name, role='owner',
                         password_hash=hash_password(password), profile_completed_at=datetime.now(timezone.utc))
            db.add(owner)
            await db.flush()
            db.add(OrganizationMembership(organization_id=org.id, user_id=owner.id, role_id=owner_role.id))
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    url = getpass('Disposable test administrator URL: ')
    organization = input('Organization name: ').strip()
    slug = input('Organization slug: ').strip()
    username = input('Owner username: ').strip()
    email = input('Owner email: ').strip()
    name = input('Owner display name: ').strip()
    password = getpass('Owner password: ')
    if password != getpass('Confirm password: '):
        raise SystemExit('Passwords do not match')
    asyncio.run(bootstrap(url, organization=organization, slug=slug, username=username, email=email, name=name, password=password))
    print('Test organization and owner created.')


if __name__ == '__main__':
    main()
