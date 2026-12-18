import os
import atexit
import tempfile
import shutil

_test_documents = tempfile.mkdtemp(prefix="iphonelink-test-documents-")
atexit.register(shutil.rmtree, _test_documents, ignore_errors=True)

# Tests must never use production connection strings or credentials, even if the
# private deployment .env is present in the checkout. All test settings are local.
for key in tuple(os.environ):
    if key.upper().startswith("FORGE_"):
        del os.environ[key]
os.environ.update({
    "FORGE_CONFIG_FILE": "",
    "FORGE_ENV": "test",
    "FORGE_DATABASE_URL": "postgresql+asyncpg://user:pass@127.0.0.1:5432/forge",
    "FORGE_STORAGE_BACKEND": "local",
    "FORGE_STORAGE_LOCAL_ROOT": _test_documents,
    "FORGE_PHONE_ENGINE_URL": "http://127.0.0.1:8765",
    "FORGE_SECRET_KEY": "test-secret-key-" + "x" * 32,
})

import pytest


def pytest_addoption(parser):
    parser.addoption('--require-postgres', action='store_true', help='Require isolated PostgreSQL for the full backend regression')


def pytest_sessionstart(session):
    if session.config.getoption('--require-postgres'):
        import subprocess
        import sys
        from pathlib import Path
        checker = Path(__file__).resolve().parents[2] / 'tools' / 'check-validation-environment.py'
        result = subprocess.run([sys.executable, str(checker), '--postgres-only', '--require-migrations'], check=False)
        if result.returncode:
            raise pytest.UsageError('PostgreSQL regression blocked: fix the database prerequisites; no SQLite fallback')


from forge_backend.core.request_security import _hits


@pytest.fixture(autouse=True)
def reset_rate_limiter():
    """The limiter is process-wide, so isolate every test from the one before."""
    _hits.clear()
    yield
    _hits.clear()


@pytest.fixture(autouse=True)
def isolate_background_workers(monkeypatch):
    """Run the real lifecycle without polling unrelated databases/providers."""
    from forge_backend import main
    async def no_background_tenants():
        return []
    monkeypatch.setattr(main, "active_organization_ids", no_background_tenants)
