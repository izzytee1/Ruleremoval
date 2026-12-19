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


_ROUTING_MODES = {"selected", "all", "roundrobin", "round-robin"}


def _exact_phone_selectors(payload: dict[str, Any] | None, query: dict[str, Any] | None) -> list[str]:
    exact = []
    for source in (payload or {}, query or {}):
        for field in ("deviceMode", "deviceId", "device"):
            value = source.get(field)
            if not isinstance(value, str):
                continue
            # deviceId is a literal identity, never a selection mode.
            # The other fields accept one device: prefix, like the native router.
            if field == "deviceId":
                exact.append(value)
            elif value.lower().startswith("device:"):
                exact.append(value[7:])
            elif value.strip() and value.lower() not in _ROUTING_MODES:
                exact.append(value)
    return exact


def target_phone_device(payload: dict[str, Any] | None, query: dict[str, Any] | None) -> str | None:
    exact = _exact_phone_selectors(payload, query)
    return exact[0] if exact else None


async def phone_request(
    method: str, path: str, payload: dict[str, Any] | None = None, query: dict[str, Any] | None = None,
    *, user_id: str | None = None,
    connection_id: str | None = None,
    shared_device: bool = False,
) -> dict[str, Any]:
    """Route only through a current authenticated relay in the request tenant."""
    from forge_backend.services.bridge_registry import phone_bridges
    from forge_backend.services.phone_relay import PhoneRelayError, PhoneRelayUnavailable

    if not user_id:
        raise PhoneRouteUnavailable(NOT_CONNECTED)
    exact = _exact_phone_selectors(payload, query)
    if any(not value.strip() for value in exact) or len(set(exact)) > 1:
        raise PhoneDeviceUnavailable("The requested phone identity is missing or conflicting")
    device_id = exact[0] if exact else None
    operation = path.split("?", 1)[0].strip("/")
    # Use the SAME identity on the relay and the native command, even when
    # a caller uses a raw deviceMode or deviceId rather than device:<id>.
    # Otherwise a bridge hosting multiple phones could act on its default
    # phone and only fail the acknowledgment check after the operation.
    if device_id is not None and method.upper() == "POST":
        if operation in {"call", "send-sms"}:
            payload = {**(payload or {}), "deviceMode": "device:" + device_id}
        elif operation in {"answer", "decline", "hangup", "hold", "dtmf"}:
            payload = {**(payload or {}), "deviceId": device_id}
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
        response = await relay.send_command(path, method, query, payload, timeout=settings.phone_engine_timeout_seconds)
        response = validate_phone_response(method, path, response, device_id=device_id)
        if shared_device:
            # Only the authenticated registry supplies the routing identity.
            response = {**response, "_bridge_user_id": relay.owner_user_id,
                        "_bridge_connection_id": relay.connection_id}
        return response
    except PhoneRelayUnavailable as exc:
        # No socket write was attempted. Only this explicit pre-dispatch
        # error may release a reservation without outcome reconciliation.
        raise PhoneRouteUnavailable(str(exc)) from exc
    except PhoneRelayError as exc:
        raise PhoneEngineError(str(exc)) from exc
