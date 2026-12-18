"""Real PostgreSQL forced-RLS and durable reservation qualification.

Opt in using IPHONELINK_TEST_POSTGRES_URL pointing at a disposable loopback
PostgreSQL database ending in _test, with the shipping migrations applied.
This does not qualify Supabase Auth or Storage services.
"""
import asyncio
import os
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from forge_backend.services.outbound_reservations import reserve_outbound_send, record_outbound_send


@pytest.fixture(scope="module")
def postgres():
    url = os.environ.get("IPHONELINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("Disposable PostgreSQL URL not supplied; run the documented PostgreSQL gate")
    parsed = urlsplit(url)
    if parsed.hostname not in {"127.0.0.1", "localhost"} or not parsed.path.endswith("_test"):
        pytest.fail("PostgreSQL qualification requires a disposable loopback _test database")
    role = "qualify_" + uuid4().hex[:12]
    password = uuid4().hex
    async def setup():
        admin = await asyncpg.connect(url)
        try:
            assert await admin.fetchval("SELECT to_regclass('public.outbound_reservations')")
            await admin.execute(f'CREATE ROLE {role} LOGIN PASSWORD \'{password}\' NOSUPERUSER NOBYPASSRLS')
            await admin.execute(f'GRANT USAGE ON SCHEMA public TO {role}')
            await admin.execute(f'GRANT SELECT, INSERT, UPDATE(state) ON public.outbound_reservations TO {role}')
        finally:
            await admin.close()
    asyncio.run(setup())
    # Generated local credentials are never written into reports or source.
    netloc = f"{role}:{password}@{parsed.hostname}:{parsed.port or 5432}"
    restricted = parsed._replace(netloc=netloc).geturl()
    tenant = "qualify-" + uuid4().hex[:20]
    yield restricted, tenant
    async def cleanup():
        admin = await asyncpg.connect(url)
        try:
            await admin.execute('DELETE FROM public.outbound_reservations WHERE organization_id = $1', tenant)
            await admin.execute(f'DROP OWNED BY {role}')
            await admin.execute(f'DROP ROLE {role}')
        finally:
            await admin.close()
    asyncio.run(cleanup())


def run(postgres, scenario):
    async def work():
        connection = await asyncpg.connect(postgres[0])
        try:
            return await scenario(connection, postgres[1])
        finally:
            await connection.close()
    return asyncio.run(work())


async def context(connection, tenant):
    await connection.execute("SELECT set_config('app.organization_id', $1, false)", tenant)


async def insert(connection, tenant, key):
    await connection.execute("""INSERT INTO public.outbound_reservations
        (organization_id, operation_key, scope, parent_id, item_id, channel, state, created_at)
        VALUES ($1, $2, 'manual', 'actor', 'request', 'sms', 'reserved', now())""", tenant, key)


def test_restricted_role_and_forced_rls(postgres):
    async def scenario(c, tenant):
        role = await c.fetchrow('SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname=current_user')
        assert not role['rolsuper'] and not role['rolbypassrls']
        row = await c.fetchrow("SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid='public.outbound_reservations'::regclass")
        assert row['relrowsecurity'] and row['relforcerowsecurity']
    run(postgres, scenario)


def test_missing_context_cannot_insert(postgres):
    async def scenario(c, tenant):
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await insert(c, tenant, uuid4().hex)
    run(postgres, scenario)


def test_cross_tenant_read_and_write_denied(postgres):
    async def scenario(c, tenant):
        key = uuid4().hex
        await context(c, tenant)
        await insert(c, tenant, key)
        await context(c, 'another-tenant')
        assert await c.fetchval('SELECT count(*) FROM public.outbound_reservations WHERE operation_key=$1', key) == 0
        assert await c.execute("UPDATE public.outbound_reservations SET state='recorded' WHERE operation_key=$1", key) == 'UPDATE 0'
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await insert(c, tenant, uuid4().hex)
    run(postgres, scenario)


def test_identity_and_delete_privileges_denied(postgres):
    async def scenario(c, tenant):
        await context(c, tenant)
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await c.execute('DELETE FROM public.outbound_reservations')
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await c.execute("UPDATE public.outbound_reservations SET organization_id='another-tenant'")
    run(postgres, scenario)


def test_two_connections_compete_for_one_key(postgres):
    async def scenario(c, tenant):
        key = uuid4().hex
        async def contender():
            other = await asyncpg.connect(postgres[0])
            try:
                await context(other, tenant)
                try:
                    await insert(other, tenant, key)
                    return True
                except asyncpg.UniqueViolationError:
                    return False
            finally:
                await other.close()
        outcomes = await asyncio.gather(*(contender() for _ in range(12)))
        assert sum(outcomes) == 1
    run(postgres, scenario)


def test_shipping_service_survives_rollback_and_reconnect(postgres):
    async def scenario(c, tenant):
        engine = create_async_engine(postgres[0].replace('postgresql://', 'postgresql+asyncpg://', 1))
        key = uuid4().hex
        try:
            async with AsyncSession(engine, info={'organization_id': tenant}) as business:
                assert await reserve_outbound_send(business, key=key, channel='sms', scope='manual', parent_id='actor', item_id='request')
                await record_outbound_send(business, key=key)
                await business.rollback()
            await engine.dispose()
            async with AsyncSession(engine, info={'organization_id': tenant}) as restarted:
                assert not await reserve_outbound_send(restarted, key=key, channel='sms', scope='manual', parent_id='actor', item_id='request')
            await context(c, tenant)
            assert await c.fetchval('SELECT state FROM public.outbound_reservations WHERE operation_key=$1', key) == 'reserved'
        finally:
            await engine.dispose()
    run(postgres, scenario)


def test_recorded_send_still_rejects_key_reuse(postgres):
    async def scenario(c, tenant):
        engine = create_async_engine(postgres[0].replace('postgresql://', 'postgresql+asyncpg://', 1))
        key = uuid4().hex
        try:
            async with AsyncSession(engine, info={'organization_id': tenant}) as business:
                assert await reserve_outbound_send(business, key=key, channel='email', scope='manual', parent_id='actor', item_id='request')
                await record_outbound_send(business, key=key)
                await business.commit()
                assert not await reserve_outbound_send(business, key=key, channel='email', scope='manual', parent_id='actor', item_id='request')
            await context(c, tenant)
            assert await c.fetchval('SELECT state FROM public.outbound_reservations WHERE operation_key=$1', key) == 'recorded'
        finally:
            await engine.dispose()
    run(postgres, scenario)


def test_manual_independent_keys_and_replay_after_restart(postgres):
    from types import SimpleNamespace
    from fastapi import HTTPException
    from forge_backend.api.router import reserve_manual_send

    async def scenario(c, tenant):
        url = postgres[0].replace('postgresql://', 'postgresql+asyncpg://', 1)
        engine = create_async_engine(url)
        actor = SimpleNamespace(id='actor-' + uuid4().hex[:16])
        keys = [uuid4().hex for _ in range(12)]

        async def reserve(key, channel='email', user=actor):
            async with AsyncSession(engine, info={'organization_id': tenant}) as business:
                try:
                    return await reserve_manual_send(business, user, channel, key, private=(channel == 'email'))
                except HTTPException as exc:
                    assert exc.status_code == 409
                    return None
        try:
            outcomes = await asyncio.gather(*(reserve(keys[0]) for _ in range(12)))
            assert sum(result is not None for result in outcomes) == 1
            await engine.dispose()
            engine = create_async_engine(url)
            assert await reserve(keys[0]) is None
            assert all(await asyncio.gather(*(reserve(key) for key in keys[1:])))
            assert await reserve(keys[0], 'sms')
            assert await reserve(keys[0], user=SimpleNamespace(id='another-actor'))
            await context(c, tenant)
            rows = await c.fetch("SELECT operation_key, parent_id, item_id, sender_mailbox_id, provider_message_id FROM outbound_reservations WHERE organization_id=$1 AND channel='email' AND scope='manual' AND parent_id=item_id", tenant)
            assert len(rows) >= 13 and all(row['sender_mailbox_id'] is None and row['provider_message_id'] is None and row['parent_id'] == row['operation_key'][:36] for row in rows)
            assert all(row['operation_key'] not in keys for row in rows)
        finally:
            await engine.dispose()
    run(postgres, scenario)
