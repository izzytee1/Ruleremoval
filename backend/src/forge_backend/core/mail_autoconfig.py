"""Guesses IMAP/SMTP server settings for a rep's email address.

No network calls happen here — this only produces a list of candidate
servers to actually try connecting to (services/mail_autoconnect.py does
that part). Keeping this pure makes it fast to test and easy to extend
with more guesses later.
"""

from __future__ import annotations

from dataclasses import dataclass

# Google and Microsoft's consumer/business mail requires signing in through
# their own login screen (OAuth) — a plain password doesn't work against
# their IMAP/SMTP servers anymore. Reps with those addresses need a
# different connection method we don't build here; fail clearly instead of
# silently trying and failing.
BLOCKED_DOMAINS = {
    "gmail.com", "googlemail.com",
    "outlook.com", "hotmail.com", "hotmail.co.uk", "live.com", "msn.com", "office365.com",
}


class UnsupportedProviderError(ValueError):
    pass


@dataclass(frozen=True)
class TransportCandidate:
    label: str
    imap_host: str
    imap_port: int
    smtp_host: str
    smtp_port: int
    smtp_use_tls: bool


def domain_of(email_address: str) -> str:
    return email_address.strip().lower().rsplit("@", 1)[-1]


def guess_candidates(email_address: str) -> list[TransportCandidate]:
    normalized = email_address.strip().lower()
    if normalized.count("@") != 1 or normalized.startswith("@") or normalized.endswith("@"):
        raise ValueError("Enter a valid email address")
    domain = domain_of(normalized)
    if "." not in domain:
        raise ValueError("Enter a full email address")
    if domain in BLOCKED_DOMAINS:
        raise UnsupportedProviderError(
            f"{domain} needs its own sign-in screen (not a plain password) — "
            "connect a private business email instead"
        )

    host_pairs = [
        (f"imap.{domain}", f"smtp.{domain}"),
        (f"mail.{domain}", f"mail.{domain}"),
        (f"imap.{domain}", f"mail.{domain}"),
        (domain, domain),
    ]

    seen: set[tuple[str, int, str, int]] = set()
    candidates: list[TransportCandidate] = []
    for imap_host, smtp_host in host_pairs:
        for smtp_port, smtp_use_tls in ((587, True), (465, False)):
            key = (imap_host, 993, smtp_host, smtp_port)
            if key in seen:
                continue
            seen.add(key)
            candidates.append(TransportCandidate(
                label=f"{imap_host} / {smtp_host}:{smtp_port}",
                imap_host=imap_host, imap_port=993,
                smtp_host=smtp_host, smtp_port=smtp_port, smtp_use_tls=smtp_use_tls,
            ))
    return candidates
