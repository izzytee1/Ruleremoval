"""Isolated validation gate checks; no real database or network is used."""
import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import sys

import pytest

CHECKER = Path(__file__).resolve().parents[2] / 'tools' / 'check-validation-environment.py'
SPEC = importlib.util.spec_from_file_location('validation_environment', CHECKER)
checker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(checker)
KEYS = ('IPHONELINK_TEST_POSTGRES_URL', 'IPHONELINK_ROUTE_POSTGRES_URL')
URL = 'postgresql://tester:synthetic-secret@127.0.0.1:5432/forge_test'


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    checker.problems.clear()
    for key in KEYS:
        monkeypatch.setenv(key, URL)
    yield
    checker.problems.clear()


def test_missing_route_url_blocks_without_connecting(monkeypatch):
    monkeypatch.delenv(KEYS[1])
    connect = AsyncMock()
    monkeypatch.setitem(sys.modules, 'asyncpg', SimpleNamespace(connect=connect))
    asyncio.run(checker.check_postgres(True))
    assert KEYS[1] in checker.problems[0]
    connect.assert_not_awaited()


@pytest.mark.parametrize('unsafe', [
    'postgresql://tester:secret@production.example/forge_test',
    'postgresql://tester:secret@localhost/production',
    'postgresql://tester:secret@localhost/forge_test?host=production.example',
    'postgresql://tester:secret@localhost:99999/forge_test',
    'sqlite:///forge_test',
])
def test_unsafe_database_urls_are_rejected(monkeypatch, unsafe):
    monkeypatch.setenv(KEYS[0], unsafe)
    connect = AsyncMock()
    monkeypatch.setitem(sys.modules, 'asyncpg', SimpleNamespace(connect=connect))
    asyncio.run(checker.check_postgres(True))
    assert checker.problems and 'secret' not in ' '.join(checker.problems)
    connect.assert_not_awaited()


def test_connection_failure_is_reported_without_credentials(monkeypatch):
    connect = AsyncMock(side_effect=ConnectionRefusedError(URL))
    monkeypatch.setitem(sys.modules, 'asyncpg', SimpleNamespace(connect=connect))
    asyncio.run(checker.check_postgres(False))
    assert len(checker.problems) == 2
    assert all('ConnectionRefusedError' in p and 'synthetic-secret' not in p for p in checker.problems)


def connection(**overrides):
    row = dict(db='forge_test', server_version=160005, rolsuper=False, rolcreatedb=True, rolcreaterole=True)
    row.update(overrides)
    versions = [{'version': path.stem.split('_', 1)[0]} for path in sorted((checker.ROOT / 'supabase/migrations').glob('*.sql'))]
    return SimpleNamespace(fetchrow=AsyncMock(return_value=row), fetchval=AsyncMock(return_value=True),
                           fetch=AsyncMock(return_value=versions), close=AsyncMock())


def test_valid_database_passes_and_connections_close(monkeypatch):
    db = connection()
    connect = AsyncMock(return_value=db)
    monkeypatch.setitem(sys.modules, 'asyncpg', SimpleNamespace(connect=connect))
    asyncio.run(checker.check_postgres(True))
    assert not checker.problems
    assert connect.await_count == db.close.await_count == 2
    db.fetch.assert_awaited_once_with('SELECT version FROM supabase_migrations.schema_migrations')
    assert db.fetchval.await_count == 12


def test_wrong_database_version_permissions_and_missing_rls_block(monkeypatch):
    db = connection(db='unexpected', server_version=150000, rolcreatedb=False, rolcreaterole=False)
    db.fetchval.return_value = False
    monkeypatch.setitem(sys.modules, 'asyncpg', SimpleNamespace(connect=AsyncMock(return_value=db)))
    asyncio.run(checker.check_postgres(True))
    errors = ' '.join(checker.problems)
    for expected in ('does not match', 'PostgreSQL 16', 'CREATEDB', 'CREATEROLE', 'forced RLS'):
        assert expected in errors
    assert db.close.await_count == 2
