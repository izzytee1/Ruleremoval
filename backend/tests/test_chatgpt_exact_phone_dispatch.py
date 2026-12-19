"""Exact device identity must agree between backend inventory and native command."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from forge_backend.services import bridge_registry, campaign_engine, phone_engine


@pytest.mark.parametrize("selector,device", [
    ({"deviceMode": "second"}, "second"),
    ({"deviceMode": "DEVICE:second"}, "second"),
    ({"deviceMode": "device:all"}, "all"),
    ({"deviceMode": "device:device:second"}, "device:second"),
    ({"deviceId": "second"}, "second"),
])
def test_mutations_bind_exact_native_device(monkeypatch, selector, device):
    relay = SimpleNamespace(owner_user_id="rep", connection_id="pc", send_command=AsyncMock(
        return_value={"ok": True, "deviceId": device, "acceptedByPhone": True}))
    monkeypatch.setattr(campaign_engine, "get_phone_devices", AsyncMock(return_value=[
        {"id": device, "connected": True, "owner_user_id": "rep", "bridge_connection_id": "pc"}]))
    monkeypatch.setattr(bridge_registry.phone_bridges, "relay_for_connection", lambda key: relay if key == "pc" else None)
    for operation in ("call", "send-sms"):
        payload = {**selector, "phone": "+12025550101"}
        result = asyncio.run(phone_engine.phone_request("POST", "/" + operation, payload, user_id="rep"))
        assert result["deviceId"] == device
        assert relay.send_command.await_args.args[3]["deviceMode"] == "device:" + device
        assert payload.get("deviceMode") == selector.get("deviceMode")


@pytest.mark.parametrize("selector", [
    {"deviceMode": "device:"},
    {"deviceId": ""},
    {"deviceMode": "device:first", "deviceId": "second"},
    {"deviceMode": "second", "device": "first"},
])
def test_invalid_or_conflicting_identity_never_dispatches(monkeypatch, selector):
    inventory = AsyncMock(side_effect=AssertionError("invalid identity must not query inventory"))
    monkeypatch.setattr(campaign_engine, "get_phone_devices", inventory)
    def unexpected(*args, **kwargs):
        raise AssertionError("invalid identity must not route to a relay")
    monkeypatch.setattr(bridge_registry.phone_bridges, "relay_for_user", unexpected)
    monkeypatch.setattr(bridge_registry.phone_bridges, "relay_for_connection", unexpected)
    with pytest.raises(phone_engine.PhoneDeviceUnavailable):
        asyncio.run(phone_engine.phone_request("POST", "/call", selector, user_id="rep"))
    inventory.assert_not_awaited()
