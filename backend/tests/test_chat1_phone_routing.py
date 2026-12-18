"""Isolated routing tests; no hardware, provider calls or database substitute."""
import asyncio
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from forge_backend.api import router
from forge_backend.services import campaign_engine, phone_engine
from forge_backend.services.bridge_registry import phone_bridges


def run(coro):
    return asyncio.run(coro)


def phone(id, owner="rep", online=True, address=""):
    return {"id": id, "owner_user_id": owner, "name": id, "connected": online,
            "bluetooth_address": address, "selected": False, "send_count": 0}


def test_duplicate_reports_do_not_duplicate_a_phone():
    rows = campaign_engine.unique_phone_inventory([phone("a"), phone("a")])
    assert len(rows) == 1 and rows[0]["connected"]


def test_simultaneous_duplicate_ids_are_unavailable():
    rows = campaign_engine.unique_phone_inventory([phone("a", "rep"), phone("a", "owner")])
    assert len(rows) == 1 and not rows[0]["connected"]
    assert rows[0]["unavailable_reason"] == "ambiguous_device_id"


def test_moved_phone_resolves_to_current_connected_report():
    rows = campaign_engine.unique_phone_inventory([phone("a", "rep", False), phone("a", "owner")])
    assert rows == [phone("a", "owner")]


def test_same_address_across_different_device_ids_is_ambiguous():
    rows = campaign_engine.unique_phone_inventory([phone("a", address="aa:bb:cc:dd:ee:ff"),
        phone("b", "owner", address="AA-BB-CC-DD-EE-FF")])
    assert all(not row["connected"] for row in rows)


def choose(monkeypatch, campaign, devices):
    monkeypatch.setattr(campaign_engine, "get_phone_devices", AsyncMock(return_value=devices))
    now = datetime.now(timezone.utc)
    db = SimpleNamespace(execute=AsyncMock(side_effect=AssertionError("Rotation should not use daily totals")))
    return run(campaign_engine.choose_device(db, campaign, now-timedelta(days=1), now))


def test_rotation_resumes_from_persisted_last_sender_and_wraps(monkeypatch):
    fields = {"owner_user_id": "rep", "routing_mode": "round_robin", "fixed_device_id": None, "phone_pool_json": ["a", "c"]}
    devices = [phone("c"), phone("b"), phone("a")]
    assert choose(monkeypatch, SimpleNamespace(**fields, rotation_device_id=None), devices)["id"] == "a"
    assert choose(monkeypatch, SimpleNamespace(**fields, rotation_device_id="a"), devices)["id"] == "c"
    assert choose(monkeypatch, SimpleNamespace(**fields, rotation_device_id="c"), devices)["id"] == "a"
    assert choose(monkeypatch, SimpleNamespace(**fields, rotation_device_id="a"), [phone("a", online=False), phone("b")]) is None


def test_fixed_waits_without_substitution(monkeypatch):
    campaign = SimpleNamespace(owner_user_id="rep", routing_mode="fixed", fixed_device_id="a", phone_pool_json=[])
    assert choose(monkeypatch, campaign, [phone("a", online=False), phone("b")]) is None
    assert choose(monkeypatch, campaign, [phone("a"), phone("b")])["id"] == "a"


def test_pool_validation_rejects_unknown_and_duplicate_ids(monkeypatch):
    monkeypatch.setattr(router, "get_phone_devices", AsyncMock(return_value=[phone("a")]))
    user = SimpleNamespace(id="rep")
    for pool in (["missing"], ["a", "a"]):
        with pytest.raises(HTTPException) as exc:
            run(router.validate_campaign_routing("round_robin", None, "sms", user, pool))
        assert exc.value.status_code == 422
    run(router.validate_campaign_routing("round_robin", None, "sms", user, ["a", "offline"], saved_pool=["offline"]))
    run(router.validate_campaign_routing("fixed", "offline", "sms", user, saved_fixed="offline"))
    with pytest.raises(HTTPException):
        run(router.validate_campaign_routing("fixed", "missing", "sms", user, saved_fixed="offline"))
    with pytest.raises(HTTPException):
        run(router.validate_campaign_routing("least_used", None, "whatsapp", user, ["a"]))


def test_manual_route_uses_current_bridge_after_phone_moves(monkeypatch):
    old = SimpleNamespace(send_command=AsyncMock(side_effect=AssertionError("stale bridge")))
    current = SimpleNamespace(owner_user_id="owner", connection_id="current", send_command=AsyncMock(return_value={"ok": True, "deviceId": "a"}))
    monkeypatch.setattr(phone_bridges, "relay_for_user", lambda user: {"rep": old, "owner": current}.get(user))
    monkeypatch.setattr(campaign_engine, "get_phone_devices", AsyncMock(return_value=[phone("a", "owner")]))
    assert run(phone_engine.phone_request("POST", "/call", {"deviceMode": "device:a"}, user_id="rep", shared_device=True)) == {"ok": True, "deviceId": "a", "_bridge_user_id": "owner", "_bridge_connection_id": "current"}
    current.send_command.assert_awaited_once()
    old.send_command.assert_not_called()


def test_campaign_inventory_is_grouped_by_verified_active_members(monkeypatch):
    monkeypatch.setattr(router, "get_phone_devices", AsyncMock(return_value=[phone("a", "ben"), phone("b", "inactive")]))
    db = SimpleNamespace(info={"organization_id": "org"}, execute=AsyncMock(return_value=SimpleNamespace(all=lambda: [("ben", "Ben")])))
    assert run(router.campaign_devices(SimpleNamespace(_forge_organization_id="org"), db)) == [{**phone("a", "ben"), "owner_name": "Ben"}]


def test_two_pcs_same_member_are_distinct_and_tenant_scoped():
    from forge_backend.services.bridge_registry import BridgeRegistry
    registry = BridgeRegistry("phone")
    first = registry.manager_for("rep", "org", connection_key="key-a")
    second = registry.manager_for("rep", "org", connection_key="key-b")
    first._socket = second._socket = object()
    assert first is not second and first.connection_id != second.connection_id
    assert registry.connected_user_ids("org") == ["rep"]
    assert registry.relay_for_user("rep", "org") is None
    assert registry.relay_for_connection(first.connection_id, "org") is first
    assert registry.relay_for_connection(first.connection_id, "other-org") is None
    second._socket = None
    registry.discard_disconnected(second)
    assert registry.relay_for_user("rep", "org") is first


def test_same_rep_duplicate_id_on_two_pcs_is_not_routable():
    first = {**phone("a"), "bridge_connection_id": "pc-1"}
    second = {**phone("a"), "bridge_connection_id": "pc-2"}
    assert not campaign_engine.unique_phone_inventory([first, second])[0]["connected"]


def test_exact_device_routes_to_correct_pc_even_when_rep_has_two(monkeypatch):
    selected = SimpleNamespace(owner_user_id="rep", send_command=AsyncMock(return_value={"ok": True, "acceptedByPhone": True, "deviceId": "a"}))
    monkeypatch.setattr(phone_bridges, "relay_for_connection", lambda id: selected if id == "pc-2" else None)
    monkeypatch.setattr(phone_bridges, "relay_for_user", AsyncMock(side_effect=AssertionError("must route to exact PC")))
    monkeypatch.setattr(campaign_engine, "get_phone_devices", AsyncMock(return_value=[{**phone("a"), "bridge_connection_id": "pc-2"}]))
    assert run(phone_engine.phone_request("POST", "/send-sms", {"deviceMode": "device:a"}, user_id="rep")) == {"ok": True, "acceptedByPhone": True, "deviceId": "a"}
    selected.send_command.assert_awaited_once()


def test_revoked_phone_session_cannot_receive_a_command(monkeypatch):
    from forge_backend.services.bridge_registry import BridgeRegistry
    from forge_backend.services.phone_relay import PhoneRelayError
    manager = BridgeRegistry("phone").manager_for("rep", "org", connection_key="revoked-key")
    socket = SimpleNamespace(send_text=AsyncMock(), close=AsyncMock())
    manager._socket = socket
    monkeypatch.setattr(manager, "connection_authorized", AsyncMock(return_value=False))
    with pytest.raises(PhoneRelayError, match="revoked"):
        run(manager.send_command("/call", "POST"))
    socket.send_text.assert_not_called()
    socket.close.assert_awaited_once_with(code=4401)
    assert manager._socket is None


@pytest.mark.parametrize('authorized', [False, True])
def test_phone_event_requires_current_session_authorization(monkeypatch, authorized):
    import json
    from forge_backend.services.bridge_registry import BridgeRegistry
    from forge_backend.services import live_events
    from forge_backend.core.tenant_context import current_organization_id
    manager = BridgeRegistry('phone').manager_for('rep', 'org', connection_key='test-key')
    manager._socket = object()
    monkeypatch.setattr(manager, 'connection_authorized', AsyncMock(return_value=authorized))
    events = []
    monkeypatch.setattr(live_events, 'schedule_engine_event', lambda event: events.append((current_organization_id.get(), event)))
    run(manager.dispatch_incoming(json.dumps({'event': 'call.incoming', 'bridge_user_id': 'spoof', 'data': {}})))
    manager.connection_authorized.assert_awaited_once()
    assert events == ([('org', {'event': 'call.incoming', 'bridge_user_id': 'rep', 'bridge_connection_id': manager.connection_id, 'data': {}})] if authorized else [])


def test_phone_relay_rejects_permanent_token_without_crm_session():
    from forge_backend.services.bridge_registry import serve_relay
    socket = SimpleNamespace(headers={"x-phone-engine-token": "old-registration"},
                             close=AsyncMock(), accept=AsyncMock())
    run(serve_relay(socket, "phone"))
    socket.close.assert_awaited_once_with(code=4401)
    socket.accept.assert_not_called()


def test_phone_relay_uses_current_session_and_cleans_up_on_disconnect(monkeypatch):
    from starlette.websockets import WebSocketDisconnect
    from forge_backend.services import bridge_registry
    phone_bridges.reset()
    user = SimpleNamespace(id="rep", _forge_organization_id="org",
                           _forge_bridge_connection="session", _forge_session=SimpleNamespace(id="session"))
    authorize = AsyncMock(return_value=user)
    monkeypatch.setattr(bridge_registry, "authenticated_bridge_user", authorize)

    async def receive():
        relays = phone_bridges.connected_relays("org", user_id="rep")
        assert len(relays) == 1
        assert relays[0].authorization == "Bearer signed-session"
        assert not phone_bridges.connected_relays("another-org")
        raise WebSocketDisconnect()

    socket = SimpleNamespace(headers={"authorization": "Bearer signed-session", "x-organization-id": "org"},
                             close=AsyncMock(), accept=AsyncMock(), receive_text=receive)
    run(bridge_registry.serve_relay(socket, "phone"))
    authorize.assert_awaited_once_with("Bearer signed-session", "org", "phone")
    socket.accept.assert_awaited_once()
    assert not phone_bridges.connected_relays("org")


@pytest.mark.parametrize('kind', ['phone', 'wa'])
@pytest.mark.parametrize('failed_handshake', [False, True])
def test_relay_removes_disconnected_registry_entries(monkeypatch, kind, failed_handshake):
    from starlette.websockets import WebSocketDisconnect
    from forge_backend.services import bridge_registry
    registry = bridge_registry.registry(kind)
    registry.reset()
    user = SimpleNamespace(id='rep', _forge_organization_id='org',
                           _forge_bridge_connection='session', _forge_session=SimpleNamespace(id='session'))
    monkeypatch.setattr(bridge_registry, 'authenticated_bridge_user', AsyncMock(return_value=user))
    managers = []

    async def accept():
        managers.extend(registry._by_user.values())
        if failed_handshake:
            raise OSError('handshake failed')

    async def receive():
        raise WebSocketDisconnect()

    socket = SimpleNamespace(headers={'authorization': 'Bearer signed-session',
                             'x-organization-id': 'org'}, close=AsyncMock(),
                             accept=accept, receive_text=receive)
    if failed_handshake:
        with pytest.raises(OSError, match='handshake failed'):
            run(bridge_registry.serve_relay(socket, kind))
    else:
        run(bridge_registry.serve_relay(socket, kind))
    assert not registry._by_user
    assert len(managers) == 1
    if kind == 'phone':
        assert managers[0].authorization == ''
    replacement = registry.manager_for('rep', 'org', connection_key='session')
    assert replacement.connection_id != managers[0].connection_id
    registry.reset()


@pytest.mark.parametrize('kind', ['phone', 'wa'])
def test_disconnected_registry_cleanup_preserves_inflight_handshake(kind):
    from forge_backend.services.bridge_registry import BridgeRegistry
    registry = BridgeRegistry(kind)
    manager = registry.manager_for('rep', 'org', connection_key='session')
    manager._accepting += 1
    registry.discard_disconnected(manager)
    assert registry.manager_for('rep', 'org', connection_key='session') is manager
    manager._accepting -= 1
    registry.discard_disconnected(manager)
    assert not registry._by_user
