import json
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from forge_backend.api import phone_router
from forge_backend.api.dependencies import current_user
from forge_backend.core.database import db_session
from forge_backend.main import app
from forge_backend.models import User
from forge_backend.services.phone_engine import PhoneEngineError


@pytest.fixture()
def client():
    user = User(id="test-user", username="owner", email="owner@example.com", display_name="owner", role="owner", active=True)
    app.dependency_overrides[current_user] = lambda: user
    async def unused_db():
        yield None
    app.dependency_overrides[db_session] = unused_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.mark.parametrize(
    "method,path,request_kwargs,expected_engine",
    [
        ("GET", "/api/v1/phone/health", {}, ("GET", "/health", None, None, False)),
        ("GET", "/api/v1/phone/devices", {}, ("GET", "/devices", None, None, True)),
        ("POST", "/api/v1/phone/devices/refresh", {}, ("POST", "/refresh-devices", None, None, True)),
        ("GET", "/api/v1/phone/messages?limit=17", {}, ("GET", "/messages", None, {"limit": 17}, True)),
        ("POST", "/api/v1/phone/messages/refresh?limit=19", {"json": {"device_mode": "device:abc"}}, ("POST", "/refresh-inbox", None, {"limit": 19, "device": "device:abc"}, True)),
        ("GET", "/api/v1/phone/contacts", {}, ("GET", "/contacts", None, None, True)),
        ("POST", "/api/v1/phone/contacts/refresh", {"json": {"device_mode": "selected"}}, ("POST", "/refresh-contacts", None, {"device": "selected"}, True)),
        ("GET", "/api/v1/phone/calls", {}, ("GET", "/calls", None, None, True)),
        ("POST", "/api/v1/phone/calls/refresh", {"json": {"device_mode": "round-robin"}}, ("POST", "/refresh-calls", None, {"device": "round-robin"}, True)),
    ],
)
def test_every_phone_read_route_maps_to_engine(client, monkeypatch, method, path, request_kwargs, expected_engine):
    calls = []

    async def fake_phone_request(engine_method, engine_path, payload=None, query=None, **routing):
        calls.append((engine_method, engine_path, payload, query))
        expected_route = {"user_id": "test-user"}
        if query and query.get("device") == "device:abc":
            expected_route["shared_device"] = True
            assert routing == expected_route
            return {"ok": True, "route": engine_path, "deviceId": "abc", "messages": []}
        assert routing == expected_route
        return {"ok": True, "route": engine_path}

    monkeypatch.setattr(phone_router, "phone_request", fake_phone_request)
    response = client.request(method, path, **request_kwargs)
    assert response.status_code == 200
    assert calls == [expected_engine[:4]]


def test_phone_engine_false_result_becomes_bad_gateway(client, monkeypatch):
    async def fake_phone_request(*_args, **_kwargs):
        return {"ok": False, "error": "device unavailable"}
    monkeypatch.setattr(phone_router, "phone_request", fake_phone_request)
    response = client.get("/api/v1/phone/devices")
    assert response.status_code == 502


def test_phone_engine_connection_error_becomes_service_unavailable(client, monkeypatch):
    async def fake_phone_request(*_args, **_kwargs):
        raise PhoneEngineError("Phone engine is unavailable")
    monkeypatch.setattr(phone_router, "phone_request", fake_phone_request)
    response = client.get("/api/v1/phone/devices")
    assert response.status_code == 503


def test_phone_client_sends_a_scoped_relay_command(monkeypatch):
    from forge_backend.services import phone_engine
    from forge_backend.services.bridge_registry import BridgeRegistry
    from forge_backend.services import bridge_registry

    async def scenario():
        registry = BridgeRegistry("phone")
        monkeypatch.setattr(bridge_registry, "phone_bridges", registry)
        monkeypatch.setattr(bridge_registry, "_organization_id", lambda *_: "org")
        relay = registry.manager_for("rep", "org")
        relay.connection_authorized = AsyncMock(return_value=True)
        received = []
        async def send_text(raw):
            envelope = json.loads(raw)
            received.append(envelope)
            await relay.dispatch_incoming(json.dumps({"id": envelope["id"], "status": 200,
                "body": {"ok": True, "acceptedByPhone": True}}))
        socket = SimpleNamespace(accept=AsyncMock(), send_text=send_text)
        await relay.accept(socket)
        result = await phone_engine.phone_request("POST", "/send-sms",
            {"phone": "2125550100", "message": "hello"}, {"device": "selected"}, user_id="rep")
        assert result == {"ok": True, "acceptedByPhone": True}
        assert received[0]["path"] == "/send-sms"
        assert received[0]["method"] == "POST"
        assert received[0]["query"] == {"device": "selected"}
        assert received[0]["body"] == {"phone": "2125550100", "message": "hello"}
        relay.connection_authorized.assert_awaited_once()
        with pytest.raises(PhoneEngineError):
            await phone_engine.phone_request("GET", "/health", user_id="another-rep")
        await relay.release(socket)
    asyncio.run(scenario())


def test_rep_phone_health_uses_own_authenticated_bridge(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    request = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(phone_router, "phone_request", request)
    asyncio.run(phone_router.phone_health(SimpleNamespace(id="rep", role="rep")))
    assert request.await_args.kwargs == {"user_id": "rep"}


def test_known_disconnected_phone_never_falls_back(monkeypatch):
    import asyncio
    from forge_backend.services import phone_engine, campaign_engine
    from forge_backend.services.bridge_registry import phone_bridges
    from unittest.mock import AsyncMock
    monkeypatch.setattr(campaign_engine, "get_phone_devices", AsyncMock(return_value=[{"id": "abc", "connected": True, "owner_user_id": "rep"}]))
    monkeypatch.setattr(phone_bridges, "relay_for_user", lambda *_: None)
    with pytest.raises(PhoneEngineError, match="requested phone bridge is disconnected"):
        asyncio.run(phone_engine.phone_request("POST", "/call", {"deviceMode": "device:abc"}, user_id="rep"))
