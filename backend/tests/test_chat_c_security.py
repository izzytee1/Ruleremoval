"""Focused Chat C regressions. No external service or database is contacted.

Mocked DB/provider boundaries exercise decisions only; the real RLS gate is
separate in tests/postgres.
"""
import asyncio
import importlib.util
import io
import json
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException, Response
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from forge_backend.api import auth_router, dependencies
from forge_backend.core import crypto, database, request_security
from forge_backend.core.config import Settings, settings
from forge_backend.core.tenant_context import current_organization_id
from forge_backend.main import app
from forge_backend.models import Organization, OrganizationMembership, Role, User
from forge_backend.services import object_storage

ROOT = Path(__file__).resolve().parents[2]


def run(coro):
    return asyncio.run(coro)


def tool(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'tools' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('origin', ['null', 'https://untrusted.invalid', 'http://127.0.0.1:5173.evil.invalid'])
@pytest.mark.parametrize('method', ['POST', 'PUT', 'PATCH', 'DELETE'])
def test_untrusted_origin_rejected_by_real_http_middleware(origin, method):
    # The guard must reject before auth, DB or route lookup.
    with TestClient(app) as client:
        response = client.request(method, '/api/v1/auth/login', headers={'Origin': origin})
    assert response.status_code == 403
    assert response.json()['detail'] == 'Request origin is not allowed'


@pytest.mark.parametrize('headers', [
    {'content-length': '12', 'content-type': 'application/jsonx'},
    {'content-length': '12', 'content-type': 'multipart/form-datax'},
    {'transfer-encoding': 'chunked', 'content-type': 'text/plain'},
    {'transfer-encoding': 'chunked'},
    {'content-type': 'text/plain'},
])
def test_unsupported_types_cannot_bypass_body_guard(headers):
    with pytest.raises(HTTPException) as error:
        request_security.enforce_json_content_type(SimpleNamespace(method='POST', headers=headers))
    assert error.value.status_code == 415


@pytest.mark.parametrize('headers', [
    {'content-length': '10', 'content-type': 'Application/JSON; charset=utf-8'},
    {'transfer-encoding': 'chunked', 'content-type': 'multipart/form-data; boundary=x'},
    {'content-length': '0'}, {},
])
def test_approved_origin_and_native_clients_keep_existing_body_formats(headers):
    for extra in ({}, {'origin': settings.origin_list[0]}):
        request_security.enforce_json_content_type(SimpleNamespace(method='POST', headers={**headers, **extra}))


def test_cross_site_fetch_without_origin_is_denied_but_tracking_read_stays_available():
    headers = {'sec-fetch-site': 'cross-site'}
    with pytest.raises(HTTPException) as error:
        request_security.enforce_json_content_type(SimpleNamespace(method='POST', headers=headers))
    assert error.value.status_code == 403
    request_security.enforce_json_content_type(SimpleNamespace(method='GET', headers=headers))


@pytest.mark.parametrize('origin', ['null', 'https://*.example.test', 'https://example.test/path',
                                  'https://user@example.test', 'https://example.test?x=y',
                                  'https://example.test:99999', 'https://example.test/'])
def test_configuration_rejects_non_exact_origins(origin):
    with pytest.raises(ValidationError):
        Settings(allowed_origins=origin)


@pytest.mark.parametrize('token', ['synthetic-provider-token', 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.invalid', ''])
def test_alternate_login_token_cannot_bind_a_crm_identity(monkeypatch, token):
    context = AsyncMock()
    monkeypatch.setattr(dependencies, 'set_request_context', context)
    db = SimpleNamespace(get=AsyncMock(), scalar=AsyncMock(), commit=AsyncMock())
    with pytest.raises(HTTPException) as error:
        run(dependencies.identity_user('Bearer ' + token, db, None))
    assert error.value.status_code == 401
    context.assert_not_awaited()
    db.get.assert_not_awaited()
    db.scalar.assert_not_awaited()
    db.commit.assert_not_awaited()


@pytest.mark.parametrize('mode', ['supabase', 'legacy'])
def test_alternate_login_configuration_is_rejected(mode):
    with pytest.raises(ValidationError):
        Settings(auth_backend=mode)


@pytest.mark.parametrize('user', [None, User(active=False, password_hash='stored'), User(active=True, password_hash='')])
def test_invalid_login_still_performs_password_work_off_event_loop(monkeypatch, user):
    monkeypatch.setattr(settings, 'auth_backend', 'crm')
    monkeypatch.setattr(auth_router, 'set_request_context', AsyncMock())
    caller = threading.get_ident()
    seen = []
    def verify(password, stored):
        seen.append((threading.get_ident(), stored))
        return False
    monkeypatch.setattr(auth_router, 'verify_password', verify)
    db = SimpleNamespace(scalar=AsyncMock(return_value=user), commit=AsyncMock())
    with pytest.raises(HTTPException) as error:
        run(auth_router.login(auth_router.LoginIn(username='rep', password='test'), Response(), db))
    assert error.value.status_code == 401
    assert len(seen) == 1 and seen[0][0] != caller and seen[0][1] == auth_router._DUMMY_PASSWORD_HASH
    db.commit.assert_not_awaited()


@pytest.mark.parametrize('role_name', ['owner', 'rep'])
@pytest.mark.parametrize('existing_actor', ['', 'existing-actor'])
def test_member_lookup_preserves_validated_actor(role_name, existing_actor):
    engine = create_engine('sqlite:///:memory:')
    try:
        for model in (User, Organization, Role, OrganizationMembership):
            model.__table__.create(engine)
        with Session(engine) as session:
            session.add_all([Organization(id='org', name='Synthetic', slug='synthetic'),
                User(id='worker', username='worker', email='worker@example.test', display_name='Worker', role=role_name),
                Role(id='role', organization_id='org', system_name=role_name, name=role_name),
                OrganizationMembership(organization_id='org', user_id='worker', role_id='role')])
            session.commit()
            info = {'organization_id': 'org', 'user_id': existing_actor}
            db = SimpleNamespace(info=info, execute=AsyncMock(side_effect=session.execute))
            worker = run(dependencies.refresh_member_authorization(db, 'worker'))
            assert worker.id == 'worker' and worker.role == role_name
            assert worker._forge_organization_id == 'org'
            assert db.info == {'organization_id': 'org', 'user_id': existing_actor}
    finally:
        engine.dispose()


@pytest.mark.parametrize('failure', ['inactive_org', 'revoked_member', 'inactive_user', 'foreign_role', 'invalid_role_name', 'missing_role'])
@pytest.mark.parametrize('role_name', ['owner', 'rep'])
def test_member_cannot_use_revoked_membership_or_mismatched_role(failure, role_name):
    engine = create_engine('sqlite:///:memory:')
    try:
        for model in (User, Organization, Role, OrganizationMembership):
            model.__table__.create(engine)
        with Session(engine) as session:
            session.add_all([Organization(id='org', name='Synthetic', slug='synthetic', active=failure!='inactive_org'),
                User(id='worker', username='worker', email='worker@example.test', display_name='Worker', role=role_name, active=failure!='inactive_user'),
                OrganizationMembership(organization_id='org', user_id='worker', role_id='role', active=failure!='revoked_member')])
            if failure != 'missing_role':
                session.add(Role(id='role', organization_id='other' if failure=='foreign_role' else 'org', system_name='admin' if failure=='invalid_role_name' else role_name, name=role_name))
            session.commit()
            db = SimpleNamespace(info={'organization_id': 'org'}, execute=AsyncMock(side_effect=session.execute))
            with pytest.raises(HTTPException) as error:
                run(dependencies.refresh_member_authorization(db, 'worker'))
            assert error.value.status_code == 403
            assert db.info == {'organization_id': 'org'}
    finally:
        engine.dispose()


def test_tenant_binding_clears_broad_system_lookup():
    info = {'system_job': 'true'}
    session = SimpleNamespace(sync_session=SimpleNamespace(info=info), execute=AsyncMock())
    token = current_organization_id.set('')
    try:
        run(database.set_request_context(session, organization_id='tenant'))
        assert info['system_job'] == 'false'
        assert any(call.args[1] == {'setting_key': 'app.system_job', 'setting_value': 'false'} for call in session.execute.await_args_list)
    finally:
        current_organization_id.reset(token)


def test_duplicate_and_failed_local_upload_do_not_destroy_existing_file(tmp_path, monkeypatch):
    store = object_storage.LocalObjectStorage(str(tmp_path))
    store.put('document.pdf', io.BytesIO(b'original'), 'application/pdf')
    monkeypatch.setattr(settings, 'max_upload_bytes', 2)
    with pytest.raises(object_storage.StorageError, match='already exists'):
        store.put('document.pdf', io.BytesIO(b'new bytes'), 'application/pdf')
    assert (tmp_path / 'document.pdf').read_bytes() == b'original'
    with pytest.raises(object_storage.StorageError, match='upload limit'):
        store.put('oversized.pdf', io.BytesIO(b'123'), 'application/pdf')
    assert not (tmp_path / 'oversized.pdf').exists()
    if os.name != 'nt':
        assert (tmp_path / 'document.pdf').stat().st_mode & 0o077 == 0


def test_interrupted_local_file_read_leaves_no_partial_file(tmp_path):
    store = object_storage.LocalObjectStorage(str(tmp_path))
    source = Mock()
    source.read.side_effect = [b'first', OSError('synthetic read interruption')]
    with pytest.raises(OSError):
        store.put('interrupted.pdf', source, 'application/pdf')
    assert not (tmp_path / 'interrupted.pdf').exists()


def test_encryption_labels_and_wrong_key_do_not_cross_decrypt(monkeypatch):
    plain = 'synthetic confidential value'
    pii = crypto.encrypt_lead_pii(plain)
    mailbox = crypto.encrypt_secret(plain)
    api = crypto.encrypt_api_key(plain)
    assert len({pii, mailbox, api}) == 3 and plain not in pii + mailbox + api
    assert crypto.decrypt_lead_pii(pii) == crypto.decrypt_secret(mailbox) == crypto.decrypt_api_key(api) == plain
    assert crypto.decrypt_secret(pii) == crypto.decrypt_lead_pii(api) == crypto.decrypt_api_key(mailbox) == ''
    assert crypto.decrypt_secret('invalid-ciphertext') == ''
    monkeypatch.setattr(settings, 'secret_key', 'different-synthetic-key-' + 'x' * 32)
    assert crypto.decrypt_secret(mailbox) == crypto.decrypt_api_key(api) == crypto.decrypt_lead_pii(pii) == ''


def test_bootstrap_records_only_executed_migration_versions(monkeypatch):
    class Transaction:
        async def __aenter__(self): return self
        async def __aexit__(self, *_): return False
    ledger = []
    def record(sql, version):
        ledger.append({'version': version})
        return version
    db = SimpleNamespace(fetchrow=AsyncMock(return_value={'db': 'forge_test', 'version': 170000}),
                         fetchval=AsyncMock(side_effect=record),
                         fetch=AsyncMock(side_effect=lambda sql: list(ledger)), execute=AsyncMock(),
                         transaction=Mock(return_value=Transaction()), close=AsyncMock())
    monkeypatch.setitem(sys.modules, 'asyncpg', SimpleNamespace(connect=AsyncMock(return_value=db)))
    monkeypatch.setenv('IPHONELINK_TEST_POSTGRES_URL', 'postgresql://fixture@127.0.0.1/forge_test')
    run(tool('bootstrap-test-postgres').main())
    expected = sorted(p.stem.split('_', 1)[0] for p in (ROOT / 'supabase/migrations').glob('*.sql'))
    recorded = [call.args[1] for call in db.fetchval.await_args_list if 'INSERT INTO supabase_migrations' in call.args[0]]
    assert expected and recorded == expected and len(recorded) == len(set(recorded))
    db.close.assert_awaited_once()


def test_bootstrap_stops_before_recording_failed_migration(monkeypatch):
    class Transaction:
        async def __aenter__(self): return self
        async def __aexit__(self, *_): return False
    db = SimpleNamespace(fetchrow=AsyncMock(return_value={'db': 'forge_test', 'version': 170000}),
                         fetch=AsyncMock(return_value=[]), fetchval=AsyncMock(return_value=0),
                         execute=AsyncMock(side_effect=[None, None, RuntimeError('synthetic SQL failure')]),
                         transaction=Mock(return_value=Transaction()), close=AsyncMock())
    monkeypatch.setitem(sys.modules, 'asyncpg', SimpleNamespace(connect=AsyncMock(return_value=db)))
    monkeypatch.setenv('IPHONELINK_TEST_POSTGRES_URL', 'postgresql://fixture@127.0.0.1/forge_test')
    with pytest.raises(SystemExit, match='Migration blocked'):
        run(tool('bootstrap-test-postgres').main())
    assert not any('INSERT INTO supabase_migrations' in call.args[0] for call in db.fetchval.await_args_list)
    db.close.assert_awaited_once()


def test_gate_rejects_incomplete_migration_ledger(monkeypatch):
    checker = tool('check-validation-environment')
    url = 'postgresql://fixture@127.0.0.1/forge_test'
    for key in ('IPHONELINK_TEST_POSTGRES_URL', 'IPHONELINK_ROUTE_POSTGRES_URL'):
        monkeypatch.setenv(key, url)
    db = SimpleNamespace(fetchrow=AsyncMock(return_value={'db': 'forge_test', 'server_version': 170000,
        'rolsuper': True, 'rolcreatedb': True, 'rolcreaterole': True}), fetchval=AsyncMock(return_value=True),
        fetch=AsyncMock(return_value=[{'version': '20260803213000'}]), close=AsyncMock())
    monkeypatch.setitem(sys.modules, 'asyncpg', SimpleNamespace(connect=AsyncMock(return_value=db)))
    run(checker.check_postgres(True))
    assert len(checker.problems) == 1 and 'missing migrations:' in checker.problems[0]


@pytest.mark.parametrize('suffix', ['?host=external.invalid', '#fragment', '/other_test', '\n'])
def test_restore_disallows_url_options_before_connecting(monkeypatch, suffix):
    connect = AsyncMock()
    monkeypatch.setitem(sys.modules, 'asyncpg', SimpleNamespace(connect=connect))
    monkeypatch.setenv('IPHONELINK_TEST_POSTGRES_URL', 'postgresql://fixture@127.0.0.1/forge_test' + suffix)
    with pytest.raises(RuntimeError, match='disposable loopback'):
        run(tool('test-postgres-restore').main())
    connect.assert_not_awaited()


def test_restore_accepts_exact_source_migration_ledger(monkeypatch):
    versions = [dict(version=p.stem.split('_', 1)[0])
                for p in sorted((ROOT / 'supabase/migrations').glob('*.sql'))]
    assert versions
    db = SimpleNamespace(fetchrow=AsyncMock(return_value={'db': 'forge_test', 'version': 170000}),
                         fetch=AsyncMock(return_value=versions), close=AsyncMock())
    monkeypatch.setitem(sys.modules, 'asyncpg', SimpleNamespace(connect=AsyncMock(return_value=db)))
    monkeypatch.setenv('IPHONELINK_TEST_POSTGRES_URL', 'postgresql://fixture@127.0.0.1/forge_test')
    restore = tool('test-postgres-restore')
    run(restore.main())
    db.close.assert_awaited_once()
    db.fetch.return_value = versions[:-1]
    with pytest.raises(RuntimeError, match='ledger does not match'):
        run(restore.main())
    assert db.close.await_count == 2
