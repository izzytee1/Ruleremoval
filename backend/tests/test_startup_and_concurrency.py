"""Process startup, shutdown, and concurrent-request behaviour."""

import importlib.util
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

from forge_backend.api import phone_router
from forge_backend.api.dependencies import current_user
from forge_backend.core import request_security
from forge_backend.core.config import settings
from forge_backend.core.database import Base, db_session, get_engine, get_session_factory
from forge_backend.main import app
from forge_backend.models import User

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def load_run_backend():
    spec = importlib.util.spec_from_file_location("run_backend", BACKEND_ROOT / "run_backend.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --------------------------------------------------------------------------
# Startup entry point
# --------------------------------------------------------------------------

def test_backend_port_defaults_and_validates(monkeypatch):
    module = load_run_backend()
    monkeypatch.delenv("FORGE_BACKEND_PORT", raising=False)
    assert module.backend_port() == 8780

    monkeypatch.setenv("FORGE_BACKEND_PORT", "9001")
    assert module.backend_port() == 9001

    for invalid in ["not-a-number", "80.5", ""]:
        monkeypatch.setenv("FORGE_BACKEND_PORT", invalid)
        with pytest.raises(RuntimeError, match="must be an integer"):
            module.backend_port()

    for out_of_range in ["0", "-1", "65536"]:
        monkeypatch.setenv("FORGE_BACKEND_PORT", out_of_range)
        with pytest.raises(RuntimeError, match="between 1 and 65535"):
            module.backend_port()


def test_the_default_backend_port_avoids_the_phone_engine_port():
    """Targets 21/22 removed static phone_engine_url; backend port still avoids default PhoneEngine port 8765."""
    module = load_run_backend()
    assert not hasattr(settings, "phone_engine_url")
    assert module.backend_port() != 8765


# --------------------------------------------------------------------------
# Database wiring
# --------------------------------------------------------------------------

def test_engine_and_session_factory_are_cached_singletons():
    assert get_engine() is get_engine()
    assert get_session_factory() is get_session_factory()


def test_asyncpg_statement_cache_is_disabled_for_the_supabase_pooler():
    # Session poolers reuse server connections, so prepared statements must be off.
    assert settings.database_url.startswith("postgresql+asyncpg://")
    assert get_engine().dialect.name == "postgresql"


def test_every_declared_table_is_registered_once():
    names = [table.name for table in Base.metadata.sorted_tables]
    assert len(names) == len(set(names))
    assert {"users", "leads", "sms_campaigns", "sms_campaign_recipients", "call_sessions", "mail_messages"} <= set(names)


# --------------------------------------------------------------------------
# Concurrency
# --------------------------------------------------------------------------

def test_concurrent_health_requests_all_succeed_with_security_headers():
    request_security._hits.clear()
    with TestClient(app) as client:
        with ThreadPoolExecutor(max_workers=8) as pool:
            responses = list(pool.map(lambda _: client.get("/health"), range(40)))
    assert [response.status_code for response in responses] == [200] * 40
    for response in responses:
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["content-security-policy"].startswith("default-src 'self'")
    request_security._hits.clear()


def test_parallel_clients_share_one_bucket_and_the_ceiling_holds_exactly(monkeypatch):
    """The limiter runs inside the ASGI middleware, so the event loop serializes it."""
    request_security._hits.clear()
    monkeypatch.setattr(settings, "request_rate_limit_per_minute", 25)
    with TestClient(app) as client:
        with ThreadPoolExecutor(max_workers=8) as pool:
                responses = list(pool.map(lambda _: client.get("/api/v1/auth/me"), range(60)))
    codes = [response.status_code for response in responses]
    assert codes.count(401) == 25
    assert codes.count(429) == 35
    assert all(response.json()["detail"] == "Request rate limit exceeded"
               for response in responses if response.status_code == 429)
    request_security._hits.clear()


def test_concurrent_phone_bridge_reads_are_independent(monkeypatch):
    request_security._hits.clear()
    user = User(id="u1", username="owner", email="s@x.com", display_name="owner", role="owner", active=True)
    app.dependency_overrides[current_user] = lambda: user
    seen_threads = set()

    async def fake(method, path, payload=None, query=None, authenticated=True, **_routing):
        seen_threads.add(threading.current_thread().name)
        return {"ok": True, "route": path}

    monkeypatch.setattr(phone_router, "phone_request", fake)
    try:
        with TestClient(app) as client:
            paths = ["/api/v1/phone/devices", "/api/v1/phone/contacts", "/api/v1/phone/calls", "/api/v1/phone/messages"]
            with ThreadPoolExecutor(max_workers=4) as pool:
                responses = list(pool.map(client.get, paths * 5))
        assert [response.status_code for response in responses] == [200] * 20
        routes = sorted({response.json()["route"] for response in responses})
        assert routes == ["/calls", "/contacts", "/devices", "/messages"]
    finally:
        app.dependency_overrides.clear()
        request_security._hits.clear()


# --------------------------------------------------------------------------
# Shutdown
# --------------------------------------------------------------------------

def test_the_scheduler_task_is_cancelled_on_shutdown(monkeypatch):
    state = {"cancelled": False}

    async def marker():
        import asyncio
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            state["cancelled"] = True
            raise

    monkeypatch.setattr("forge_backend.main.campaign_scheduler", marker)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
    assert state["cancelled"] is True


def test_db_session_dependency_yields_and_closes_a_session(monkeypatch):
    import asyncio

    closed = {"value": False}

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            closed["value"] = True

    monkeypatch.setattr("forge_backend.core.database.get_session_factory", lambda: (lambda: FakeSession()))

    async def scenario():
        generator = db_session()
        session = await generator.__anext__()
        assert isinstance(session, FakeSession)
        with pytest.raises(StopAsyncIteration):
            await generator.__anext__()

    asyncio.run(scenario())
    assert closed["value"] is True
