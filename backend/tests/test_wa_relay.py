"""Authenticated WhatsApp relay routing and query handling."""

from __future__ import annotations

import asyncio
import json
import threading
from concurrent.futures import Future

import pytest
from fastapi.testclient import TestClient

from forge_backend.api.dependencies import current_user, owner_only
from types import SimpleNamespace

from forge_backend.core.tenant_context import set_current_organization
from forge_backend.core.database import db_session
from dbfixtures import temporary_database
from forge_backend.main import app
from forge_backend.models import User
from forge_backend.services import bridge_registry, wa_engine


@pytest.fixture()
def client():
    with temporary_database() as database:
        database.seed_identity(User(id="owner-1", username="owner", email="owner@example.com", display_name="owner", role="owner", active=True))
        app.dependency_overrides[db_session] = database.dependency
        try:
            with TestClient(app) as test_client:
                yield test_client
        finally:
            app.dependency_overrides.pop(db_session, None)
    bridge_registry.wa_bridges.reset()


@pytest.fixture()
def signed_session(monkeypatch):
    async def authenticate(authorization, organization_id, kind):
        if authorization != "Bearer synthetic-wa" or kind != "wa":
            raise ValueError("Invalid session")
        return SimpleNamespace(id="owner-1", _forge_organization_id="test-org",
                               _forge_bridge_connection="test-wa")
    monkeypatch.setattr(bridge_registry, "authenticated_bridge_user", authenticate)
    return {"Authorization": "Bearer synthetic-wa"}


def test_wrong_or_missing_token_is_refused(client):
    for headers in ({}, {"X-WA-Engine-Token": "old-token"}):
        with pytest.raises(Exception):
            with client.websocket_connect("/api/v1/wa/relay", headers=headers):
                pass
    assert not bridge_registry.wa_bridges.connected_relays("test-org")


def _round_trip(client, signed_session, do_request, reply_body):
    owner = User(id="owner-1", username="owner", email="owner@example.com", display_name="owner", role="owner", active=True)
    async def current():
        set_current_organization("test-org")
        return owner
    app.dependency_overrides[current_user] = current
    app.dependency_overrides[owner_only] = lambda: owner
    try:
        with client.websocket_connect("/api/v1/wa/relay", headers=signed_session) as ws:
            outcome = Future()
            command = Future()

            def request():
                try:
                    outcome.set_result(do_request())
                except Exception as exc:
                    outcome.set_exception(exc)

            def receive():
                try:
                    while True:
                        message = ws.receive_json()
                        if message["path"] != "/health":
                            command.set_result(message)
                            break
                        ws.send_json({"id": message["id"], "status": 200, "body": {"ok": True}})
                except Exception as exc:
                    command.set_exception(exc)

            receiver = threading.Thread(target=receive, daemon=True)
            requester = threading.Thread(target=request, daemon=True)
            receiver.start()
            requester.start()
            try:
                message = command.result(timeout=5)
            except TimeoutError:
                if outcome.done():
                    response = outcome.result()
                    pytest.fail(f"Request ended before relay command: {response.status_code} {response.text}")
                raise
            ws.send_text(json.dumps({"id": message["id"], "status": 200, "body": reply_body}))
            response = outcome.result(timeout=5)
        return message, response
    finally:
        app.dependency_overrides.clear()


def test_qr_round_trips_through_the_relay(client, signed_session):
    message, response = _round_trip(client, signed_session, lambda: client.get("/api/v1/wa/qr"), {"linked": False, "qr": "data:image/png;base64,AA"})
    assert message["path"] == "/qr" and message["method"] == "GET"
    assert response.status_code == 200
    assert response.json()["qr"].startswith("data:image/png")


def test_logout_round_trips_through_the_relay(client, signed_session):
    message, response = _round_trip(client, signed_session, lambda: client.post("/api/v1/wa/logout"), {"ok": True})
    assert message["path"] == "/logout" and message["method"] == "POST"
    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_profile_check_marks_whatsapp_numbers_mobile(client, signed_session):
    message, response = _round_trip(
        client, signed_session,
        lambda: client.post("/api/v1/wa/profile-check", json={"phone_number": "(212) 555-0100"}),
        {"exists": True, "jid": "12125550100@s.whatsapp.net", "name": None, "pictureUrl": None, "about": None, "business": None},
    )
    assert message["path"] == "/profile/12125550100"
    assert response.json()["line_type"] == "mobile"


def test_inline_query_is_moved_into_the_envelope(monkeypatch):
    class Socket:
        sent: list[str] = []

        async def send_text(self, text):
            self.sent.append(text)

    async def scenario():
        socket = Socket()
        set_current_organization("test-org")
        wa_relay = bridge_registry.wa_bridges.manager_for("owner-1", "test-org")
        async def allowed(): return True
        monkeypatch.setattr(wa_relay, "connection_authorized", allowed)
        wa_relay._socket = socket
        try:
            task = asyncio.ensure_future(wa_engine.wa_request("GET", "/messages?since=123", user_id="owner-1"))
            for _ in range(100):
                if socket.sent:
                    break
                await asyncio.sleep(0.01)
            envelope = json.loads(socket.sent[0])
            assert envelope["path"] == "/messages"
            assert envelope["query"] == {"since": "123"}
            await wa_relay.dispatch_incoming(json.dumps({"id": envelope["id"], "status": 200, "body": {"messages": []}}))
            assert await task == {"messages": []}
        finally:
            wa_relay._socket = None

    asyncio.run(scenario())
