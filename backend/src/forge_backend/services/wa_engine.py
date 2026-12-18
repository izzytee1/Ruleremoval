from __future__ import annotations

import logging
from typing import Any
from urllib.parse import parse_qsl

from forge_backend.core.config import settings


class WaEngineError(RuntimeError):
    pass


log = logging.getLogger(__name__)


def validate_wa_response(method: str, path: str, result: dict[str, Any]) -> dict[str, Any]:
    """A successful send must include the engine's nonempty message ID."""
    if method.upper() == "POST" and path.split("?", 1)[0].strip("/") == "send":
        if result.get("ok") is False or result.get("error") or not isinstance(result.get("id"), str) or not result["id"].strip():
            raise WaEngineError("WhatsApp send was not acknowledged")
    return result


NOT_CONNECTED = "Your WhatsApp isn't connected — open the WA engine on your PC and approve its CRM connection"


async def wa_request(
    method: str, path: str, payload: dict[str, Any] | None = None, query: dict[str, Any] | None = None,
    *, user_id: str | None = None,
    connection_id: str | None = None,
) -> dict[str, Any]:
    """Route only through a current authenticated WhatsApp relay."""
    from forge_backend.services.bridge_registry import wa_bridges
    from forge_backend.services.phone_relay import PhoneRelayError

    if not user_id:
        raise WaEngineError(NOT_CONNECTED)
    if connection_id:
        relay = wa_bridges.relay_for_connection(connection_id)
        if relay is None or relay.owner_user_id != user_id:
            raise WaEngineError("The selected WhatsApp connection is unavailable")
    else:
        connections = wa_bridges.connected_relays(user_id=user_id)
        if len(connections) > 1:
            raise WaEngineError("Select a WhatsApp connection")
        relay = connections[0] if connections else None
    if relay is None:
        raise WaEngineError(NOT_CONNECTED)
    suffix, _, inline_query = (path if path.startswith("/") else f"/{path}").partition("?")
    if inline_query:
        query = {**dict(parse_qsl(inline_query)), **(query or {})}
    try:
        result = await relay.send_command(suffix, method, query, payload, timeout=settings.wa_engine_timeout_seconds)
        return validate_wa_response(method, path, result)
    except PhoneRelayError as exc:
        log.warning("WhatsApp relay request failed for user_id=%s", user_id)
        raise WaEngineError(str(exc)) from exc
