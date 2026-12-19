from __future__ import annotations

from typing import Any

from forge_backend.core.config import settings


class PhoneEngineError(RuntimeError):
    pass


class PhoneRouteUnavailable(PhoneEngineError):
    """Routing failed before dispatch; the provider was not invoked."""


class PhoneDeviceUnavailable(PhoneRouteUnavailable):
    """The exact requested handset is absent or its identity is ambiguous."""


def require_phone_acknowledgment(result: dict[str, Any], operation: str) -> dict[str, Any]:
    """A transport response is not proof of provider acceptance."""
    if result.get("ok") is not True or result.get("error") or (
        operation == "send-sms" and result.get("acceptedByPhone") is not True
    ):
        raise PhoneEngineError("Phone engine did not acknowledge the operation")
    return result


def validate_phone_response(method: str, path: str, result: dict[str, Any], *, device_id: str | None = None) -> dict[str, Any]:
    operation = path.split("?", 1)[0].strip("/")
    if method.upper() == "POST" and operation in {"call", "send-sms", "answer", "decline", "hangup", "hold", "dtmf"}:
        if result.get("outcomeUnknown") is True:
            raise PhoneEngineError("Phone operation outcome unknown; do not automatically retry")
        # Explicit rejections are handled by existing callers. Missing or
        # contradictory success acknowledgments must never become successes.
        if result.get("ok") is not False:
            require_phone_acknowledgment(result, operation)
            if operation == "hold" and type(result.get("held")) is not bool:
                raise PhoneEngineError("Phone did not confirm whether the call is held")
            if device_id and result.get("deviceId") != device_id:
                raise PhoneEngineError("Phone operation outcome unknown; the requested handset did not acknowledge")
    return result

NOT_CONNECTED = "Your phone isn't connected — open the phone engine on your PC"


def target_phone_device(payload: dict[str, Any] | None, query: dict[str, Any] | None) -> str | None:
    for source in (payload or {}, query or {}):
        device = source.get("deviceId") or source.get("device")
        mode = source.get("deviceMode")
        if isinstance(mode, str) and mode.startswith("device:"):
            device = mode.removeprefix("device:")
        if isinstance(device, str) and device.startswith("device:"):
            device = device.removeprefix("device:")
        if isinstance(device, str) and device and device.lower() not in {"selected", "all", "roundrobin", "round-robin"}:
            return device
    return None


async def phone_request(
    method: str, path: str, payload: dict[str, Any] | None = None, query: dict[str, Any] | None = None,
    *, user_id: str | None = None,
    connection_id: str | None = None,
    shared_device: bool = False,
) -> dict[str, Any]:
    """Route only through a current authenticated relay in the request tenant."""
    from forge_backend.services.bridge_registry import BridgeAuthorizationUnavailable, phone_bridges
    from forge_backend.services.phone_relay import PhoneRelayError

    if not user_id:
        raise PhoneRouteUnavailable(NOT_CONNECTED)
    device_id = target_phone_device(payload, query)
    relay = None
    # Shared work routing is explicit and requires an exact handset, never an
    # arbitrary connection or default sender. The caller is still authenticated
    # by the API; inventory and relay lookup are confined to the current tenant.
    if shared_device and (not device_id or connection_id is not None):
        raise PhoneRouteUnavailable("Select an exact shared work phone")
    if connection_id is not None:
        relay = phone_bridges.relay_for_connection(connection_id)
        if relay is None:
            raise PhoneRouteUnavailable("The requested phone bridge is disconnected")
        if relay.owner_user_id != user_id:
            raise PhoneRouteUnavailable("The requested phone bridge is not associated with this user")
    elif device_id:
        # Never dispatch from a cached owner mapping. A phone can disconnect,
        # move PCs, or be reported by two bridges between inventory polls.
        from forge_backend.services.campaign_engine import get_phone_devices
        try:
            devices = [item for item in await get_phone_devices() if item["id"] == device_id and item["connected"]]
        except PhoneEngineError as exc:
            raise PhoneRouteUnavailable(str(exc)) from exc
        if len(devices) != 1:
            raise PhoneDeviceUnavailable("The requested phone is unavailable or ambiguous")
        owner = devices[0].get("owner_user_id")
        if not owner or (owner != user_id and not shared_device):
            raise PhoneRouteUnavailable("The requested phone is not associated with this user")
        route_id = devices[0].get("bridge_connection_id")
        relay = phone_bridges.relay_for_connection(route_id) if route_id else phone_bridges.relay_for_user(owner)
        if relay is None or relay.owner_user_id != owner:
            raise PhoneRouteUnavailable("The requested phone bridge is disconnected")
    if device_id is None and relay is None:
        if len(phone_bridges.connected_relays(user_id=user_id)) > 1:
            raise PhoneRouteUnavailable("Select a specific phone when multiple PCs are connected")
        relay = phone_bridges.relay_for_user(user_id)
    if relay is None:
        raise PhoneRouteUnavailable(NOT_CONNECTED)
    try:
        # Native RelayClient uses Dictionary<string, string?> for URL query
        # parameters. Keep JSON body values typed, but encode query scalars as
        # strings just as the local HTTP bridge does.
        wire_query = None if query is None else {
            key: None if value is None else str(value) for key, value in query.items()
        }
        response = await relay.send_command(path, method, wire_query, payload, timeout=settings.phone_engine_timeout_seconds)
        response = validate_phone_response(method, path, response, device_id=device_id)
        if shared_device:
            # Only the authenticated registry supplies the routing identity.
            response = {**response, "_bridge_user_id": relay.owner_user_id,
                        "_bridge_connection_id": relay.connection_id}
        return response
    except BridgeAuthorizationUnavailable as exc:
        # The bridge failed closed before writing any command. No operation
        # was submitted, so callers must not quarantine it as an unknown send.
        raise PhoneRouteUnavailable(str(exc)) from exc
    except PhoneRelayError as exc:
        raise PhoneEngineError(str(exc)) from exc
