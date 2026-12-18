"""Signed, tenant-bound tracking paths. A pixel request is not proof of a human read."""
import hashlib
import hmac
import re
from forge_backend.core.config import settings

_COMPONENT = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")


def _signature(token: str, organization_id: str) -> str:
    return hmac.new(settings.secret_key.encode(), f"email-open-v1:{organization_id}:{token}".encode(), hashlib.sha256).hexdigest()


def tracking_path(token: str, organization_id: str | None) -> str:
    if not organization_id:
        if settings.env == "production":
            raise RuntimeError("Organization context is required for tracking")
        return f"/api/v1/email/tracking/{token}.gif"
    if not _COMPONENT.fullmatch(token) or not _COMPONENT.fullmatch(organization_id):
        raise ValueError("Invalid tracking identity")
    return f"/api/v1/email/tracking/{token}.{organization_id}.{_signature(token, organization_id)}.gif"


def parse_tracking_token(value: str) -> tuple[str, str | None] | None:
    parts = value.split(".")
    if len(parts) == 1 and settings.env != "production" and _COMPONENT.fullmatch(value):
        return value, None
    if len(parts) != 3:
        return None
    token, organization_id, signature = parts
    if not _COMPONENT.fullmatch(token) or not _COMPONENT.fullmatch(organization_id) or not re.fullmatch(r"[0-9a-f]{64}", signature):
        return None
    if not hmac.compare_digest(signature, _signature(token, organization_id)):
        return None
    return token, organization_id
