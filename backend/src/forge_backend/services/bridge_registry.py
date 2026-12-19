"""Tenant-safe registry for per-user phone and WhatsApp PC bridges."""

from __future__ import annotations

import asyncio
import logging
from uuid import uuid4

from anyio import CancelScope
from fastapi import HTTPException, WebSocket

from forge_backend.core.tenant_context import current_organization_id, set_current_organization
from forge_backend.services.phone_relay import PhoneRelayError, PhoneRelayManager, PhoneRelayUnavailable, close_relay_socket
from forge_backend.services.wa_relay import WaRelayManager

log = logging.getLogger(__name__)
BRIDGE_AUTH_TIMEOUT_SECONDS = 10.0


def _organization_id(value: str | None = None) -> str:
    return (value or current_organization_id.get() or "").strip()


class BridgeAuthorizationUnavailable(PhoneRelayUnavailable):
    """Temporary authorization infrastructure failure; no command may dispatch."""


class _AuthenticatedRelay:
    kind: str
    owner_user_id: str | None = None
    organization_id: str = ""
    authorization: str = ""

    async def connection_authorized(self) -> bool:
        try:
            user = await authenticated_bridge_user(self.authorization, self.organization_id, self.kind)
            return user.id == self.owner_user_id
        except HTTPException as exc:
            if exc.status_code in (401, 403, 404, 409):
                return False
            raise BridgeAuthorizationUnavailable("Bridge authorization temporarily unavailable") from exc
        except Exception as exc:
            log.warning("Bridge session authorization temporarily unavailable")
            raise BridgeAuthorizationUnavailable("Bridge authorization temporarily unavailable") from exc

    async def send_command(self, *args, **kwargs) -> dict:
        socket = self._socket
        authorized = await self.connection_authorized()
        if self._socket is not socket:
            raise PhoneRelayUnavailable("Bridge reconnected during authorization")
        if not authorized:
            if socket is not None:
                await self.release(socket)
                registry(self.kind).discard_disconnected(self)
                await close_relay_socket(socket, code=4401)
            raise PhoneRelayUnavailable("Phone session expired or was revoked")
        return await super().send_command(*args, **kwargs)

    async def watch_connection(self, websocket: WebSocket) -> None:
        # Health checks are real relay commands; a stale socket cannot remain
        # available just because its disconnect frame was lost.
        while self._socket is websocket:
            await asyncio.sleep(15)
            if self._socket is not websocket:
                return
            try:
                health = await self.send_command("/health", "GET", timeout=10)
                if health.get("ok") is not True:
                    raise PhoneRelayError("Phone bridge health unavailable")
            except BridgeAuthorizationUnavailable:
                # Fail closed for commands, but retry the health check after a
                # temporary PostgreSQL outage rather than revoke a valid login.
                continue
            except PhoneRelayError:
                if self._socket is websocket:
                    await self.release(websocket)
                    registry(self.kind).discard_disconnected(self)
                    await close_relay_socket(websocket, code=1011)
                return


class _UserPhoneRelay(_AuthenticatedRelay, PhoneRelayManager):
    kind = "phone"
    label = "Your phone bridge"

    async def handle_event(self, message: dict) -> None:
        socket = self._socket
        try:
            authorized = await self.connection_authorized()
        except BridgeAuthorizationUnavailable:
            return
        if not authorized or self._socket is not socket:
            return
        # Receive-loop tasks inherit this tenant, including the background
        # event task created by PhoneRelayManager.handle_event().
        set_current_organization(self.organization_id)
        await super().handle_event({**message, "bridge_user_id": self.owner_user_id, "bridge_connection_id": self.connection_id})


class _UserWaRelay(_AuthenticatedRelay, WaRelayManager):
    kind = "wa"
    label = "Your WhatsApp bridge"

    async def handle_event(self, message: dict) -> None:
        socket = self._socket
        try:
            authorized = await self.connection_authorized()
        except BridgeAuthorizationUnavailable:
            return
        if authorized and self._socket is socket:
            set_current_organization(self.organization_id)
            await super().handle_event(message)


class BridgeRegistry:
    def __init__(self, kind: str) -> None:
        self.kind = kind
        self._by_user: dict[tuple[str, str, str], PhoneRelayManager] = {}

    def manager_for(self, user_id: str, organization_id: str | None = None, *, connection_key: str = "") -> PhoneRelayManager:
        org_id = _organization_id(organization_id)
        key = (org_id, user_id, connection_key)
        manager = self._by_user.get(key)
        if manager is None:
            manager = _UserWaRelay() if self.kind == "wa" else _UserPhoneRelay()
            manager.owner_user_id = user_id
            manager.organization_id = org_id
            manager.connection_id = uuid4().hex
            self._by_user[key] = manager
        return manager

    def connected_relays(self, organization_id: str | None = None, *, user_id: str | None = None) -> list[PhoneRelayManager]:
        org_id = _organization_id(organization_id)
        return [manager for (owner_org, owner_id, _), manager in self._by_user.items()
                if owner_org == org_id and (user_id is None or user_id == owner_id) and manager.connected]

    def relay_for_user(self, user_id: str | None, organization_id: str | None = None) -> PhoneRelayManager | None:
        if not user_id:
            return None
        matches = self.connected_relays(organization_id, user_id=user_id)
        # Never silently choose a PC for an unqualified command.
        return matches[0] if len(matches) == 1 else None

    def relay_for_connection(self, connection_id: str, organization_id: str | None = None) -> PhoneRelayManager | None:
        return next((manager for manager in self.connected_relays(organization_id)
                     if manager.connection_id == connection_id), None)

    def connected_user_ids(self, organization_id: str | None = None) -> list[str]:
        return list(dict.fromkeys(manager.owner_user_id for manager in self.connected_relays(organization_id)))

    def discard_disconnected(self, manager: PhoneRelayManager) -> None:
        # An overlapping reconnect may still be completing its handshake.
        if manager.connected or manager._accepting:
            return
        for key, candidate in list(self._by_user.items()):
            if candidate is manager:
                del self._by_user[key]
        if isinstance(manager, _AuthenticatedRelay):
            manager.authorization = ""

    def reset(self) -> None:
        self._by_user.clear()


wa_bridges = BridgeRegistry("wa")
phone_bridges = BridgeRegistry("phone")


def registry(kind: str) -> BridgeRegistry:
    return wa_bridges if kind == "wa" else phone_bridges


async def authenticated_bridge_user(authorization: str, organization_id: str | None, kind: str = "phone"):
    """Use the same signed-session validation as the CRM API; no PC registry."""
    from forge_backend.api.dependencies import current_user
    from forge_backend.core.database import get_session_factory
    from forge_backend.services.bridge_pairing import relay_credential
    authorization, connection_id = relay_credential(authorization, kind, organization_id)
    context = current_organization_id.set(current_organization_id.get())
    try:
        # Bound both pool acquisition and authorization queries. A temporary
        # database stall must fail closed without permanently revoking a login.
        async with asyncio.timeout(BRIDGE_AUTH_TIMEOUT_SECONDS):
            async with get_session_factory()() as db:
                user = await current_user(authorization=authorization, db=db,
                                          session_cookie=None, organization_id=organization_id, passive="1")
                user._forge_bridge_connection = connection_id
                return user
    finally:
        current_organization_id.reset(context)


async def serve_relay(websocket: WebSocket, kind: str) -> None:
    """Accept only a relay bound to an authenticated CRM session."""
    from starlette.websockets import WebSocketDisconnect

    authorization = websocket.headers.get("authorization", "")
    if kind not in {"phone", "wa"} or not authorization.startswith("Bearer "):
        await close_relay_socket(websocket, code=4401)
        return
    try:
        user = await authenticated_bridge_user(authorization, websocket.headers.get("x-organization-id"), kind)
        organization_id, user_id = user._forge_organization_id, user.id
        session_id = user._forge_bridge_connection
    except HTTPException as exc:
        await close_relay_socket(websocket, code=4401 if exc.status_code in (401, 403, 404, 409) else 1011)
        return
    except Exception:
        # A database or network error is not evidence of revoked credentials.
        await close_relay_socket(websocket, code=1011)
        return
    relays = registry(kind)
    manager = relays.manager_for(user_id, organization_id, connection_key=session_id)
    manager.authorization = authorization

    tenant = current_organization_id.set(organization_id)
    try:
        manager._accepting += 1
        try:
            await manager.accept(websocket)
        except PhoneRelayError as exc:
            log.warning("%s relay rejected: %s", kind, exc)
            return
        finally:
            manager._accepting -= 1
            relays.discard_disconnected(manager)
        log.info("%s relay accepted organization_id=%s user_id=%s", kind, organization_id, user_id)
        watchdog = asyncio.create_task(manager.watch_connection(websocket))
        try:
            while True:
                raw = await websocket.receive_text()
                if manager._socket is not websocket or watchdog.done():
                    break
                await manager.dispatch_incoming(raw)
        except WebSocketDisconnect:
            log.info("%s relay disconnected organization_id=%s user_id=%s", kind, organization_id, user_id)
        finally:
            # Remove the disconnected socket before awaiting the watchdog.
            # ASGI cancellation must not interrupt registry/pending-command cleanup.
            with CancelScope(shield=True):
                await manager.release(websocket)
                relays.discard_disconnected(manager)
                watchdog.cancel()
                await asyncio.gather(watchdog, return_exceptions=True)
    finally:
        current_organization_id.reset(tenant)
