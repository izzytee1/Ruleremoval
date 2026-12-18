"""Tries each guessed server until one actually accepts the rep's login.

Nothing here is reported back as "connected" unless a real IMAP login and a
real SMTP login both succeeded against that candidate (SMTP only for an explicit
send-only mailbox) — no guess is ever
assumed to work.
"""

from __future__ import annotations

import imaplib
import smtplib
import ssl
import dns.exception
import dns.resolver
from dataclasses import dataclass

from forge_backend.core.config import settings
from forge_backend.core.mail_autoconfig import (
    TransportCandidate,
    UnsupportedProviderError,
    guess_candidates,
)

CONNECT_TIMEOUT_SECONDS = 8

__all__ = ["ConnectedMailbox", "MailAutoconnectError", "UnsupportedProviderError", "autoconnect"]


class MailAutoconnectError(RuntimeError):
    pass


@dataclass(frozen=True)
class ConnectedMailbox:
    label: str
    login_username: str
    imap_host: str
    imap_port: int
    imap_use_ssl: bool
    smtp_host: str
    smtp_port: int
    smtp_use_tls: bool


def _try_imap_login(host: str, port: int, username: str, password: str) -> bool:
    try:
        client = imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context(), timeout=CONNECT_TIMEOUT_SECONDS)
    except (OSError, imaplib.IMAP4.error):
        return False
    try:
        client.login(username, password)
        return True
    except (OSError, imaplib.IMAP4.error):
        return False
    finally:
        try:
            client.logout()
        except Exception:
            pass


def _try_smtp_login(host: str, port: int, username: str, password: str, use_tls: bool) -> bool:
    if settings.env == "production" and port != 465 and not use_tls:
        return False
    # Port 465 is implicit TLS -- the socket must be wrapped in TLS before any
    # SMTP command, never STARTTLS'd partway through. Trying a plain socket
    # there either fails outright or, on a server that tolerates a plaintext
    # handshake, would log in and send over cleartext.
    try:
        if port == 465:
            client = smtplib.SMTP_SSL(host, port, timeout=CONNECT_TIMEOUT_SECONDS, context=ssl.create_default_context())
        else:
            client = smtplib.SMTP(host, port, timeout=CONNECT_TIMEOUT_SECONDS)
    except (OSError, smtplib.SMTPException):
        return False
    try:
        if use_tls and port != 465:
            client.starttls(context=ssl.create_default_context())
        client.login(username, password)
        return True
    except (OSError, smtplib.SMTPException):
        return False
    finally:
        try:
            client.quit()
        except Exception:
            pass


def _try_candidate(candidate: TransportCandidate, email_address: str, password: str, *, send_only: bool = False) -> bool:
    if not send_only and not _try_imap_login(candidate.imap_host, candidate.imap_port, email_address, password):
        return False
    return _try_smtp_login(candidate.smtp_host, candidate.smtp_port, email_address, password, candidate.smtp_use_tls)


def _ionos_domain(email_address: str) -> bool:
    domain = email_address.rsplit("@", 1)[-1].strip().lower().rstrip(".")
    if domain == "ionos.com":
        return True
    try:
        records = dns.resolver.resolve(domain + ".", "MX", lifetime=2, search=False)
        hosts = {str(record.exchange).lower().rstrip(".") for record in records}
    except (dns.exception.DNSException, OSError, ValueError):
        return False
    # MX is only a provider hint; credentials are never sent to DNS results.
    return bool(hosts & {"mx00.ionos.com", "mx01.ionos.com", "mx00.1and1.com", "mx01.1and1.com"})


def _aurora_candidates(email_address: str, setup: str) -> list[TransportCandidate]:
    if setup != "ionos" and not (setup == "auto" and _ionos_domain(email_address)):
        raise UnsupportedProviderError(
            "Could not detect the mail provider. If this is IONOS Mail Basic or Business, choose IONOS and retry."
        )
    return [TransportCandidate("IONOS", "imap.ionos.com", 993, "smtp.ionos.com", 465, False)]


def autoconnect(email_address: str, password: str, setup: str | None = None, *, send_only: bool = False) -> ConnectedMailbox:
    """Blocking — call this via run_in_threadpool from an async route."""
    candidates = _aurora_candidates(email_address, setup) if setup else guess_candidates(email_address)
    for candidate in candidates:
        if _try_candidate(candidate, email_address, password, **({"send_only": True} if send_only else {})):
            return ConnectedMailbox(
                label=candidate.label,
                login_username=email_address,
                imap_host="" if send_only else candidate.imap_host, imap_port=candidate.imap_port, imap_use_ssl=True,
                smtp_host=candidate.smtp_host, smtp_port=candidate.smtp_port, smtp_use_tls=candidate.smtp_use_tls,
            )
    tried = ", ".join(f"{c.imap_host}/{c.smtp_host}:{c.smtp_port}" for c in candidates)
    raise MailAutoconnectError(
        f"Could not connect automatically — wrong password, or this provider needs settings entered by hand. Tried: {tried}"
    )
