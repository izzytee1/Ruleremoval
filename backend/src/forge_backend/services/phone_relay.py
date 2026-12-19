"""Command transport for authenticated outbound device WebSockets."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Any

from fastapi import WebSocket

log = logging.getLogger(__name__)


SOCKET_CLOSE_TIMEOUT_SECONDS = 2.0


async def close_relay_socket(socket: WebSocket, *, code: int) -> None:
    """A stale transport must not hold connection recovery or command failure open."""
    try:
        async with asyncio.timeout(SOCKET_CLOSE_TIMEOUT_SECONDS):
            await socket.close(code=code)
    except Exception:
        # The registry has already detached the obsolete socket. Its eventual
        # disconnect cannot remove a replacement connection.
        pass


class PhoneRelayError(RuntimeError):
    pass


class PhoneRelayUnavailable(PhoneRelayError):
    """A command could not be dispatched; no socket write was attempted."""


class PhoneRelayManager:
    # Names the bridge in errors surfaced to the UI; the WhatsApp relay
    # (wa_relay.py) reuses this whole manager under its own label.
    label = "Phone bridge"

    def __init__(self) -> None:
        self._socket: WebSocket | None = None
        self._pending: dict[str, asyncio.Future] = {}
        self._lock = asyncio.Lock()
        self._accepting = 0

    @property
    def connected(self) -> bool:
        return self._socket is not None

    async def accept(self, websocket: WebSocket) -> None:
        # Do not advertise a socket until the WebSocket handshake succeeds.
        await websocket.accept()
        async with self._lock:
            previous = self._socket
            self._socket = websocket
            # A caller mid-send_command() on the replaced socket would
            # otherwise sit until its own timeout: the old socket's eventual
            # disconnect calls release(old_socket), which now sees
            # self._socket already pointing at the new one and, treating it
            # as a stale/duplicate disconnect, leaves _pending untouched. Fail
            # them now instead, while we're the one holding the lock and know
            # for certain this is a real replacement, not a stale echo.
            stale_pending = list(self._pending.items()) if previous is not None and previous is not websocket else []
            if stale_pending:
                self._pending.clear()
        for _request_id, future in stale_pending:
            if not future.done():
                future.set_exception(PhoneRelayError(f"{self.label} reconnected before this command's reply arrived"))
        if previous is not None and previous is not websocket:
            # A single personal bridge is expected; a reconnect (the engine
            # restarted, or a network blip) replaces the stale connection
            # rather than queuing behind it forever.
            await close_relay_socket(previous, code=4409)
        peer = getattr(websocket, "client", None)
        peer_name = f"{peer.host}:{peer.port}" if peer else "unknown"
        if previous is not None and previous is not websocket:
            log.info("%s reconnected from %s; replaced the prior bridge socket", self.label, peer_name)
        else:
            log.info("%s connected from %s", self.label, peer_name)

    async def release(self, websocket: WebSocket) -> None:
        async with self._lock:
            if self._socket is not websocket:
                log.info("Ignored a stale %s disconnect", self.label.lower())
                return
            self._socket = None
            stale = list(self._pending.items())
            self._pending.clear()
        for _request_id, future in stale:
            if not future.done():
                future.set_exception(PhoneRelayError(f"{self.label} disconnected"))
        log.info("%s disconnected; failed %d pending bridge command(s)", self.label, len(stale))

    async def dispatch_incoming(self, raw: str) -> None:
        try:
            message = json.loads(raw)
        except json.JSONDecodeError:
            return
        if not isinstance(message, dict):
            return
        if message.get("event") and not message.get("id"):
            await self.handle_event(message)
            return
        request_id = message.get("id")
        # A malformed frame must not tear down the receive loop (and every
        # unrelated in-flight command) with an unhashable request id.
        future = self._pending.pop(request_id, None) if isinstance(request_id, str) else None
        if future is not None and not future.done():
            future.set_result(message)

    async def handle_event(self, message: dict[str, Any]) -> None:
        # Not a reply: something the bridge noticed on its own (a call
        # ringing, a new text). Handled off the receive loop so a slow
        # database or phone read never stalls command replies.
        from forge_backend.services.live_events import schedule_engine_event

        data = message.get("data") if isinstance(message.get("data"), dict) else {}
        log.info(
            "%s received event kind=%s device_id=%r",
            self.label,
            message.get("event"),
            data.get("deviceId"),
        )
        schedule_engine_event(message)

    async def send_command(
        self,
        path: str,
        method: str,
        query: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        socket = self._socket
        if socket is None:
            raise PhoneRelayUnavailable(f"{self.label} is not connected")
        request_id = uuid.uuid4().hex
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        # Native RelayClient reads URL query parameters as strings or null.
        # Normalize at the wire boundary, not the internal structured API;
        # the WhatsApp relay also forwards these as URLSearchParams.
        wire_query = {
            key: None if value is None else str(value).lower() if isinstance(value, bool) else str(value)
            for key, value in (query or {}).items()
        }
        envelope = {"id": request_id, "path": path, "method": method, "query": wire_query, "body": body or {}}
        try:
            # The timeout covers transmission as well as the reply. A stalled
            # WebSocket write must not hold a campaign or health check forever.
            async with asyncio.timeout(timeout):
                await socket.send_text(json.dumps(envelope))
                response = await future
        except asyncio.TimeoutError as exc:
            raise PhoneRelayError(f"{self.label} did not respond in time") from exc
        except PhoneRelayError:
            raise
        except Exception as exc:
            # socket.send_text() reading a self._socket snapshot taken
            # without the lock can race a concurrent reconnect closing that
            # exact socket -- surface it as the same graceful bridge error
            # every caller already handles, not a raw, unhandled 500.
            raise PhoneRelayError(f"{self.label} send failed: {exc}") from exc
        finally:
            self._pending.pop(request_id, None)
            if not future.done():
                future.cancel()
            elif not future.cancelled():
                # A disconnect may fail the future while the write is stalled.
                # Retrieve that error even if the write raised first.
                future.exception()
        status = response.get("status")
        response_body = response.get("body")
        if not isinstance(status, int) or isinstance(status, bool) or not 200 <= status <= 599:
            raise PhoneRelayError(f"{self.label} returned an invalid status")
        if not isinstance(response_body, dict):
            raise PhoneRelayError(f"{self.label} returned an invalid response body")
        if status >= 300:
            raise PhoneRelayError(str(response_body.get("error") or f"{self.label} returned {status}"))
        return response_body


# One shared instance: a personal deployment has exactly one phone bridge.
