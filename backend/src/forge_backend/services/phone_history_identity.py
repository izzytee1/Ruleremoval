"""Identity for separate PBAP call rows reported within the same timestamp."""
from hashlib import sha256
import json

from forge_backend.services.lead_identity import normalize_phone


def call_history_key(phone: str, timestamp: str, direction: str, occurrence: object) -> str | None:
    # Older engines report no occurrence. Only the present row can be imported.
    ordinal = 1 if occurrence is None else occurrence
    if type(ordinal) is not int or not 1 <= ordinal <= 1000 or not phone or not timestamp:
        return None
    payload = [normalize_phone(phone) or phone, timestamp, direction, ordinal]
    return "pbap:" + sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()


def call_history_direction(value: object) -> str:
    return {
        "incoming": "inbound", "inbound": "inbound",
        "outgoing": "outbound", "outbound": "outbound", "missed": "missed",
    }.get(str(value or "").strip().lower(), "unknown")
