from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from forge_backend.core.config import settings


def _fernet(label: str) -> Fernet:
    # Fernet needs a 32-byte urlsafe-base64 key. Derive it from the same
    # FORGE_SECRET_KEY that signs login tokens, with a fixed, distinct label
    # per use case so none of these derived keys can ever collide with each
    # other or with the one create_token/verify_token produce from the same
    # secret. Never change an existing label — that would silently make
    # every value already encrypted under it unrecoverable.
    key = hashlib.sha256(f"forge-{label}-secret:{settings.secret_key}".encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt_secret(plaintext: str) -> str:
    """Mailbox passwords. Label: "mailbox" (kept as originally "forge-mailbox-secret" below)."""
    if not plaintext:
        return ""
    return _fernet("mailbox").encrypt(plaintext.encode()).decode()


def decrypt_secret(token: str) -> str:
    if not token:
        return ""
    try:
        return _fernet("mailbox").decrypt(token.encode()).decode()
    except (InvalidToken, ValueError):
        return ""


def encrypt_lead_pii(plaintext: str) -> str:
    """SSN, EIN, DOB, bank account on a Lead. Separate key from mailbox secrets."""
    if not plaintext:
        return ""
    return _fernet("lead-pii").encrypt(plaintext.encode()).decode()


def decrypt_lead_pii(token: str) -> str:
    if not token:
        return ""
    try:
        return _fernet("lead-pii").decrypt(token.encode()).decode()
    except (InvalidToken, ValueError):
        return ""


def encrypt_api_key(plaintext: str) -> str:
    """Provider API keys held in the key pool. Own label — a leak of this
    store must never expose mailbox passwords or lead PII, or vice versa."""
    if not plaintext:
        return ""
    return _fernet("api-key-pool").encrypt(plaintext.encode()).decode()


def decrypt_api_key(token: str) -> str:
    if not token:
        return ""
    try:
        return _fernet("api-key-pool").decrypt(token.encode()).decode()
    except (InvalidToken, ValueError):
        return ""
