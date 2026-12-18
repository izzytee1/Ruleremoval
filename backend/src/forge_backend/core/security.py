"""Password hashing and login tokens.

Stdlib only — no new dependency. Passwords use PBKDF2-SHA256 (OWASP's
minimum-iteration recommendation). Tokens carry a signed identity, expiry, account version and unique session ID.
Authentication additionally requires a live database session.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import time
from typing import NamedTuple
from uuid import uuid4, UUID

PBKDF2_ITERATIONS = 600_000


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, iterations_text, salt_hex, digest_hex = stored.split("$")
        if algorithm != "pbkdf2_sha256":
            return False
        iterations = int(iterations_text)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except (ValueError, AttributeError):
        return False
    if not 1 <= iterations <= 2_000_000 or len(salt) != 16 or len(expected) != 32:
        return False
    candidate = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(candidate, expected)


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


class TokenClaims(NamedTuple):
    user_id: str
    token_version: int
    session_id: str


def create_token(user_id: str, secret_key: str, ttl_seconds: int, token_version: int = 0, *, session_id: str | None = None) -> str:
    expires_at = int(time.time()) + ttl_seconds
    session_id = session_id or str(uuid4())
    payload = _b64encode(f"{user_id}:{expires_at}:{token_version}:{session_id}".encode("utf-8"))
    signature = hmac.new(secret_key.encode("utf-8"), payload.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{payload}.{signature}"


def verify_token_claims(token: str, secret_key: str) -> TokenClaims | None:
    """Validate a signed token; database revocation is checked separately."""
    if not isinstance(token, str) or len(token) > 1024:
        return None
    try:
        payload, signature = token.split(".", 1)
    except (ValueError, AttributeError):
        return None
    if not payload.isascii() or not signature.isascii():
        return None
    expected_signature = hmac.new(secret_key.encode("utf-8"), payload.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected_signature):
        return None
    try:
        user_id, expires_at_text, version_text, session_id = _b64decode(payload).decode("utf-8").split(":")
        if str(UUID(session_id)) != session_id:
            return None
        expires_at = int(expires_at_text)
        token_version = int(version_text)
    except (ValueError, UnicodeDecodeError):
        return None
    if not user_id or token_version < 0 or expires_at <= int(time.time()):
        return None
    return TokenClaims(user_id, token_version, session_id)


def verify_token(token: str, secret_key: str) -> str | None:
    """Retain the public helper used by the token tests."""
    claims = verify_token_claims(token, secret_key)
    return claims[0] if claims else None
