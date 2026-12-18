from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from typing import Any

EMPTY_VALUES = {"", "—", "-", "none", "null", "unknown"}


def _text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip())


def _normalized_text(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", _text(value).lower())


def _normalized_phone_digits(value: Any) -> str:
    digits = re.sub(r"\D", "", _text(value))
    # A US country-code prefix must not make the same real number look like
    # two different ones ("+1 212 555 0100" vs "212 555 0100") -- matches
    # lead_identity.normalize_phone's own leading-"1" strip, used everywhere
    # else in this codebase for phone identity matching.
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits


def _phones(lead: dict[str, Any]) -> set[str]:
    values = lead.get("phones") or [lead.get("phone")]
    return {digits for value in values for digits in [_normalized_phone_digits(value)] if len(digits) >= 10}


def _emails(lead: dict[str, Any]) -> set[str]:
    values = lead.get("emails") or [lead.get("email")]
    return {_text(value).lower() for value in values if "@" in _text(value)}


def _present(value: Any) -> bool:
    return _text(value).lower() not in EMPTY_VALUES


def _money(value: Any) -> int:
    # A range ("$50,000-100,000", a very ordinary way to record MCA/finance
    # revenue) used to fail Decimal parsing outright and read as 0 -- falsely
    # flagging a lead with real data as missing_revenue/missing_approval.
    # Commas are thousands separators (stripped, not a token break); a
    # hyphen is a range separator, never a minus sign -- these figures are
    # never negative in this domain. Two figures average to one
    # representative amount instead of losing the value entirely.
    text = _text(value).replace(",", "")
    tokens = re.sub(r"[^0-9.\-]", " ", text).replace("-", " ").split()
    amounts = []
    for token in tokens:
        try:
            amounts.append(Decimal(token))
        except InvalidOperation:
            continue
    if not amounts:
        return 0
    return int(sum(amounts) / len(amounts))


def duplicate_groups(leads: list[dict[str, Any]]) -> list[dict[str, Any]]:
    indexes: dict[tuple[str, str], list[int]] = defaultdict(list)
    for index, lead in enumerate(leads):
        company = _normalized_text(lead.get("company") or lead.get("company_name"))
        ein = re.sub(r"\D", "", _text(lead.get("ein")))
        address = _normalized_text(lead.get("address"))
        for phone in _phones(lead):
            indexes[("phone", phone)].append(index)
        for email in _emails(lead):
            indexes[("email", email)].append(index)
        if len(ein) >= 9:
            indexes[("ein", ein)].append(index)
        if company:
            indexes[("company", company)].append(index)
        if company and address:
            indexes[("company_address", f"{company}:{address}")].append(index)

    pair_reasons: dict[tuple[int, int], set[str]] = defaultdict(set)
    for (reason, _), members in indexes.items():
        unique = sorted(set(members))
        if len(unique) < 2:
            continue
        for left_pos, left in enumerate(unique):
            for right in unique[left_pos + 1 :]:
                pair_reasons[(left, right)].add(reason)

    groups: list[dict[str, Any]] = []
    for (left, right), reasons in sorted(pair_reasons.items()):
        strong = {"phone", "email", "ein", "company_address"}
        company_only = reasons == {"company"}
        if company_only:
            continue
        score = min(100, 45 + 20 * len(reasons) + (15 if reasons & strong else 0))
        groups.append({"indexes": [left, right], "reasons": sorted(reasons), "score": score})
    return groups


def data_doctor(leads: list[dict[str, Any]]) -> dict[str, Any]:
    duplicates = duplicate_groups(leads)
    duplicate_map: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for group in duplicates:
        left, right = group["indexes"]
        duplicate_map[left].append({"index": right, "score": group["score"], "reasons": group["reasons"]})
        duplicate_map[right].append({"index": left, "score": group["score"], "reasons": group["reasons"]})

    results: list[dict[str, Any]] = []
    for index, lead in enumerate(leads):
        issues: list[str] = []
        company = lead.get("company") or lead.get("company_name")
        emails = _emails(lead)
        phones = _phones(lead)
        if not _present(company):
            issues.append("missing_company")
        if not phones:
            issues.append("missing_mobile")
        if not emails:
            issues.append("missing_email")
        if not _present(lead.get("approval")) or _money(lead.get("approval")) <= 0:
            issues.append("missing_approval")
        if not _present(lead.get("revenue")) or _money(lead.get("revenue")) <= 0:
            issues.append("missing_revenue")
        if not _present(lead.get("statements") or lead.get("statementText")):
            issues.append("missing_statements")
        confidence = lead.get("confidence")
        if isinstance(confidence, (int, float)) and confidence < 75:
            issues.append("low_confidence")
        if duplicate_map.get(index):
            issues.append("possible_duplicate")
        results.append({
            "index": index,
            "issues": issues,
            "duplicate_candidates": duplicate_map.get(index, []),
            "clear": not issues,
        })
    return {"results": results, "duplicate_groups": duplicates, "issue_count": sum(len(item["issues"]) for item in results)}


def parse_smart_paste(text: str) -> dict[str, Any]:
    source = text.strip()
    emails = sorted(set(re.findall(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", source, re.I)))
    phones = []
    for match in re.findall(r"(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}", source):
        digits = re.sub(r"\D", "", match)
        if digits.startswith("1") and len(digits) == 11:
            digits = digits[1:]
        if len(digits) == 10 and digits not in phones:
            phones.append(digits)
    ein_match = re.search(r"\b(?:EIN|Tax\s*ID)\s*[:#-]?\s*(\d{2}-?\d{7})\b", source, re.I)
    approval_match = re.search(r"\b(?:approval|approved(?:\s+amount)?)\s*[:$-]?\s*\$?([\d,]+(?:\.\d{2})?)", source, re.I)
    revenue_match = re.search(r"\b(?:annual\s+revenue|revenue|sales)\s*[:$-]?\s*\$?([\d,]+(?:\.\d{2})?)", source, re.I)
    company_match = re.search(r"\b(?:company|business|merchant)\s*[:\-]\s*([^\n,;]+)", source, re.I)
    name_match = re.search(r"\b(?:name|owner|contact)\s*[:\-]\s*([^\n,;]+)", source, re.I)
    # [^\S\n]+ keeps the house number and the street name on one line, so a
    # figure on the line above is not swallowed into the address.
    address_match = re.search(r"\b\d{1,6}[^\S\n]+[A-Za-z0-9.' -]+(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Drive|Dr|Lane|Ln|Court|Ct|Way)\b[^\n]*", source, re.I)
    return {
        "company": _text(company_match.group(1)) if company_match else "",
        "name": _text(name_match.group(1)) if name_match else "",
        "phones": phones,
        "emails": emails,
        "address": _text(address_match.group(0)) if address_match else "",
        "ein": ein_match.group(1) if ein_match else "",
        "approval": approval_match.group(1) if approval_match else "",
        "revenue": revenue_match.group(1) if revenue_match else "",
    }
