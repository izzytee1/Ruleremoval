"""Encrypt sensitive scanner staging values before they reach database JSON/text."""
from __future__ import annotations

from forge_backend.core.crypto import decrypt_lead_pii, encrypt_lead_pii


SENSITIVE_FIELDS = {"ssn", "ein", "dob", "date_of_birth", "account_number", "bank_account", "routing_number"}


def encrypt_staged_value(field_name: str, value: str) -> str:
    if field_name.lower() not in SENSITIVE_FIELDS or not value or value.startswith("enc:"):
        return value
    return "enc:" + encrypt_lead_pii(value)


def decrypt_staged_value(value: object) -> str:
    text = str(value or "")
    return decrypt_lead_pii(text[4:]) if text.startswith("enc:") else text


def encrypt_staged_data(data: dict) -> dict:
    result = dict(data)
    for field_name in SENSITIVE_FIELDS & result.keys():
        result[field_name] = encrypt_staged_value(field_name, str(result[field_name] or ""))
    return result
