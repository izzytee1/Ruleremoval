from __future__ import annotations
from forge_backend.services.lead_access import lead_accessible, lead_scope
import math
import re
from uuid import uuid5, NAMESPACE_URL
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.core.crypto import decrypt_lead_pii, encrypt_lead_pii
from forge_backend.models import Lead, LeadContactIdentity, LeadDocument, ScanCompanyResult, ScanDocument, ScanFieldResult, ScanJob
from forge_backend.services.lead_identity import normalize_email, normalize_phone
from forge_backend.services.scanner_sensitive import decrypt_staged_value
from forge_backend.services.scanner_authorization import authorize_scan_actor
from forge_backend.services.whatsapp_enrichment import enrich_scanned_lead_from_whatsapp


def statement_amount(value: object) -> float | None:
    """Preserve the statement amount, including cents, sign and explicit zero."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def round_up_revenue(value: object) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    if number <= 0:
        return number
    increment = 50000.0
    return float(math.ceil(number / increment) * increment)


def display_money(value: float | None) -> str:
    if value is None:
        return ""
    sign = "-" if value < 0 else ""
    return f"{sign}${abs(int(value)):,}"


async def _contact_identity(db: AsyncSession, lead: Lead, contact: dict, source: str = "scanner") -> None:
    name = str(contact.get("name") or "").strip()
    for phone in contact.get("phones") or []:
        if isinstance(phone, dict):
            raw, phone_type = str(phone.get("value") or "").strip(), str(phone.get("type") or "").strip().lower()
        else:
            raw, phone_type = str(phone).strip(), ""
        normalized = normalize_phone(raw)
        if not normalized:
            continue
        existing = await db.scalar(select(LeadContactIdentity).where(LeadContactIdentity.kind == "phone", LeadContactIdentity.normalized_value == normalized))
        if existing is None:
            db.add(LeadContactIdentity(lead_id=lead.id, kind="phone", normalized_value=normalized, display_value=raw, source=source, contact_name=name, phone_type=phone_type))
        elif existing.lead_id == lead.id:
            existing.display_value, existing.contact_name, existing.phone_type = raw, name or existing.contact_name, phone_type or existing.phone_type
        else:
            raise ValueError(f"Phone {raw} is already associated with another lead")
    for email in contact.get("emails") or []:
        raw = str(email.get("value") if isinstance(email, dict) else email or "").strip()
        normalized = normalize_email(raw)
        if not normalized or "@" not in normalized:
            continue
        existing = await db.scalar(select(LeadContactIdentity).where(LeadContactIdentity.kind == "email", LeadContactIdentity.normalized_value == normalized))
        if existing is None:
            db.add(LeadContactIdentity(lead_id=lead.id, kind="email", normalized_value=normalized, display_value=raw, source=source, contact_name=name))
        elif existing.lead_id == lead.id:
            existing.display_value, existing.contact_name = raw, name or existing.contact_name
        else:
            raise ValueError(f"Email {raw} is already associated with another lead")


def compare_mca_scan(previous: list, current: list, *, same_account: bool, previous_period: str = "", current_period: str = "") -> list:
    """Compare unique catalog identities across successive recorded periods only.

    Existing committed results remain the audit history. Never merge, sum,
    or turn an absent finding into a payoff.
    """
    def index(rows, period):
        found = {}
        for row in rows:
            if not isinstance(row, dict) or not period or row.get("period") != period or not isinstance(row.get("catalogId"), str) or not row["catalogId"]:
                continue
            key = row["catalogId"]
            found[key] = row if key not in found else None
        return period, found

    current = [{k:v for k,v in r.items() if k != "priorScanComparison"} if isinstance(r, dict) else r for r in current]
    if not same_account:
        return current
    before_period, before = index(previous, previous_period)
    after_period, after = index(current, current_period)
    if not before_period or not after_period or before_period >= after_period:
        return current
    result = []
    for item in current:
        row = dict(item) if isinstance(item, dict) else item
        if isinstance(row, dict):
            row.pop("priorScanComparison", None)
            key = row.get("catalogId")
            prior = before.get(key) if isinstance(key, str) else None
            latest = after.get(key) if isinstance(key, str) else None
            if prior and latest and row.get("period") == after_period and row.get("product") == prior.get("product") and row.get("product") in {"MCA", "RBF", "loan"}:
                old, new = statement_amount(prior.get("observedTotal")), statement_amount(row.get("observedTotal"))
                if old is not None and new is not None and old >= 0 and new >= 0:
                    row["priorScanComparison"] = {"priorPeriod": before_period, "currentPeriod": after_period, "priorObserved": old, "currentObserved": new}
        result.append(row)
    return result


async def commit_company_result(db: AsyncSession, result: ScanCompanyResult, *, actor_id: str) -> Lead:
    if result.needs_review:
        raise ValueError("Company result needs review")
    data = dict(result.staged_data_json or {})
    company = str(result.company_name or data.get("company") or "").strip()
    if not company:
        raise ValueError("Company name is required")
    scan_job = await db.get(ScanJob, result.scan_job_id, populate_existing=True)
    if scan_job is None:
        raise ValueError("Scan job not found")
    actor = await authorize_scan_actor(db, scan_job, actor_id)
    lead = None
    if result.lead_id:
        lead = await db.get(Lead, result.lead_id, populate_existing=True, with_for_update=True)
        if lead is None:
            raise ValueError("Matching lead is not available for this scan")
    if lead is None:
        match = func.lower(Lead.company_name) == company.lower()
        dba = str(result.dba or data.get("dba") or "").strip()
        if dba:
            match = or_(match, func.lower(Lead.dba) == dba.lower())
        matches = list((await db.scalars(select(Lead).where(match).limit(2)
            .with_for_update().execution_options(populate_existing=True))).all())
        if len(matches) > 1:
            raise ValueError("Multiple leads match the scanned company or DBA")
        lead = matches[0] if matches else None
    if lead is not None and not await lead_accessible(db, actor, lead):
        raise ValueError("Matching lead is not available for this scan")
    if lead is None:
        external_id = "scan-" + str(uuid5(NAMESPACE_URL, f"{result.scan_job_id}:{result.company_key}"))
        lead = Lead(external_id=external_id, company_name=company, owner_user_id=actor.id, imported=True)
        db.add(lead)
        await db.flush()

    revenue = round_up_revenue(data.get("revenue_amount"))
    revenue_source = str(data.get("revenue_source") or "").strip()
    if revenue is not None and revenue <= 0:
        revenue = None
    approval = revenue + 150000 if revenue is not None else None
    deposits = statement_amount(data.get("monthly_deposits_amount"))
    ending = statement_amount(data.get("ending_balance_amount"))

    # The authorized lead association must also agree with the full account and bank.
    # Name-only associations are insufficient for cross-scan financial history.
    account = decrypt_staged_value(data.get("account_number")).strip()
    same_account = bool(re.fullmatch(r"\d{8,20}", account)
                        and account == decrypt_lead_pii(lead.bank_account)
                        and lead.bank_name and lead.bank_name == str(data.get("bank_name") or "").strip())
    def latest_period(statements, bank):
        rows = [r for r in statements if isinstance(r, dict) and r.get("bank") == bank
                and "mtd" not in str(r.get("label", "")).lower()
                and re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])-\d{2}", str(r.get("date", "")))
                and r.get("deposits") is not None and r.get("ending") is not None]
        return max((r["date"][:7] for r in rows), default="")
    current_mca = compare_mca_scan(list(lead.mca_json or []), list(data.get("mca") or []), same_account=same_account,
                                  previous_period=latest_period(lead.statements_json or [], lead.bank_name),
                                  current_period=latest_period(result.statements_json or [], data.get("bank_name")))
    lead.company_name = company
    lead.dba = str(result.dba or data.get("dba") or "").strip()
    lead.contact_name = str(data.get("owner") or lead.contact_name or "").strip()
    lead.address = str(data.get("address") or "").strip()
    lead.city = str(data.get("city") or "").strip()
    lead.state = str(data.get("state") or "").strip()
    lead.zip_code = str(data.get("zip") or data.get("zip_code") or "").strip()
    lead.start_date = str(data.get("start_date") or "").strip()
    lead.date_of_birth = encrypt_lead_pii(decrypt_staged_value(data.get("dob")).strip())
    lead.ssn = encrypt_lead_pii(decrypt_staged_value(data.get("ssn")).strip())
    lead.ein = encrypt_lead_pii(decrypt_staged_value(data.get("ein")).strip())
    lead.bank_name = str(data.get("bank_name") or "").strip()
    lead.bank_account = encrypt_lead_pii(decrypt_staged_value(data.get("account_number")).strip())
    lead.routing_number = encrypt_lead_pii(decrypt_staged_value(data.get("routing_number")).strip())
    lead.revenue_amount, lead.revenue_source = revenue, revenue_source
    lead.approval_amount = approval
    lead.revenue_text, lead.approval_text = display_money(revenue), display_money(approval)
    lead.monthly_deposits_amount, lead.ending_balance_amount = deposits, ending
    lead.statements_json = list(result.statements_json or [])
    lead.mca_json = current_mca
    lead.scanner_score = int(result.score or 0)
    fields = list((await db.scalars(select(ScanFieldResult).where(ScanFieldResult.scan_company_result_id == result.id, ScanFieldResult.selected.is_(True)))).all())
    lead.scanner_provenance_json = {f.field_name: {"source": f.source_type, "method": f.extraction_method, "document_id": f.source_document_id, "state": f.state} for f in fields}
    lead.notes = str(data.get("notes") or lead.notes or "")
    for contact in result.contacts_json or []:
        await _contact_identity(db, lead, contact)
    actor = await authorize_scan_actor(db, scan_job, actor_id)
    await enrich_scanned_lead_from_whatsapp(db, lead, list(result.contacts_json or []),
                                           user_id=actor.id)

    # Promote scanner-owned source files into the CRM document model without copying bytes.
    # LeadDocument then uses the same storage object and existing authorized viewer/content route.
    scan_docs = list((await db.scalars(select(ScanDocument).where(
        ScanDocument.scan_job_id == result.scan_job_id, ScanDocument.company_key == result.company_key
    ))).all())
    for scan_doc in scan_docs:
        if scan_doc.lead_document_id:
            continue
        if not scan_doc.object_key:
            # Metadata-only engine input is valid for extraction, but cannot pretend to be a permanent document.
            scan_doc.association_status = "content_not_stored"
            continue
        existing_doc = await db.scalar(select(LeadDocument).where(
            LeadDocument.lead_id == lead.id, LeadDocument.sha256 == scan_doc.sha256
        ))
        if existing_doc is None:
            existing_doc = LeadDocument(
                lead_id=lead.id, uploaded_by_user_id=scan_job.created_by_user_id if scan_job else lead.owner_user_id,
                object_key=scan_doc.object_key, storage_backend=scan_doc.storage_backend or "local",
                original_name=scan_doc.original_filename, display_name=scan_doc.display_filename or scan_doc.original_filename,
                category=scan_doc.document_type if scan_doc.document_type in {"application","statement","mtd","other"} else "other",
                statement_month=scan_doc.statement_month, mime_type=scan_doc.mime_type, size_bytes=scan_doc.size_bytes, sha256=scan_doc.sha256,
                page_count=scan_doc.page_count, source_name=scan_doc.source_id, scan_job_id=result.scan_job_id,
                extraction_status=scan_doc.extraction_status, ocr_status=scan_doc.ocr_status,
            )
            db.add(existing_doc); await db.flush()
        elif existing_doc.deleted_at is not None:
            existing_doc.object_key = scan_doc.object_key
            existing_doc.storage_backend = scan_doc.storage_backend or "local"
            existing_doc.size_bytes = scan_doc.size_bytes
            existing_doc.deleted_at = None
        scan_doc.lead_document_id = existing_doc.id
        scan_doc.association_status = "committed"
    result.lead_id, result.committed = lead.id, True
    return lead
