"""Authentication through the actual migrated PostgreSQL policies and a restricted role."""
import asyncio
import os
from uuid import uuid4

import asyncpg
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from forge_backend.core.config import settings
from forge_backend.core.database import db_session
from forge_backend.core.security import hash_password
from forge_backend.main import app
from forge_backend.models import Organization, OrganizationMembership, Role, User
from test_reservations import postgres  # share disposable-role setup and safety checks


@pytest.fixture(scope='module')
def identities(postgres):
    admin_url = os.environ['IPHONELINK_TEST_POSTGRES_URL']
    prefix = 'auth-' + uuid4().hex[:12]
    ids = {name: prefix + '-' + name for name in ['org-a', 'org-b', 'rep-a', 'rep-b', 'owner']}
    password = uuid4().hex
    role_name = postgres[0].split('://', 1)[1].split(':', 1)[0]
    async def seed():
        connection = await asyncpg.connect(admin_url)
        try:
            await connection.execute(f'GRANT SELECT ON public.users, public.organizations, public.roles, public.organization_memberships TO {role_name}')
            await connection.execute(f'GRANT SELECT, INSERT, UPDATE ON public.crm_sessions TO {role_name}')
            await connection.execute(f'GRANT UPDATE(owner_leads_private) ON public.organizations TO {role_name}')
            # The existing active-member row lock also locks the user record.
            await connection.execute(f'GRANT UPDATE(active) ON public.users TO {role_name}')
            await connection.execute(f'GRANT INSERT ON public.activity_events TO {role_name}')
        finally:
            await connection.close()
        engine = create_async_engine(admin_url.replace('postgresql://', 'postgresql+asyncpg://', 1), poolclass=NullPool)
        try:
            async with AsyncSession(engine) as session:
                for suffix in ['a', 'b']:
                    org = ids['org-' + suffix]
                    session.add(Organization(id=org, name=org, slug=org))
                await session.flush()
                for name, org_key, system_role in [('rep-a', 'org-a', 'rep'), ('rep-b', 'org-b', 'rep'), ('owner', 'org-a', 'owner')]:
                    user_id = ids[name]
                    session.add(User(id=user_id, username=user_id, email=user_id+'@example.test', display_name='Synthetic User', role=system_role, password_hash=hash_password(password)))
                    session.add(Role(id=user_id, organization_id=ids[org_key], name=user_id, system_name=system_role))
                await session.flush()
                for name, org_key in [('rep-a', 'org-a'), ('rep-b', 'org-b'), ('owner', 'org-a')]:
                    session.add(OrganizationMembership(organization_id=ids[org_key], user_id=ids[name], role_id=ids[name]))
                await session.commit()
        finally:
            await engine.dispose()
    asyncio.run(seed())
    yield ids, password
    async def cleanup():
        c = await asyncpg.connect(admin_url)
        try:
            await c.execute('DELETE FROM public.activity_events WHERE actor_user_id=ANY($1::varchar[])', [ids[k] for k in ['rep-a', 'rep-b', 'owner']])
            await c.execute('DELETE FROM public.users WHERE id=ANY($1::varchar[])', [ids[k] for k in ['rep-a', 'rep-b', 'owner']])
            await c.execute('DELETE FROM public.organizations WHERE id=ANY($1::varchar[])', [ids['org-a'], ids['org-b']])
        finally:
            await c.close()
    asyncio.run(cleanup())


@pytest.fixture
def auth_client(postgres, identities, monkeypatch):
    monkeypatch.setattr(settings, 'auth_backend', 'crm')
    engine = create_async_engine(postgres[0].replace('postgresql://', 'postgresql+asyncpg://', 1), poolclass=NullPool)
    async def restricted_db():
        async with AsyncSession(engine, expire_on_commit=False) as session:
            yield session
    app.dependency_overrides[db_session] = restricted_db
    try:
        with TestClient(app, base_url='https://testserver') as client:
            yield client
    finally:
        app.dependency_overrides.clear()
        asyncio.run(engine.dispose())


def login(client, identities, name='rep-a'):
    ids, password = identities
    response = client.post('/api/v1/auth/login', json={'username': ids[name], 'password': password})
    assert response.status_code == 200
    return response.json()['token']


def test_anonymous_is_denied_under_real_rls(auth_client):
    assert auth_client.get('/api/v1/auth/me').status_code == 401


def test_two_tenants_sign_in_with_correct_roles(auth_client, identities):
    for name, role in [('rep-a', 'rep'), ('rep-b', 'rep'), ('owner', 'owner')]:
        token = login(auth_client, identities, name)
        response = auth_client.get('/api/v1/auth/me', headers={'Authorization': 'Bearer '+token})
        assert response.status_code == 200
        assert response.json()['id'] == identities[0][name]
        assert response.json()['role'] == role


def test_cross_tenant_header_is_denied(auth_client, identities):
    token = login(auth_client, identities)
    response = auth_client.get('/api/v1/auth/me', headers={'Authorization': 'Bearer '+token, 'X-Organization-ID': identities[0]['org-b']})
    assert response.status_code == 403


def test_logout_revokes_bearer_and_parent_linked_helper(auth_client, identities):
    token = login(auth_client, identities)
    headers = {'Authorization': 'Bearer '+token}
    helper = auth_client.get('/api/v1/auth/voice-helper-token', headers=headers)
    assert helper.status_code == 200
    helper_headers = {'Authorization': 'Bearer '+helper.json()['token']}
    assert auth_client.post('/api/v1/auth/logout', headers=headers).status_code == 200
    assert auth_client.get('/api/v1/auth/me', headers=headers).status_code == 401
    assert auth_client.get('/api/v1/auth/me', headers=helper_headers).status_code == 401


def test_sessions_revoke_independently(auth_client, identities):
    first, second = login(auth_client, identities), login(auth_client, identities)
    assert first != second
    assert auth_client.post('/api/v1/auth/logout', headers={'Authorization': 'Bearer '+first}).status_code == 200
    assert auth_client.get('/api/v1/auth/me', headers={'Authorization': 'Bearer '+first}).status_code == 401
    assert auth_client.get('/api/v1/auth/me', headers={'Authorization': 'Bearer '+second}).status_code == 200


def test_rep_cannot_change_owner_policy(auth_client, identities):
    token = login(auth_client, identities)
    response = auth_client.put('/api/v1/auth/lead-visibility', headers={'Authorization': 'Bearer '+token}, json={'owner_leads_private': True})
    assert response.status_code == 403


def test_owner_can_change_and_restore_lead_privacy(auth_client, identities):
    token = login(auth_client, identities, 'owner')
    headers = {'Authorization': 'Bearer '+token}
    endpoint = '/api/v1/auth/lead-visibility'
    initial = auth_client.get(endpoint, headers=headers)
    assert initial.status_code == 200
    assert initial.json() == {'owner_leads_private': False}
    try:
        changed = auth_client.put(endpoint, headers=headers, json={'owner_leads_private': True})
        assert changed.status_code == 200
        assert auth_client.get(endpoint, headers=headers).json() == {'owner_leads_private': True}
    finally:
        restored = auth_client.put(endpoint, headers=headers, json={'owner_leads_private': False})
        assert restored.status_code == 200


def test_outbound_pause_is_isolated_between_organizations(postgres, identities):
    from forge_backend.core.database import set_request_context
    from forge_backend.services.sending_policy import check_send_allowed, get_policy

    async def scenario():
        admin = await asyncpg.connect(os.environ["IPHONELINK_TEST_POSTGRES_URL"])
        role_name = postgres[0].split("://", 1)[1].split(":", 1)[0]
        try:
            await admin.execute(f"GRANT SELECT, INSERT, UPDATE ON public.sending_policy TO {role_name}")
        finally:
            await admin.close()
        engine = create_async_engine(postgres[0].replace("postgresql://", "postgresql+asyncpg://", 1), poolclass=NullPool)
        try:
            async with AsyncSession(engine, expire_on_commit=False) as first:
                await set_request_context(first, organization_id=identities[0]["org-a"])
                policy = await get_policy(first)
                assert policy.outbound_paused is False
                await first.commit()
                async with AsyncSession(engine, expire_on_commit=False) as writer:
                    await set_request_context(writer, organization_id=identities[0]["org-a"])
                    current = await get_policy(writer, for_update=True)
                    current.outbound_paused = True
                    await writer.commit()
                for channel in ("call", "sms", "whatsapp", "email"):
                    hold = await check_send_allowed(first, channel=channel, lead=None)
                    assert hold.kind == "organization_paused"
            async with AsyncSession(engine, expire_on_commit=False) as second:
                await set_request_context(second, organization_id=identities[0]["org-b"])
                assert (await get_policy(second)).outbound_paused is False
                assert await check_send_allowed(second, channel="sms", lead=None) is None
                await second.commit()
        finally:
            await engine.dispose()

    asyncio.run(scenario())

def test_voice_permission_migration_preserves_existing_default_roles(postgres):
    async def scenario():
        connection = await asyncpg.connect(os.environ["IPHONELINK_TEST_POSTGRES_URL"])
        try:
            roles = await connection.fetch("""
                SELECT r.system_name FROM public.roles r
                JOIN public.role_permissions rp ON rp.role_id = r.id
                JOIN public.permissions p ON p.id = rp.permission_id
                WHERE r.organization_id = '00000000-0000-4000-8000-000000000001'
                  AND p.key = 'voice.use'
            """)
            assert sorted(row["system_name"] for row in roles) == ["rep", "rep", "owner"]
        finally:
            await connection.close()

    asyncio.run(scenario())


def test_voice_relay_requires_live_tenant_grant(auth_client, identities, monkeypatch):
    from forge_backend.api import voice_agent_router

    calls = []
    monkeypatch.setattr(voice_agent_router, "_groq_key", lambda: "synthetic-test-key")

    def transcription(*args):
        calls.append("transcribe")
        return "test audio"

    def chat(*args):
        calls.append("chat")
        return {"choices": [{"message": {"content": "test reply"}}]}

    async def command(*args, **kwargs):
        calls.append("command")
        return {"reply": "test command"}

    monkeypatch.setattr(voice_agent_router, "_whisper", transcription)
    monkeypatch.setattr(voice_agent_router, "_groq_post", chat)
    monkeypatch.setattr(voice_agent_router, "run_voice_command", command)
    token = login(auth_client, identities)
    headers = {"Authorization": "Bearer " + token}
    requests = [
        ("/groq/transcribe", {"audio_wav_b64": "UklGRg=="}),
        ("/groq/chat", {"messages": [{"role": "user", "content": "test"}]}),
        ("/command", {"text": "test"}),
    ]
    role_id = identities[0]["rep-a"]

    async def set_grant(enabled):
        connection = await asyncpg.connect(os.environ["IPHONELINK_TEST_POSTGRES_URL"])
        try:
            if enabled:
                await connection.execute("""
                    INSERT INTO public.role_permissions (role_id, permission_id)
                    SELECT $1, id FROM public.permissions WHERE key = 'voice.use'
                    ON CONFLICT DO NOTHING
                """, role_id)
            else:
                await connection.execute("""
                    DELETE FROM public.role_permissions
                    WHERE role_id = $1 AND permission_id IN (
                        SELECT id FROM public.permissions WHERE key = 'voice.use'
                    )
                """, role_id)
        finally:
            await connection.close()

    try:
        for suffix, payload in requests:
            response = auth_client.post("/api/v1/voice-agent" + suffix, headers=headers, json=payload)
            assert response.status_code == 403
            assert response.json()["detail"] == "Permission required: voice.use"
        assert calls == []
        asyncio.run(set_grant(True))
        for suffix, payload in requests:
            response = auth_client.post("/api/v1/voice-agent" + suffix, headers=headers, json=payload)
            assert response.status_code == 200
        assert calls == ["transcribe", "chat", "command"]
        asyncio.run(set_grant(False))
        for suffix, payload in requests:
            response = auth_client.post("/api/v1/voice-agent" + suffix, headers=headers, json=payload)
            assert response.status_code == 403
        assert calls == ["transcribe", "chat", "command"]
    finally:
        asyncio.run(set_grant(False))



def test_legacy_admin_role_migrated_in_place_and_privileges_removed(postgres):
    async def scenario():
        connection = await asyncpg.connect(os.environ["IPHONELINK_TEST_POSTGRES_URL"])
        try:
            legacy_id = "00000000-0000-4000-8000-000000000012"
            role = await connection.fetchrow("SELECT system_name, name FROM public.roles WHERE id=$1", legacy_id)
            assert role["system_name"] == "rep"
            assert role["name"].startswith("Representative (migrated ")
            grants = await connection.fetch("""SELECT p.key FROM public.role_permissions rp
                JOIN public.permissions p ON p.id=rp.permission_id WHERE rp.role_id=$1""", legacy_id)
            assert {row["key"] for row in grants} == {
                "leads.read", "leads.write", "email.read", "email.send", "email.connect", "calls.make", "sms.send", "whatsapp.send", "scanner.use", "scanner.scan", "scanner.review", "scanner.commit",
                "campaigns.read", "activity.read", "notifications.read", "voice.use", "cascade.use", "ai.drafts.use",
            }
            assert not await connection.fetchval("SELECT EXISTS(SELECT 1 FROM public.roles WHERE system_name='admin')")
            assert not await connection.fetchval("SELECT EXISTS(SELECT 1 FROM public.users WHERE role='admin')")
        finally:
            await connection.close()

    asyncio.run(scenario())

def test_owner_rep_migration_preserves_memberships_and_revokes_affected_sessions(postgres):
    """Replay the actual migration against a legacy fixture inside a rolled-back
    transaction in the disposable migration database, never a live database."""
    from pathlib import Path
    from urllib.parse import urlsplit

    url = os.environ["IPHONELINK_TEST_POSTGRES_URL"]
    parsed = urlsplit(url)
    assert parsed.hostname in {"localhost", "127.0.0.1"} and parsed.path.endswith("_test")
    migration = (Path(__file__).resolve().parents[3] / "supabase/migrations/20261128020000_forge_owner_rep_roles.sql").read_text()
    # Keep the migration's own transaction inside the test's rollback boundary.
    sql = migration.split("begin;", 1)[1].rsplit("commit;", 1)[0]

    async def scenario():
        connection = await asyncpg.connect(url)
        transaction = connection.transaction()
        await transaction.start()
        ids = [str(uuid4()) for _ in range(7)]
        org, legacy_user, rep_user, legacy_role, rep_role, legacy_session, rep_session = ids
        try:
            await connection.execute("ALTER TABLE public.roles DROP CONSTRAINT ck_role_system_name")
            await connection.execute("ALTER TABLE public.roles ADD CONSTRAINT ck_role_system_name CHECK (system_name IN ('owner','admin','rep'))")
            await connection.execute("ALTER TABLE public.users DROP CONSTRAINT ck_users_owner_rep_role")
            await connection.execute("INSERT INTO public.organizations (id,name,slug) VALUES ($1,$1,$1)", org)
            for user_id, role_id, name, system_role, session_id in [
                (legacy_user, legacy_role, "Administrator", "admin", legacy_session),
                (rep_user, rep_role, "Representative", "rep", rep_session),
            ]:
                await connection.execute("INSERT INTO public.users (id,username,email,display_name,role,active,created_at,token_version,password_hash) VALUES ($1,$1,$2,$1,$3,true,now(),7,'')", user_id, user_id+"@example.test", system_role)
                await connection.execute("INSERT INTO public.roles (id,organization_id,name,system_name) VALUES ($1,$2,$3,$4)", role_id, org, name, system_role)
                await connection.execute("INSERT INTO public.organization_memberships (organization_id,user_id,role_id) VALUES ($1,$2,$3)", org, user_id, role_id)
                await connection.execute("INSERT INTO public.role_permissions(role_id,permission_id) SELECT $1,id FROM public.permissions WHERE key IN ('leads.read','organization.manage')", role_id)
                await connection.execute("INSERT INTO public.crm_sessions(id,user_id,organization_id,expires_at,last_activity_at) VALUES ($1,$2,$3,now()+interval '1 hour',now())", session_id, user_id, org)
            await connection.execute(sql)
            for user_id, role_id, session_id, revoked in [
                (legacy_user, legacy_role, legacy_session, True),
                (rep_user, rep_role, rep_session, False),
            ]:
                row = await connection.fetchrow("""SELECT u.role,u.token_version,m.role_id,m.active,r.system_name,s.revoked_at
                    FROM public.users u JOIN public.organization_memberships m ON m.user_id=u.id
                    JOIN public.roles r ON r.id=m.role_id JOIN public.crm_sessions s ON s.user_id=u.id
                    WHERE u.id=$1 AND m.organization_id=$2 AND s.id=$3""", user_id, org, session_id)
                assert row["role"] == row["system_name"] == "rep"
                assert row["role_id"] == role_id and row["active"]
                assert row["token_version"] == (8 if revoked else 7)
                assert (row["revoked_at"] is not None) == revoked
                keys = await connection.fetch("""SELECT p.key FROM public.role_permissions rp
                    JOIN public.permissions p ON p.id=rp.permission_id WHERE rp.role_id=$1""", role_id)
                assert {r["key"] for r in keys} == ({"leads.read"} if revoked else {"leads.read","organization.manage"})
        finally:
            await transaction.rollback()
            await connection.close()

    asyncio.run(scenario())

def test_rep_permissions_defaults_overrides_revocation_and_tenant_isolation(auth_client, identities):
    ids, _ = identities
    owner = {"Authorization": "Bearer " + login(auth_client, identities, "owner")}
    rep = {"Authorization": "Bearer " + login(auth_client, identities, "rep-a")}
    other = {"Authorization": "Bearer " + login(auth_client, identities, "rep-b")}
    path = "/api/v1/command/permissions"
    mine = "/api/v1/me/permissions"

    def save(headers, choices, revision, user_id=None):
        return auth_client.put(path, headers=headers, json={
            "user_id": user_id, "expected_revision": revision, "choices": choices})

    def keys(headers):
        response = auth_client.get(mine, headers=headers)
        assert response.status_code == 200, response.text
        return set(response.json()["effective"])

    initial = auth_client.get(path, headers=owner)
    assert initial.status_code == 200, initial.text
    assert {row["user_id"] for row in initial.json()["members"]} == {ids["rep-a"]}
    assert auth_client.get(path, headers=rep).status_code == 403
    assert save(rep, {"voice.use": True}, 0).status_code == 403
    assert save(owner, {"organization.manage": True}, 0).status_code == 422
    assert save(owner, {"voice.use": True}, 0, ids["rep-b"]).status_code == 404
    assert save(owner, {"voice.use": True}, 0, ids["owner"]).status_code == 404
    assert "voice.use" not in keys(rep) and "voice.use" not in keys(other)
    try:
        changed = save(owner, {"voice.use": True}, 0)
        assert changed.status_code == 200, changed.text
        assert changed.json()["rules"]["revision"] == 1
        assert changed.json()["rules"]["updated_by"] == ids["owner"]
        assert "voice.use" in keys(rep)
        assert "voice.use" not in keys(other)
        assert save(owner, {"voice.use": False}, 0).status_code == 409
        personal = save(owner, {"voice.use": False}, 0, ids["rep-a"])
        assert personal.status_code == 200, personal.text
        assert "voice.use" not in keys(rep)
        denied = auth_client.post("/api/v1/voice-agent/groq/transcribe", headers=rep, json={"audio_wav_b64": "UklGRg=="})
        assert denied.status_code == 403
        assert auth_client.get(path, headers=owner).json()["members"][0]["rules"]["choices"] == {"voice.use": False}
        restored = save(owner, {}, 1, ids["rep-a"])
        assert restored.status_code == 200, restored.text
        assert "voice.use" in keys(rep)
        orgs = auth_client.get("/api/v1/auth/organizations", headers=rep)
        assert orgs.status_code == 200
        assert "voice.use" in orgs.json()[0]["permissions"]
    finally:
        # Restore the original authorization state for subsequent tests.
        connection_url = os.environ["IPHONELINK_TEST_POSTGRES_URL"]
        async def reset():
            connection = await asyncpg.connect(connection_url)
            try:
                # Audit records remain available for fixture cleanup.
                await connection.execute("UPDATE public.organizations SET permission_rules='{}' WHERE id=$1", ids["org-a"])
                await connection.execute("UPDATE public.organization_memberships SET permission_rules='{}' WHERE organization_id=$1 AND user_id=$2", ids["org-a"], ids["rep-a"])
            finally:
                await connection.close()
        asyncio.run(reset())


def test_mca_learning_actual_rls_and_append_only(postgres, identities):
    """Run only on the existing disposable loopback database, with migrations applied."""
    ids, _ = identities
    role = postgres[0].split('://', 1)[1].split(':', 1)[0]
    async def flow():
        admin = await asyncpg.connect(os.environ['IPHONELINK_TEST_POSTGRES_URL'])
        connection = None
        try:
            state = await admin.fetchrow("SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid='public.mca_learning_events'::regclass")
            assert state['relrowsecurity'] and state['relforcerowsecurity']
            await admin.execute(f'GRANT SELECT, INSERT ON public.mca_learning_events TO {role}')
            connection = await asyncpg.connect(postgres[0])
            sql = "INSERT INTO public.mca_learning_events(organization_id,originator_name,originator_id,revision,decision,funder_name,reviewed_by_user_id) VALUES($1,'synthetic ach','ABC1234567',1,'confirmed_mca','synthetic funder',$2)"
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await connection.execute(sql,ids['org-a'],ids['rep-a'])
            await connection.execute("SELECT set_config('app.organization_id',$1,false),set_config('app.user_id',$2,false)",ids['org-a'],ids['rep-a'])
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await connection.execute(sql,ids['org-a'],ids['rep-b'])
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await connection.execute(sql,ids['org-b'],ids['rep-a'])
            await connection.execute(sql,ids['org-a'],ids['rep-a'])
            assert await connection.fetchval('SELECT count(*) FROM public.mca_learning_events') == 1
            with pytest.raises(asyncpg.UniqueViolationError):
                await connection.execute(sql,ids['org-a'],ids['rep-a'])
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await connection.execute("UPDATE public.mca_learning_events SET funder_name='tampered'")
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await connection.execute('DELETE FROM public.mca_learning_events')
            await connection.execute("SELECT set_config('app.organization_id',$1,false),set_config('app.user_id',$2,false)",ids['org-b'],ids['rep-b'])
            assert await connection.fetchval('SELECT count(*) FROM public.mca_learning_events') == 0
        finally:
            if connection: await connection.close()
            await admin.execute('DELETE FROM public.mca_learning_events WHERE organization_id=ANY($1::varchar[])',[ids['org-a'],ids['org-b']])
            await admin.close()
    asyncio.run(flow())


def test_background_member_resolution_uses_validated_actor_only(postgres, identities):
    """Real forced RLS: worker identity must remain tenant-bound and live."""
    from sqlalchemy import text
    from forge_backend.api.dependencies import refresh_member_authorization
    from forge_backend.core.database import set_request_context
    from fastapi import HTTPException
    ids, _ = identities

    async def scenario():
        admin = await asyncpg.connect(os.environ['IPHONELINK_TEST_POSTGRES_URL'])
        engine = create_async_engine(postgres[0].replace('postgresql://', 'postgresql+asyncpg://', 1), poolclass=NullPool)
        try:
            async with AsyncSession(engine, expire_on_commit=False) as db:
                await set_request_context(db, organization_id=ids['org-a'])
                actor = await refresh_member_authorization(db, ids['rep-a'])
                assert actor.id == ids['rep-a'] and actor.role == 'rep'
                assert actor._forge_organization_id == ids['org-a']
                assert not db.info.get('user_id')
                assert not await db.scalar(text("SELECT nullif(current_setting('app.user_id',true),'')"))
                with pytest.raises(HTTPException) as error:
                    await refresh_member_authorization(db, ids['rep-b'])
                assert error.value.status_code == 403
                await db.commit()
                await admin.execute("UPDATE public.organization_memberships SET active=false WHERE organization_id=$1 AND user_id=$2", ids['org-a'], ids['rep-a'])
                with pytest.raises(HTTPException) as revoked:
                    await refresh_member_authorization(db, ids['rep-a'])
                assert revoked.value.status_code == 403
                assert not db.info.get('user_id')
        finally:
            await admin.execute("UPDATE public.organization_memberships SET active=true WHERE organization_id=$1 AND user_id=$2", ids['org-a'], ids['rep-a'])
            await admin.close()
            await engine.dispose()

    asyncio.run(scenario())
