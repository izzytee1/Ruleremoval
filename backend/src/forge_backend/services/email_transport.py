from __future__ import annotations

import logging
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, formatdate, getaddresses, make_msgid
from pathlib import Path
from typing import Callable, Iterable
from uuid import uuid4

from forge_backend.core.config import settings


_log = logging.getLogger("uvicorn.error")


def _smtp_data_diagnostic(reply: bytes | str, smtp_code: int) -> tuple[str, str]:
    """Keep only a validated status and fixed labels, never the raw SMTP reply."""
    raw = reply[:4096]
    detail = raw.decode("ascii", errors="replace") if isinstance(raw, bytes) else raw
    match = re.search(r"(?m)^\s*(?:[45][0-9]{2}[- ])?([45]\.[0-9]{1,3}\.[0-9]{1,3})(?=\s|$)", detail)
    enhanced = match[1] if match and match[1][0] == str(smtp_code)[0] else "not_provided"
    detail = detail.lower()
    reasons = (
        ("missing_required_header", ("missing required header", "required header missing")),
        ("sender_authentication_policy", ("dmarc", "dkim", "spf")),
        ("message_size", ("message too large", "message size", "size limit")),
        ("mailbox_quota", ("quota exceeded", "mailbox full")),
        ("rate_limit", ("rate limit", "sending limit", "too many messages")),
        ("spam_filter", ("identified as spam", "classified as spam", "spam detected")),
        ("server_policy", ("policy restrictions", "policy violation", "rejected by policy")),
    )
    reason = next(
        (name for name, phrases in reasons if any(re.search(r"\b" + re.escape(phrase) + r"\b", detail) for phrase in phrases)),
        "not_classified",
    )
    return enhanced, reason


def _diagnostic(stage: str, problem: str, code: int | None = None, reply: bytes | str = b"") -> str:
    reference = uuid4().hex[:12]
    code = code if isinstance(code, int) and 400 <= code <= 599 else None
    enhanced, reason = _smtp_data_diagnostic(reply, code) if code else ("not_provided", "not_classified")
    _log.warning("SMTP failure ref=%s stage=%s code=%s enhanced_status=%s reply_category=%s",
                 reference, stage, code, enhanced, reason)
    status = f" (SMTP {code}" + (f" / {enhanced}" if enhanced != "not_provided" else "") + ")" if code else ""
    explanation = reason.replace("_", " ") if reason != "not_classified" else "no specific reason available"
    return f"{problem}{status}. {explanation}. Reference: {reference}"


class EmailTransportError(RuntimeError):
    pass


class EmailRejected(EmailTransportError):
    """Definitive non-acceptance, not an ambiguous transport loss."""


class EmailNotTransmitted(EmailRejected):
    """The SMTP conversation stopped before the message could be accepted.

    A later attempt is safe. This must not be treated as an uncertain delivery.
    """


class EmailRecipientsRefused(EmailRejected):
    """The mail server rejected every recipient outright, at send time.

    This is the one case worth telling apart from a generic delivery
    failure: the server is saying right now, plainly, which address it
    refused and why — not a network hiccup, not "try again later".
    """

    def __init__(self, refused: dict[str, tuple[int, bytes | str]], diagnostic: str = "The mail server refused every recipient"):
        self.refused = refused
        super().__init__(diagnostic)

    def invalid_addresses(self) -> list[str]:
        """Only explicit permanent mailbox-not-found evidence invalidates an address."""
        addresses = []
        for address, (code, raw_detail) in self.refused.items():
            detail = raw_detail.decode(errors="replace") if isinstance(raw_detail, bytes) else str(raw_detail)
            if 500 <= code < 600 and any(marker in detail.lower() for marker in (
                "5.1.1", "user unknown", "mailbox not found",
            )):
                addresses.append(address)
        return addresses


class EmailPartialDelivery(EmailTransportError):
    """SMTP accepted some recipients and refused others. Do not retry the entire send."""

    def __init__(self, refused: dict[str, tuple[int, bytes | str]], message_id: str):
        self.refused = refused
        self.message_id = message_id
        super().__init__("Some recipients were accepted and others refused. Check delivery before retrying.")


def configured(smtp_host: str, smtp_username: str, smtp_password: str) -> bool:
    return bool(smtp_host and smtp_username and smtp_password)


def recipient_addresses(to: str, cc: str | None = None, bcc: str | None = None) -> list[str]:
    """Use the exact same SMTP envelope addresses for policy and delivery."""
    # getaddresses parses strictly: a single empty string among the header
    # values makes it discard the whole list, so an ordinary message with no Cc
    # and no Bcc would lose its recipient. Only pass the headers that exist.
    recipients: dict[str, str] = {}
    for value in (to, cc, bcc):
        if not value or not value.strip():
            continue
        if "\r" in value or "\n" in value:
            raise EmailRejected("Invalid email recipient header")
        for _, address in getaddresses([value.strip()]):
            local, separator, domain = address.rpartition("@")
            if not separator or not local or not domain:
                raise EmailRejected("At least one valid email recipient is required")
            # CRM identity matching is case-insensitive. Keep the first
            # spelling and To/CC/BCC precedence, without duplicating RCPT.
            recipients.setdefault(address.casefold(), address)
    if not recipients:
        raise EmailRejected("At least one valid email recipient is required")
    return list(recipients.values())


def send_email(
    *,
    sender_name: str,
    sender_address: str,
    to: str,
    cc: str | None,
    bcc: str | None,
    subject: str,
    body: str,
    html: str | None = None,
    attachments: Iterable[tuple[str, str, bytes]] = (),
    smtp_host: str,
    smtp_port: int,
    smtp_use_tls: bool,
    smtp_username: str,
    smtp_password: str,
    sent_copy: Callable[[EmailMessage], None] | None = None,
    message_id: str | None = None,
) -> str:
    if not configured(smtp_host, smtp_username, smtp_password):
        raise EmailRejected("Email is not configured for this mailbox")
    if settings.env == "production" and smtp_port != 465 and not smtp_use_tls:
        raise EmailRejected("Production email delivery requires TLS")
    try:
        message = EmailMessage()
        message["From"] = formataddr((sender_name or "", sender_address))
        message["To"] = to
        if cc:
            message["Cc"] = cc
        message["Subject"] = subject
        message["Date"] = formatdate(localtime=False, usegmt=True)
        message["Message-ID"] = message_id or make_msgid(domain=sender_address.rsplit("@", 1)[-1] if "@" in sender_address else None)
        message.set_content(body)
        if html:
            message.add_alternative(html, subtype="html")
        for filename, content_type, content in attachments:
            maintype, _, subtype = (content_type or "application/octet-stream").partition("/")
            message.add_attachment(content, maintype=maintype or "application", subtype=subtype or "octet-stream", filename=Path(filename).name)
        recipients = recipient_addresses(to, cc, bcc)
    except (ValueError, TypeError) as exc:
        raise EmailRejected("Invalid email message or attachment header") from None
    # After the SMTP server accepts the message, a failing QUIT cannot
    # undo that acceptance or justify telling the user to send it again.
    accepted = False
    primary_error = None
    stage = "connection"
    try:
        if smtp_port == 465:
            connection = smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=30, context=ssl.create_default_context())
        else:
            connection = smtplib.SMTP(smtp_host, smtp_port, timeout=30)
        with connection as client:
            try:
                if smtp_use_tls and smtp_port != 465:
                    client.starttls(context=ssl.create_default_context())
                stage = "authentication"
                client.login(smtp_username, smtp_password)
                stage = "message"
                refused = client.send_message(message, from_addr=sender_address, to_addrs=recipients)
                if refused:
                    raise EmailPartialDelivery(refused, message["Message-ID"] or "")
                accepted = True
            except (OSError, smtplib.SMTPException, EmailPartialDelivery) as exc:
                primary_error = exc
                raise
    except (OSError, smtplib.SMTPException, EmailPartialDelivery) as exc:
        if not accepted:
            error = primary_error or exc
            if isinstance(error, EmailPartialDelivery):
                raise error
            if isinstance(error, smtplib.SMTPRecipientsRefused):
                codes = {code for code, _ in error.recipients.values()}
                code = next(iter(codes)) if len(codes) == 1 else None
                detail = next(iter(error.recipients.values()))[1] if len(codes) == 1 else b""
                raise EmailRecipientsRefused(error.recipients, _diagnostic("RCPT", "The mail server refused every recipient", code, detail)) from None
            if isinstance(error, smtplib.SMTPAuthenticationError):
                raise EmailRejected(_diagnostic("AUTH", "Mail server rejected the outgoing login", error.smtp_code, error.smtp_error)) from None
            if isinstance(error, smtplib.SMTPSenderRefused):
                raise EmailRejected(_diagnostic("MAIL", "Mail server rejected the sender", error.smtp_code, error.smtp_error)) from None
            if isinstance(error, smtplib.SMTPDataError):
                raise EmailRejected(_diagnostic("DATA", "Mail server rejected the message", error.smtp_code, error.smtp_error)) from None
            if stage == "message":
                raise EmailTransportError(_diagnostic("MESSAGE", "Email acceptance could not be confirmed. Check before retrying.")) from None
            problem = "Outgoing mail login could not be verified. Check before retrying." if stage == "authentication" else "Could not open the outgoing mail connection. Check before retrying."
            raise EmailNotTransmitted(_diagnostic(stage.upper(), problem)) from None
    if sent_copy is not None:
        sent_copy(message)
    return message["Message-ID"] or ""
