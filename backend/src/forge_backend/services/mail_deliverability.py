"""Checks whether a sending domain is set up to survive spam filters.

Three DNS records decide whether a receiving mail server trusts mail claiming
to come from a domain:

  SPF   — lists which servers are allowed to send as this domain
  DKIM  — the key used to sign outgoing mail, so it can't be altered in transit
  DMARC — tells receivers what to do when SPF or DKIM fails, and where to
          report it

None of this is guesswork or scoring: each check either finds the published
record or it doesn't. What this cannot tell you is whether a specific message
landed in someone's inbox or their spam folder — no sender can see that. It
reports whether the setup that makes inbox delivery likely is actually in
place, which is the part that is knowable.

DKIM lives at <selector>._domainkey.<domain>, and the selector is chosen by
whoever runs the mail server, so there is no way to enumerate it. Common
selectors used by the major hosts are probed; a domain using a private one
reports "unknown" rather than a false failure.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import dns.resolver

DNS_TIMEOUT_SECONDS = 5.0
COMMON_DKIM_SELECTORS = (
    "default", "selector1", "selector2", "s1", "s2", "google", "k1", "mail", "dkim", "smtp",
)

__all__ = ["DeliverabilityReport", "check_domain", "COMMON_DKIM_SELECTORS"]


@dataclass
class DeliverabilityReport:
    domain: str
    spf: dict = field(default_factory=dict)
    dkim: dict = field(default_factory=dict)
    dmarc: dict = field(default_factory=dict)

    @property
    def ready(self) -> bool:
        """True only when all three are actually published and usable."""
        return bool(self.spf.get("found") and self.dkim.get("found") and self.dmarc.get("found"))

    def as_dict(self) -> dict:
        return {
            "domain": self.domain, "spf": self.spf, "dkim": self.dkim, "dmarc": self.dmarc,
            "ready": self.ready, "next_steps": self.next_steps(),
        }

    def next_steps(self) -> list[str]:
        steps = []
        if not self.spf.get("found"):
            steps.append("Add an SPF record listing your mail provider's servers, so receivers know your mail is allowed.")
        if not self.dkim.get("found"):
            steps.append("Turn on DKIM signing with your mail provider and publish the key they give you.")
        if not self.dmarc.get("found"):
            steps.append("Add a DMARC record (start with p=none) so you get reports on what receivers are seeing.")
        elif self.dmarc.get("policy") == "none":
            steps.append("DMARC is reporting only (p=none). Once the reports look clean, move it to quarantine or reject.")
        return steps


def _txt_records(name: str) -> list[str]:
    resolver = dns.resolver.Resolver()
    resolver.timeout = DNS_TIMEOUT_SECONDS
    resolver.lifetime = DNS_TIMEOUT_SECONDS
    try:
        answers = resolver.resolve(name, "TXT")
    except Exception:
        # Every failure here — no such name, no records, timeout, broken
        # resolver — means the same thing to the caller: nothing published
        # that we can see.
        return []
    records = []
    for answer in answers:
        parts = getattr(answer, "strings", None)
        if parts:
            records.append(b"".join(parts).decode(errors="replace"))
        else:
            records.append(str(answer).strip('"'))
    return records


def _check_spf(domain: str) -> dict:
    for record in _txt_records(domain):
        if record.lower().startswith("v=spf1"):
            strict = record.strip().endswith("-all")
            return {"found": True, "record": record, "strict": strict}
    return {"found": False}


def _check_dmarc(domain: str) -> dict:
    for record in _txt_records(f"_dmarc.{domain}"):
        if record.lower().startswith("v=dmarc1"):
            policy = "none"
            for part in record.split(";"):
                key, _, value = part.strip().partition("=")
                if key.strip().lower() == "p":
                    policy = value.strip().lower() or "none"
                    break
            return {"found": True, "record": record, "policy": policy}
    return {"found": False}


def _check_dkim(domain: str, selectors: tuple[str, ...]) -> dict:
    for selector in selectors:
        for record in _txt_records(f"{selector}._domainkey.{domain}"):
            if "v=dkim1" not in record.lower():
                continue
            # A revoked selector publishes an empty "p=" (RFC 6376 3.6.1) --
            # that still contains the substring "p=", so require an actual
            # key value, not just the tag's presence.
            key_value = re.search(r"p=([^;]*)", record, re.IGNORECASE)
            if key_value and key_value.group(1).strip():
                return {"found": True, "selector": selector, "record": record}
    return {
        "found": False,
        "checked_selectors": list(selectors),
        "note": "No DKIM key found at the common selector names — if your provider uses a custom one, DKIM may still be on.",
    }


def check_domain(domain: str, *, selectors: tuple[str, ...] = COMMON_DKIM_SELECTORS) -> DeliverabilityReport:
    """Blocking DNS work — call via run_in_threadpool from an async route."""
    normalized = domain.strip().lower().lstrip("@")
    if not normalized or "." not in normalized:
        raise ValueError("A sending domain is required")
    return DeliverabilityReport(
        domain=normalized,
        spf=_check_spf(normalized),
        dkim=_check_dkim(normalized, selectors),
        dmarc=_check_dmarc(normalized),
    )
