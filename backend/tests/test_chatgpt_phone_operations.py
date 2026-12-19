"""Isolated regression evidence for shared handset and relay recovery (rules 9, 12, 27)."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException, Response

from dbfixtures import TEST_ORGANIZATION, temporary_database
from forge_backend.api.aurora_selected_phone_cache import selected_phone_cache
from forge_backend.core.tenant_context import current_organization_id
from forge_backend.models import Lead, LeadContactIdentity, Organization, User
from forge_backend.services import bridge_registry, campaign_engine
from forge_backend.services.phone_relay import PhoneRelayError, PhoneRelayManager


def test_stalled_socket_write_times_out_and_next_command_can_complete():
    async def scenario():
        manager = PhoneRelayManager()
        async def stalled(_):
            await asyncio.Future()
        async def reply(raw):
            frame = json.loads(raw)
            await manager.dispatch_incoming(json.dumps({"id": frame["id"], "status": 200, "body": {"ok": True}}))
        manager._socket = SimpleNamespace(send_text=stalled)
        with pytest.raises(PhoneRelayError, match="did not respond in time"):
            await asyncio.wait_for(manager.send_command("/send-sms", "POST", timeout=.02), timeout=.5)
        assert not manager._pending
        manager._socket.send_text = reply
        assert await manager.send_command("/health", "GET") == {"ok": True}
    asyncio.run(scenario())


def test_temporary_db_failure_does_not_revoke_bridge_but_revocation_does(monkeypatch):
    registry = bridge_registry.BridgeRegistry("phone")
    monkeypatch.setattr(bridge_registry, "phone_bridges", registry)
    async def scenario():
        manager = registry.manager_for("rep", "org")
        auth = AsyncMock(side_effect=[OSError("synthetic DB unavailable"), SimpleNamespace(id="rep"), HTTPException(401)])
        monkeypatch.setattr(bridge_registry, "authenticated_bridge_user", auth)
        async def reply(raw):
            frame = json.loads(raw)
            await manager.dispatch_incoming(json.dumps({"id": frame["id"], "status": 200, "body": {"ok": True}}))
        socket = SimpleNamespace(send_text=AsyncMock(side_effect=reply), close=AsyncMock())
        manager._socket = socket
        with pytest.raises(PhoneRelayError, match="temporarily unavailable"):
            await manager.send_command("/send-sms", "POST")
        socket.close.assert_not_awaited()
        socket.send_text.assert_not_awaited()
        assert manager.connected
        assert await manager.send_command("/health", "GET") == {"ok": True}
        with pytest.raises(PhoneRelayError, match="revoked"):
            await manager.send_command("/send-sms", "POST")
        socket.close.assert_awaited_once_with(code=4401)
        assert socket.send_text.await_count == 1
        assert not manager.connected
    asyncio.run(scenario())


def test_socket_replacement_while_validating_never_dispatches_to_new_socket(monkeypatch):
    async def scenario():
        manager = bridge_registry.BridgeRegistry("phone").manager_for("rep", "org")
        old = SimpleNamespace(send_text=AsyncMock(), close=AsyncMock())
        new = SimpleNamespace(send_text=AsyncMock(), close=AsyncMock())
        manager._socket = old
        async def authorize():
            manager._socket = new
            return False
        monkeypatch.setattr(manager, "connection_authorized", authorize)
        with pytest.raises(PhoneRelayError, match="reconnected during authorization"):
            await manager.send_command("/call", "POST")
        assert manager._socket is new
        new.close.assert_not_awaited()
        new.send_text.assert_not_awaited()
        old.send_text.assert_not_awaited()
    asyncio.run(scenario())


def test_health_timeout_closes_with_reconnectable_status(monkeypatch):
    async def scenario():
        registry = bridge_registry.BridgeRegistry("phone")
        monkeypatch.setattr(bridge_registry, "phone_bridges", registry)
        manager = registry.manager_for("rep", "org")
        socket = SimpleNamespace(close=AsyncMock())
        manager._socket = socket
        monkeypatch.setattr(bridge_registry.asyncio, "sleep", AsyncMock())
        monkeypatch.setattr(manager, "send_command", AsyncMock(side_effect=PhoneRelayError("timeout")))
        await manager.watch_connection(socket)
        socket.close.assert_awaited_once_with(code=1011)
        assert not manager.connected
    asyncio.run(scenario())


def test_shared_selected_phone_history_keeps_privacy_and_exact_handset(monkeypatch):
    with temporary_database() as database:
        for uid, role in (("ben", "owner"), ("rep-a", "rep"), ("rep-b", "rep")):
            database.seed_identity(User(id=uid, username=uid, email=f"{uid}@example.invalid",
                                        display_name=uid, role=role, active=True))
        database.seed(
            Lead(id="private", external_id="P", owner_user_id="ben"),
            Lead(id="shared", external_id="S", owner_user_id="rep-a"),
            LeadContactIdentity(lead_id="private", kind="phone", normalized_value="+12125550101", display_value="+12125550101"),
            LeadContactIdentity(lead_id="shared", kind="phone", normalized_value="+12125550102", display_value="+12125550102"),
        )
        registry = bridge_registry.BridgeRegistry("phone")
        monkeypatch.setattr(bridge_registry, "phone_bridges", registry)
        selected = registry.manager_for("rep-a", TEST_ORGANIZATION)
        other = registry.manager_for("rep-b", "another-org")
        selected._socket = other._socket = object()
        payload = {"ok": True, "messages": [
            {"deviceId": "handset", "folder": "Inbox", "handle": "1", "from": "+12125550101", "body": "private"},
            {"deviceId": "handset", "folder": "Inbox", "handle": "2", "from": "+12125550102", "body": "shared"},
            {"deviceId": "other", "folder": "Inbox", "handle": "3", "from": "+12125550102", "body": "wrong handset"},
        ]}
        monkeypatch.setattr(selected, "send_command", AsyncMock(return_value=payload))
        monkeypatch.setattr(other, "send_command", AsyncMock(side_effect=AssertionError("foreign tenant")))
        async def inventory():
            return [{"id": "handset", "connected": True, "owner_user_id": "rep-a",
                     "bridge_connection_id": relay.connection_id} for relay in registry.connected_relays()]
        monkeypatch.setattr(campaign_engine, "get_phone_devices", inventory)
        async def scenario(db):
            user = await db.get(User, "rep-b")
            user._forge_organization_id = TEST_ORGANIZATION
            token = current_organization_id.set(TEST_ORGANIZATION)
            try:
                org = await db.get(Organization, TEST_ORGANIZATION)
                org.owner_leads_private = True
                await db.commit()
                result = await selected_phone_cache(Response(), "handset", "messages", user, db)
                assert [item["body"] for item in result["items"]] == ["shared"]
                org.owner_leads_private = False
                await db.commit()
                result = await selected_phone_cache(Response(), "handset", "messages", user, db)
                assert [item["body"] for item in result["items"]] == ["private", "shared"]
                with pytest.raises(HTTPException) as absent:
                    await selected_phone_cache(Response(), "missing", "messages", user, db)
                assert absent.value.status_code == 409
                # Same device id reported outside the tenant cannot route.
                selected._socket = None
                with pytest.raises(HTTPException):
                    await selected_phone_cache(Response(), "handset", "messages", user, db)
                assert selected.send_command.await_count == 2
                other.send_command.assert_not_awaited()
            finally:
                current_organization_id.reset(token)
        database.run(scenario)


def test_pairing_uses_persisted_login_and_logout_revokes_bridge(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from fastapi.testclient import TestClient
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from forge_backend.core import database as core_db, security
    from forge_backend.main import app
    from forge_backend.models import CrmSession
    from forge_backend.services import bridge_pairing

    with temporary_database() as database:
        database.seed_identity(User(id="rep", username="rep", email="rep@example.invalid",
            display_name="Rep", role="rep", active=True, password_hash=security.hash_password("synthetic password")))
        app.dependency_overrides[core_db.db_session] = database.dependency
        try:
            bridge_pairing._pending.clear()
            with TestClient(app) as client:
                challenge = client.post("/api/v1/auth/bridge/start", json={"kind": "phone"})
                assert challenge.status_code == 200
                data = challenge.json()
                poll = {"id": data["id"], "secret": data["secret"]}
                assert client.post("/api/v1/auth/bridge/poll", json=poll).json() == {"pending": True}
                assert client.post(f"/api/v1/auth/bridge/{data['id']}/approve").status_code == 401
                login = client.post("/api/v1/auth/login", json={"username": "rep", "password": "synthetic password"})
                headers = {"Authorization": "Bearer " + login.json()["token"]}
                assert client.post(f"/api/v1/auth/bridge/{data['id']}/approve", headers=headers).status_code == 200
                assert client.post("/api/v1/auth/bridge/poll", json={**poll, "secret": "x"*32}).status_code == 404
                credential = client.post("/api/v1/auth/bridge/poll", json=poll).json()
                assert client.post("/api/v1/auth/bridge/poll", json=poll).status_code == 404
                auth = "Bearer " + credential["token"]
                assert credential["user"]["id"] == "rep"
                assert client.get("/api/v1/auth/me", headers={"Authorization": auth}).status_code == 401
                async def age(db):
                    row = await db.scalar(select(CrmSession))
                    row.last_activity_at = datetime.now(timezone.utc) - timedelta(days=2)
                    await db.commit()
                database.run(age)
                assert client.get("/api/v1/auth/me", headers=headers).status_code == 200
                async def validate():
                    engine = database._new_engine()
                    try:
                        monkeypatch.setattr(core_db, "get_session_factory", lambda: async_sessionmaker(engine, expire_on_commit=False))
                        user = await bridge_registry.authenticated_bridge_user(auth, credential["organizationId"])
                        assert user.id == "rep"
                        with pytest.raises(HTTPException):
                            await bridge_registry.authenticated_bridge_user(auth, "different-tenant")
                    finally:
                        await engine.dispose()
                asyncio.run(validate())
                assert client.post("/api/v1/auth/logout", headers=headers).status_code == 200
                async def revoked():
                    engine = database._new_engine()
                    try:
                        monkeypatch.setattr(core_db, "get_session_factory", lambda: async_sessionmaker(engine, expire_on_commit=False))
                        with pytest.raises(HTTPException) as error:
                            await bridge_registry.authenticated_bridge_user(auth, credential["organizationId"])
                        assert error.value.status_code == 401
                    finally:
                        await engine.dispose()
                asyncio.run(revoked())
        finally:
            app.dependency_overrides.clear()
            bridge_pairing._pending.clear()


def test_live_stream_reports_shared_bridge_only_in_current_tenant(monkeypatch):
    from forge_backend.api.live_router import live_stream
    from forge_backend.services.live_events import live_hub
    registry = bridge_registry.BridgeRegistry("phone")
    monkeypatch.setattr(bridge_registry, "phone_bridges", registry)
    bridge = registry.manager_for("rep-a", "org-a")
    bridge._socket = object()
    async def scenario():
        for tenant, expected in (("org-a", True), ("org-b", False)):
            token = current_organization_id.set(tenant)
            before = live_hub.subscriber_count
            try:
                user = SimpleNamespace(id="rep-b", role="rep", token_version=0)
                stream = await live_stream(None, user, SimpleNamespace(close=AsyncMock()))
                iterator = stream.body_iterator
                try:
                    assert await anext(iterator) == "retry: 3000\n\n"
                    assert json.loads((await anext(iterator)).removeprefix("data: ")) == {
                        "type": "hello", "phone_bridge": expected}
                finally:
                    await iterator.aclose()
                assert live_hub.subscriber_count == before
            finally:
                current_organization_id.reset(token)
    asyncio.run(scenario())


def test_exact_shared_refresh_filters_other_handset_and_hidden_leads(monkeypatch):
    from forge_backend.api.phone_router import _history
    with temporary_database() as database:
        for uid, role in (("ben", "owner"), ("rep-a", "rep"), ("rep-b", "rep")):
            database.seed_identity(User(id=uid, username=uid, email=f"{uid}@example.invalid",
                                        display_name=uid, role=role, active=True))
        database.seed(
            Lead(id="private", external_id="P", owner_user_id="ben"),
            LeadContactIdentity(lead_id="private", kind="phone", normalized_value="+12125550101", display_value="+12125550101"),
        )
        registry = bridge_registry.BridgeRegistry("phone")
        monkeypatch.setattr(bridge_registry, "phone_bridges", registry)
        selected = registry.manager_for("rep-a", TEST_ORGANIZATION)
        selected._socket = object()
        response = {"ok": True, "deviceId": "handset", "count": 3, "messages": [
            {"deviceId": "handset", "from": "+12125550101", "body": "private"},
            {"deviceId": "handset", "from": "+12125550102", "body": "visible"},
            {"deviceId": "other", "from": "+12125550102", "body": "wrong phone"},
        ]}
        request = AsyncMock(return_value=response)
        monkeypatch.setattr(selected, "send_command", request)
        monkeypatch.setattr(campaign_engine, "get_phone_devices", AsyncMock(return_value=[
            {"id": "handset", "connected": True, "owner_user_id": "rep-a",
             "bridge_connection_id": selected.connection_id}]))
        async def scenario(db):
            rep = await db.get(User, "rep-b")
            rep._forge_organization_id = TEST_ORGANIZATION
            owner = await db.get(User, "ben")
            owner._forge_organization_id = TEST_ORGANIZATION
            org = await db.get(Organization, TEST_ORGANIZATION)
            org.owner_leads_private = True
            await db.commit()
            token = current_organization_id.set(TEST_ORGANIZATION)
            try:
                query = {"device": "device:handset", "limit": 250}
                result = await _history("POST", "/refresh-inbox", "messages", rep, db, query)
                assert result == {"ok": True, "deviceId": "handset", "messages": [response["messages"][1]]}
                result = await _history("POST", "/refresh-inbox", "messages", owner, db, query)
                assert result == {"ok": True, "deviceId": "handset", "count": 2, "messages": response["messages"][:2]}
                assert request.await_args.args[2] == query
                request.return_value = {**response, "deviceId": "wrong"}
                with pytest.raises(HTTPException) as error:
                    await _history("POST", "/refresh-inbox", "messages", rep, db, query)
                assert error.value.status_code == 502
                assert request.await_count == 3
            finally:
                current_organization_id.reset(token)
        database.run(scenario)


@pytest.mark.parametrize("kind,path,count", [
    ("contacts", "/refresh-contacts", 20), ("calls", "/refresh-calls", 5)])
def test_shared_pbap_refresh_does_not_reveal_hidden_record_count(monkeypatch, kind, path, count):
    from forge_backend.api import phone_router
    request = AsyncMock(return_value={"ok": True, "deviceId": "handset", kind: count,
                                      "_bridge_user_id": "rep-a", "_bridge_connection_id": "pc"})
    monkeypatch.setattr(phone_router, "phone_request", request)
    monkeypatch.setattr(phone_router, "hidden_phone_numbers", AsyncMock(return_value={"+12125550101"}))
    result = asyncio.run(phone_router._history("POST", path, kind, SimpleNamespace(id="rep-b", role="rep"), None,
                                               {"device": "device:handset"}))
    assert result == {"ok": True, "deviceId": "handset"}
    assert request.await_args.kwargs == {"user_id": "rep-b", "shared_device": True}
