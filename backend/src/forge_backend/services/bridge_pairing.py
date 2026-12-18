"""Short-lived browser approval for native bridges; no passwords or saved CRM tokens.

Pending requests live in the same process as the live relay registry. A restart
invalidates them. The only credential returned is scoped to a bridge kind,
organization and connection, and is revoked with its parent CRM session.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import secrets
import time
from urllib.parse import urlencode
from fastapi import HTTPException
from forge_backend.core.config import settings
from forge_backend.core.database import as_utc
from forge_backend.core.security import create_token, verify_token_claims


@dataclass
class PendingPairing:
    kind: str
    secret_hash: str
    expires: float
    approved: dict | None = None
    trusted_launcher: bool = False


_pending: dict[str, PendingPairing] = {}


def _clean():
    now = time.monotonic()
    for key, item in list(_pending.items()):
        if item.expires <= now:
            del _pending[key]


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _key(kind: str, organization_id: str, connection_id: str) -> str:
    return hmac.new(settings.secret_key.encode(), f"bridge:{kind}:{organization_id}:{connection_id}".encode(), hashlib.sha256).hexdigest()


def start(kind: str, *, trusted_launcher: bool = False) -> dict:
    _clean()
    if len(_pending) >= 256:
        raise HTTPException(429, "Too many pending bridge connections")
    if not settings.origin_list:
        raise HTTPException(503, "CRM browser origin is not configured")
    origin = settings.origin_list[0]
    if not origin.startswith("https://") and not origin.startswith(("http://127.0.0.1:", "http://localhost:")):
        raise HTTPException(503, "CRM browser origin must be secure")
    connection_id = secrets.token_hex(16)
    secret = secrets.token_urlsafe(32)
    _pending[connection_id] = PendingPairing(kind, _digest(secret), time.monotonic() + 300, trusted_launcher=trusted_launcher)
    return {"id": connection_id, "secret": secret, "code": connection_id[-8:].upper(),
            "url": origin + "/?" + urlencode({"bridge_pair": connection_id}), "expires_in_seconds": 300}


def details(connection_id: str) -> dict:
    _clean()
    item = _pending.get(connection_id)
    if not item or item.approved:
        raise HTTPException(404, "Bridge request expired or already approved")
    return {"kind": item.kind, "code": connection_id[-8:].upper(), "trusted_launcher": item.trusted_launcher}


def approve(connection_id: str, user) -> None:
    if getattr(user, "_forge_work_actor_id", None):
        raise HTTPException(403, "Connect native engines from your own signed-in account")
    details(connection_id)
    item = _pending[connection_id]
    session = getattr(user, "_forge_session", None)
    if session is None:
        raise HTTPException(401, "Sign in required")
    ttl = int((as_utc(session.expires_at) - datetime.now(timezone.utc)).total_seconds())
    if ttl <= 0:
        raise HTTPException(401, "Session expired")
    org = user._forge_organization_id
    signed = create_token(user.id, _key(item.kind, org, connection_id), ttl, user.token_version or 0, session_id=session.id)
    item.approved = {"token": f"bridge.{connection_id}.{signed}", "organizationId": org,
                     "user": {"id": user.id, "name": user.display_name}, "expiresAt": as_utc(session.expires_at).isoformat()}


def poll(connection_id: str, secret: str) -> dict:
    _clean()
    item = _pending.get(connection_id)
    if not item or not hmac.compare_digest(item.secret_hash, _digest(secret)):
        raise HTTPException(404, "Bridge request expired or invalid")
    if item.approved is None:
        return {"pending": True}
    del _pending[connection_id]
    return item.approved


def relay_credential(authorization: str, kind: str, organization_id: str | None) -> tuple[str, str]:
    """Validate the scoped credential, then reuse the normal persisted-session check.

    Ordinary CRM API credentials are not relay credentials.
    A scoped token is never a valid bearer token for an ordinary API endpoint.
    """
    token = authorization.removeprefix("Bearer ")
    if not token.startswith("bridge."):
        raise HTTPException(401, "A paired bridge credential is required")
    try:
        _, connection_id, signed = token.split(".", 2)
    except ValueError:
        raise HTTPException(401, "Invalid bridge credential")
    if not organization_id or len(connection_id) != 32:
        raise HTTPException(401, "Invalid bridge credential")
    claims = verify_token_claims(signed, _key(kind, organization_id, connection_id))
    if not claims:
        raise HTTPException(401, "Invalid or expired bridge credential")
    internal = create_token(claims.user_id, settings.secret_key, 30, claims.token_version, session_id=claims.session_id)
    return "Bearer " + internal, connection_id
