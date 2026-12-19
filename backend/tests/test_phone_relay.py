"""Phone relay transport and authenticated routing checks."""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from forge_backend.api.dependencies import current_user, owner_only
from forge_backend.core.tenant_context import set_current_organization
from forge_backend.main import app
from forge_backend.models import User
from forge_backend.services import bridge_registry
from forge_backend.services.phone_relay import PhoneRelayError, PhoneRelayManager


class FakeWebSocket:
    """Enough of fastapi.WebSocket's surface for PhoneRelayManager, without a
    real connection: headers for auth, send_text to capture outbound frames,
    accept/close as no-ops."""

    def __init__(self, headers: dict[str, str] | None = None):
        self.headers = headers or {}
        self.sent: list[str] = []
        self.accepted = False
        self.closed_with: int | None = None

    async def accept(self):
        self.accepted = True

    async def close(self, code: int = 1000):
        self.closed_with = code

    async def send_text(self, text: str):
        self.sent.append(text)


# --------------------------------------------------------------------------
# PhoneRelayManager in isolation
# --------------------------------------------------------------------------

def test_send_command_round_trips_through_a_connected_socket():
    async def scenario():
        manager = PhoneRelayManager()
        socket = FakeWebSocket()
        manager._socket = socket

        task = asyncio.ensure_future(manager.send_command("call", "POST", body={"phone": "+12125550100"}))
        for _ in range(100):
            if socket.sent:
                break
            await asyncio.sleep(0.01)
        envelope = json.loads(socket.sent[0])
        assert envelope["path"] == "call"
        assert envelope["method"] == "POST"
        assert envelope["body"] == {"phone": "+12125550100"}

        await manager.dispatch_incoming(json.dumps({"id": envelope["id"], "status": 200, "body": {"ok": True, "status": "Call Started"}}))
        result = await task
        assert result == {"ok": True, "status": "Call Started"}

    asyncio.run(scenario())


def test_a_bridge_error_response_becomes_a_relay_error():
    async def scenario():
        manager = PhoneRelayManager()
        socket = FakeWebSocket()
        manager._socket = socket

        task = asyncio.ensure_future(manager.send_command("call", "POST"))
        for _ in range(100):
            if socket.sent:
                break
            await asyncio.sleep(0.01)
        envelope = json.loads(socket.sent[0])
        await manager.dispatch_incoming(json.dumps({"id": envelope["id"], "status": 502, "body": {"ok": False, "error": "No connected mobile phone device available."}}))

        with pytest.raises(PhoneRelayError, match="No connected mobile phone device"):
            await task

    asyncio.run(scenario())


def test_a_command_with_no_reply_times_out_rather_than_hanging_forever():
    async def scenario():
        manager = PhoneRelayManager()
        manager._socket = FakeWebSocket()
        with pytest.raises(PhoneRelayError, match="did not respond in time"):
            await manager.send_command("call", "POST", timeout=0.1)

    asyncio.run(scenario())


def test_sending_with_no_socket_connected_raises_immediately():
    async def scenario():
        manager = PhoneRelayManager()
        assert manager.connected is False
        with pytest.raises(PhoneRelayError, match="not connected"):
            await manager.send_command("devices", "GET")

    asyncio.run(scenario())


def test_a_disconnect_rejects_any_command_still_waiting_on_a_reply():
    async def scenario():
        manager = PhoneRelayManager()
        socket = FakeWebSocket()
        manager._socket = socket

        task = asyncio.ensure_future(manager.send_command("devices", "GET", timeout=5))
        for _ in range(100):
            if socket.sent:
                break
            await asyncio.sleep(0.01)
        await manager.release(socket)

        with pytest.raises(PhoneRelayError, match="disconnected"):
            await task

    asyncio.run(scenario())


def test_an_unrelated_second_connection_does_not_clear_the_first():
    async def scenario():
        manager = PhoneRelayManager()
        first = FakeWebSocket()
        manager._socket = first
        await manager.release(FakeWebSocket())  # some other, unrelated socket
        assert manager.connected is True

    asyncio.run(scenario())


def test_a_reconnect_replaces_the_stale_socket_and_closes_it():
    async def scenario():
        manager = PhoneRelayManager()
        stale = FakeWebSocket()
        await manager.accept(stale)
        assert manager._socket is stale
        assert stale.accepted is True

        fresh = FakeWebSocket()
        await manager.accept(fresh)
        assert manager._socket is fresh
        assert stale.closed_with == 4409

    asyncio.run(scenario())


def test_failed_handshake_does_not_replace_a_working_bridge():
    async def scenario():
        manager = PhoneRelayManager()
        first = FakeWebSocket()
        manager._socket = first
        second = FakeWebSocket()

        async def failed_accept():
            raise OSError("handshake failed")

        second.accept = failed_accept
        with pytest.raises(OSError, match="handshake failed"):
            await manager.accept(second)
        assert manager._socket is first
        assert first.closed_with is None

    asyncio.run(scenario())


def test_malformed_reply_does_not_break_an_in_flight_command():
    async def scenario():
        manager = PhoneRelayManager()
        socket = FakeWebSocket()
        manager._socket = socket
        task = asyncio.create_task(manager.send_command("devices", "GET"))
        await asyncio.sleep(0)
        request_id = json.loads(socket.sent[0])["id"]
        await manager.dispatch_incoming(json.dumps({"id": [request_id], "status": 200}))
        assert not task.done()
        await manager.dispatch_incoming(json.dumps({"id": request_id, "status": 200, "body": {"ok": True}}))
        assert (await task)["ok"] is True

    asyncio.run(scenario())


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client
    bridge_registry.phone_bridges.reset()


def test_connecting_without_a_token_is_refused(client):
    with pytest.raises(Exception):
        with client.websocket_connect("/api/v1/phone/relay"):
            pass
    assert not bridge_registry.phone_bridges.connected_relays("test-org")


def test_connecting_with_the_wrong_token_is_refused(client):
    with pytest.raises(Exception):
        with client.websocket_connect("/api/v1/phone/relay", headers={"X-Phone-Engine-Token": "wrong"}):
            pass
    assert not bridge_registry.phone_bridges.connected_relays("test-org")


@pytest.fixture
def signed_session(monkeypatch):
    # Database-backed CRM session validation is tested separately. Exercise the
    # real WebSocket endpoint and live registry using a synthetic validated identity.
    async def authorize(authorization, organization_id, kind):
        if authorization != "Bearer synthetic-session":
            raise ValueError("Invalid session")
        return SimpleNamespace(id="owner-1", _forge_organization_id="test-org", _forge_bridge_connection="synthetic-connection",
                               _forge_session=SimpleNamespace(id="synthetic-session"))
    monkeypatch.setattr(bridge_registry, "authenticated_bridge_user", authorize)
    return {"Authorization": "Bearer synthetic-session"}


def test_a_correct_session_is_accepted_and_marks_the_bridge_connected_then_released(client, signed_session):
    with client.websocket_connect("/api/v1/phone/relay", headers=signed_session):
        assert bridge_registry.phone_bridges.relay_for_user("owner-1", "test-org").connected
    assert not bridge_registry.phone_bridges.connected_relays("test-org")


def test_disconnected_relay_is_removed_before_watchdog_cleanup(signed_session, monkeypatch):
    from starlette.websockets import WebSocketDisconnect

    async def scenario():
        started = asyncio.Event()
        visible_during_cleanup = []
        socket = FakeWebSocket({"authorization": signed_session["Authorization"]})

        async def watch(manager, websocket):
            started.set()
            try:
                await asyncio.Future()
            finally:
                visible_during_cleanup.append(manager.connected)

        async def receive_text():
            await started.wait()
            raise WebSocketDisconnect()

        monkeypatch.setattr(bridge_registry._UserPhoneRelay, "watch_connection", watch)
        socket.receive_text = receive_text
        await bridge_registry.serve_relay(socket, "phone")
        assert visible_during_cleanup == [False]
        assert not bridge_registry.phone_bridges.connected_relays("test-org")

    try:
        asyncio.run(scenario())
    finally:
        bridge_registry.phone_bridges.reset()


def test_permanent_token_cannot_connect_remote_relay(client):
    with pytest.raises(Exception):
        with client.websocket_connect("/api/v1/phone/relay", headers={"X-Phone-Engine-Token": "obsolete-bridge-token"}):
            pass
    assert not bridge_registry.phone_bridges.connected_relays("test-org")


def test_phone_request_round_trips_through_the_real_endpoint(client, signed_session):

    owner = User(id="owner-1", username="owner", email="owner@example.com", display_name="owner", role="owner", active=True)
    async def current():
        set_current_organization("test-org")
        return owner
    app.dependency_overrides[current_user] = current
    app.dependency_overrides[owner_only] = lambda: owner
    try:
        with client.websocket_connect("/api/v1/phone/relay", headers=signed_session) as ws:
            outcome: dict = {}

            def call_the_real_route():
                outcome["response"] = client.get("/api/v1/phone/devices")

            thread = threading.Thread(target=call_the_real_route)
            thread.start()

            message = ws.receive_json()
            if message["path"] == "/health":
                ws.send_json({"id": message["id"], "status": 200, "body": {"ok": True}})
                message = ws.receive_json()
            assert message["path"] == "/devices"
            assert message["method"] == "GET"
            ws.send_text(json.dumps({"id": message["id"], "status": 200, "body": {"ok": True, "devices": []}}))

            thread.join(timeout=5)
        response = outcome["response"]
        assert response.status_code == 200
        assert response.json() == {"ok": True, "devices": []}
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize("method,path,query,expected_query", [
    ("GET", "/messages", {"limit": 50}, {"limit": "50"}),
    ("POST", "/refresh-inbox", {"limit": 500, "device": None}, {"limit": "500", "device": None}),
    ("GET", "/calls", None, {}),
])
def test_phone_query_matches_native_string_dictionary(monkeypatch, method, path, query, expected_query):
    # RelayClient.RelayCommand.Query deserializes a Dictionary<string,string?>.
    # A JSON number fails deserialization before the native reply ID is read.
    from forge_backend.services.phone_engine import phone_request

    async def scenario():
        registry = bridge_registry.BridgeRegistry("phone")
        monkeypatch.setattr(bridge_registry, "phone_bridges", registry)
        tenant = bridge_registry.current_organization_id.set("test-org")
        try:
            manager = registry.manager_for("rep", "test-org")
            async def authorize():
                return True
            monkeypatch.setattr(manager, "connection_authorized", authorize)
            socket = FakeWebSocket()
            received = []
            async def capture(raw):
                frame = json.loads(raw)
                received.append(frame)
                await manager.dispatch_incoming(json.dumps({"id": frame["id"], "status": 200, "body": {"ok": True}}))
            socket.send_text = capture
            await manager.accept(socket)
            assert await phone_request(method, path, query=query, user_id="rep") == {"ok": True}
            assert received[0]["query"] == expected_query
            assert received[0]["body"] == {}
            await manager.release(socket)
        finally:
            bridge_registry.current_organization_id.reset(tenant)
    asyncio.run(scenario())
