"""Recognizes a standard delivery-failure bounce email (RFC 3464).

Only the structured multipart/report; report-type=delivery-status format is
parsed — this is what Gmail, Outlook, IONOS, Postfix, Exchange, and every
other major mail system actually sends when a message can't be delivered. A
provider using a non-standard, free-text-only bounce has to be handled by
hand; this deliberately does not guess from prose, because a wrong guess
means a real customer's working email gets marked invalid, which costs far
more than missing an occasional oddly-formatted bounce.

A permanent failure (Action: failed, or a 5xx Status code) means the address
does not exist and should stop being sent to. A temporary one (Action:
delayed, a 4xx Status) means try again later — a full mailbox or a server
hiccup, not a dead address — and is never treated as invalid here.

RFC 3464 §2.1 lays the message/delivery-status body out as one field-group
per message/recipient, each looking like a small header block. Python's own
email parser already understands message/* as an encapsulated sub-message,
so get_payload() on the delivery-status part hands back a list of Message
objects — one per group — with the fields available as ordinary headers via
.items(). A manual, line-based fallback covers the rare case where that
structured form doesn't come back as expected.
"""

from __future__ import annotations

from dataclasses import dataclass
from email import message_from_bytes
from email.message import Message

__all__ = ["BounceReport", "parse_bounce"]


@dataclass(frozen=True)
class BounceReport:
    recipient: str
    permanent: bool
    status: str | None
    diagnostic: str | None


def _delivery_status_part(msg: Message) -> Message | None:
    for part in msg.walk():
        if part.get_content_type() == "message/delivery-status":
            return part
    return None


def _field_groups(status_part: Message) -> list[dict[str, str]]:
    payload = status_part.get_payload()
    if isinstance(payload, list):
        return [{key.lower(): value.strip() for key, value in group.items()} for group in payload]
    # Fallback: not parsed as nested sub-messages — read it as plain text and
    # split on the blank lines RFC 3464 uses to separate field groups.
    text = status_part.get_payload(decode=True)
    if text is not None:
        charset = status_part.get_content_charset() or "utf-8"
        try:
            text = text.decode(charset, errors="replace")
        except LookupError:
            text = text.decode("utf-8", errors="replace")
    elif isinstance(payload, str):
        text = payload
    else:
        return []
    groups = []
    for block in text.split("\n\n"):
        if not block.strip():
            continue
        fields: dict[str, str] = {}
        for line in block.splitlines():
            if ":" not in line or line.startswith((" ", "\t")):
                continue
            key, _, value = line.partition(":")
            fields[key.strip().lower()] = value.strip()
        if fields:
            groups.append(fields)
    return groups


def _is_delivery_status_report(msg: Message) -> bool:
    # Checked across the whole tree, not just the top level -- a relay or
    # security gateway can wrap a real DSN one layer deeper (inside an outer
    # multipart/mixed), and _delivery_status_part's own msg.walk() would find
    # the nested message/delivery-status part fine if this gate let it try.
    for part in msg.walk():
        if part.get_content_type() == "multipart/report" and "delivery-status" in str(part.get_param("report-type", "")).lower():
            return True
    return False


def parse_bounce(raw: bytes) -> BounceReport | None:
    try:
        msg = message_from_bytes(raw)
    except Exception:
        return None
    if not _is_delivery_status_report(msg):
        return None

    status_part = _delivery_status_part(msg)
    if status_part is None:
        return None
    groups = _field_groups(status_part)
    if not groups:
        return None

    # The first group is per-message fields (Reporting-MTA, Arrival-Date);
    # the rest are per-recipient. Some MTAs collapse everything into one
    # group instead, so fall back to scanning all of them.
    reports: list[BounceReport] = []
    for group in groups[1:] or groups:
        final_recipient = group.get("final-recipient") or group.get("original-recipient")
        if not final_recipient:
            continue
        address = final_recipient.split(";", 1)[-1].strip().strip("<>").lower()
        if not address:
            continue
        action = group.get("action", "").strip().lower()
        status = group.get("status")
        if not action and not status:
            continue
        permanent = action == "failed" or bool(status and status.startswith("5"))
        reports.append(BounceReport(recipient=address, permanent=permanent, status=status,
                                    diagnostic=group.get("diagnostic-code")))
    if not reports:
        return None
    # A DSN naming several recipients (a To and a Cc both reported in one
    # message) must not let an early "delivered" entry hide a real failure
    # reported later in the same message.
    failed = [r for r in reports if r.permanent or (r.status and r.status.startswith("4"))]
    return failed[0] if failed else reports[0]
