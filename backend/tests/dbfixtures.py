"""Real database fixtures for route and service tests.

SQLite supports lightweight local checks. The complete qualification uses
IPHONELINK_ROUTE_POSTGRES_URL: each fixture creates and removes its own
PostgreSQL database, preserving real transactions, constraints and locks.
Database.seed flushes referenced tables first, because the models deliberately
have no ORM relationships. Out-of-process providers remain isolated test doubles.

ORM-created route databases do not certify RLS. tests/postgres separately tests
the actual migrated schema through restricted roles with forced RLS.
"""

import asyncio
import os
import shutil
import tempfile
from uuid import uuid4
from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import event
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from forge_backend.core.database import Base

TEST_ORGANIZATION = "test-organization"


def utcnow():
    return datetime.now(timezone.utc)


class Database:
    """A throwaway SQLite or PostgreSQL database bound to the app's db_session."""

    def __init__(self, path):
        self.url = f"sqlite+aiosqlite:///{path}"
        self._engine = None
        self._admin_url = os.environ.get("IPHONELINK_ROUTE_POSTGRES_URL")
        self._database_name = None
        if self._admin_url:
            url = make_url(self._admin_url)
            if url.host not in {"127.0.0.1", "localhost"} or not (url.database or "").endswith("_test"):
                raise ValueError("Route tests require a disposable loopback _test PostgreSQL database")
            self._database_name = "forge_route_" + uuid4().hex + "_test"
            self.url = url.set(drivername="postgresql+asyncpg", database=self._database_name).render_as_string(hide_password=False)

    def _new_engine(self):
        # NullPool keeps every connection bound to the loop that opened it, so a
        # session created inside TestClient's loop never leaks into asyncio.run().
        engine = create_async_engine(self.url, poolclass=NullPool)
        if self._admin_url:
            return engine
        @event.listens_for(engine.sync_engine, "connect")
        def sqlite_request_context(connection, _record):
            # SQL request-context compatibility only. SQLite does not enforce
            # PostgreSQL RLS; the dedicated PostgreSQL tests must prove that.
            context = {}
            def set_config(key, value, _local):
                context[key] = value
                return value
            connection.create_function("set_config", 3, set_config)
        return engine

    def run(self, coroutine_factory):
        """Run a coroutine against the database on its own throwaway loop."""

        async def scenario():
            engine = self._new_engine()
            session_factory = async_sessionmaker(engine, expire_on_commit=False, info={"organization_id": TEST_ORGANIZATION})
            try:
                async with session_factory() as session:
                    return await coroutine_factory(session)
            finally:
                await engine.dispose()

        return asyncio.run(scenario())

    def seed(self, *rows):
        async def insert(session):
            # Models deliberately have no ORM relationships. Flush referenced
            # tables first so PostgreSQL sees valid fixture foreign keys.
            for table in Base.metadata.sorted_tables:
                matching = [row for row in rows if row.__table__ is table]
                if matching:
                    session.add_all(matching)
                    await session.flush()
            await session.commit()
            return [getattr(row, "id", None) for row in rows]

        return self.run(insert)

    def seed_identity(self, user, *, permissions=()):
        """Provision an explicit tenant membership for real authentication tests."""
        from forge_backend.models import Organization, OrganizationMembership, Role
        async def insert(session):
            if await session.get(Organization, TEST_ORGANIZATION) is None:
                session.add(Organization(id=TEST_ORGANIZATION, name="Test", slug="test"))
                await session.flush()
            role_id = f"test-role-{user.role}"
            if await session.get(Role, role_id) is None:
                session.add(Role(id=role_id, organization_id=TEST_ORGANIZATION,
                                 name=user.role, system_name=user.role))
                await session.flush()
            session.add(user)
            await session.flush()
            session.add(OrganizationMembership(organization_id=TEST_ORGANIZATION,
                                               user_id=user.id, role_id=role_id))
            await session.flush()
            await session.commit()
        self.run(insert)

    def create_schema(self):
        async def build():
            if self._admin_url:
                import asyncpg
                admin = await asyncpg.connect(self._admin_url)
                try:
                    await admin.execute(f'CREATE DATABASE "{self._database_name}"')
                finally:
                    await admin.close()
            engine = self._new_engine()
            try:
                async with engine.begin() as connection:
                    await connection.run_sync(Base.metadata.create_all)
            finally:
                await engine.dispose()

        asyncio.run(build())

    async def dependency(self):
        """Replacement for forge_backend.core.database.db_session."""
        if self._engine is None:
            self._engine = self._new_engine()
        session_factory = async_sessionmaker(self._engine, expire_on_commit=False, info={"organization_id": TEST_ORGANIZATION})
        async with session_factory() as session:
            yield session

    async def aclose(self):
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None

    async def drop_test_database(self):
        if self._admin_url:
            import asyncpg
            admin = await asyncpg.connect(self._admin_url)
            try:
                await admin.execute(f'DROP DATABASE "{self._database_name}" WITH (FORCE)')
            finally:
                await admin.close()


@contextmanager
def temporary_database():
    folder = tempfile.mkdtemp(prefix="forge-db-")
    database = Database(f"{folder}/forge.db")
    database.create_schema()
    try:
        yield database
    finally:
        if database._engine is not None:
            asyncio.run(database.aclose())
        asyncio.run(database.drop_test_database())
        shutil.rmtree(folder, ignore_errors=True)


def seed_campaign_rows(database, *rows):
    """Provision real identity/role grants for campaign service integration tests."""
    from forge_backend.models import User
    for row in rows:
        if isinstance(row, User):
            database.seed_identity(row, permissions=("campaigns.manage", "sms.send", "whatsapp.send"))
    database.seed(*(row for row in rows if not isinstance(row, User)))
