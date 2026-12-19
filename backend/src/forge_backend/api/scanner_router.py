from datetime import datetime, timezone
import asyncio
import hashlib
import re
from fastapi.concurrency import run_in_threadpool
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.api.dependencies import current_user
from forge_backend.core.config import settings
from forge_backend.core.database import db_session
from forge_backend.models import McaLearningEvent, Lead, LeadDocument, ScanCompanyResult, ScanDocument, ScanFieldResult, ScanJob, User
from forge_backend.services.scanner_commit import commit_company_result, statement_amount
from forge_backend.services.scanner_authorization import authorize_scan_actor, require_scan_job_access
from forge_backend.services.lead_access import lead_scope
from forge_backend.services.scanner_v44_engine import ScannerEngineError, engine_rows_to_companies, run_v44_engine
from forge_backend.services.scanner_intake import ScannerIntakeError, extract_pdf_document, unpack_inputs, is_ocr_recommended
from forge_backend.services.scanner_sensitive import SENSITIVE_FIELDS, encrypt_staged_data, encrypt_staged_value
from forge_backend.services.live_events import live_hub
from forge_backend.services.mca_learning import LearningDecision, active_rules, event_payload, latest_query

router = APIRouter(prefix="/api/v1/scanner", tags=["scanner"])


def require_backend_owned_intake() -> None:
    if settings.env == "production":
        raise HTTPException(410, "Use the backend PDF/ZIP upload endpoint")


def now() -> datetime:
    return datetime.now(timezone.utc)


class ScanJobStateOut(BaseModel):
    id: str
    status: str | None = None
    total_files: int | None = None
    pdf_files: int | None = None
    application_files: int | None = None
    statement_files: int | None = None
    ocr_files: int | None = None
    failures: int | None = None
    warnings: int | None = None
    companies_found: int | None = None
    settings_json: dict | None = None
    error_text: str | None = None
    created_at: datetime | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    committed_at: datetime | None = None


class ScanJobCreateOut(BaseModel):
    job: ScanJobStateOut


def job_state(job: ScanJob) -> dict:
    return {k: getattr(job, k) for k in (
        "id", "status", "total_files", "pdf_files", "application_files", "statement_files", "ocr_files",
        "failures", "warnings", "companies_found", "settings_json", "error_text", "created_at", "started_at",
        "completed_at", "committed_at"
    )}


def publish_job_state(job: ScanJob) -> None:
    live_hub.publish({"type": "scanner.job", "job_id": job.id, "status": job.status,
                      "total_files": job.total_files, "companies_found": job.companies_found,
                      "failures": job.failures, "occurred_at": now().isoformat()},
                     job.created_by_user_id)


async def owned_job(job_id: str, user: User, db: AsyncSession, *, lock: bool = False) -> ScanJob:
    job = await db.get(ScanJob, job_id, populate_existing=True, with_for_update=lock)
    if not job:
        raise HTTPException(404, "Scan job not found")
    await require_scan_job_access(db, job, user)
    return job


async def retained_scan_content_paths(documents: list[ScanDocument], user: User, db: AsyncSession) -> dict[str, str]:
    """Resolve authorized retained originals for both job and viewer responses."""
    linked_ids = {document.lead_document_id for document in documents if document.lead_document_id}
    if not linked_ids:
        return {}
    query = select(LeadDocument).join(Lead, Lead.id == LeadDocument.lead_id).where(
        LeadDocument.id.in_(linked_ids), LeadDocument.deleted_at.is_(None), lead_scope(user),
    )
    # Shared lead visibility is enforced by the organization lead query.
    linked = {row.id: row for row in (await db.scalars(query)).all()}
    paths = {}
    for document in documents:
        retained = linked.get(document.lead_document_id)
        if retained and retained.sha256 == document.sha256 and retained.object_key:
            paths[document.id] = f"/api/v1/documents/{retained.id}/content"
    return paths


async def wait_for_scan_control(job: ScanJob, db: AsyncSession, *, actor_id: str, lock: bool = False) -> bool:
    """Wait while paused; stop is terminal. Optionally lock the next write."""
    while True:
        if lock:
            await db.refresh(job, with_for_update=True)
        else:
            await db.refresh(job)
        if job.status in {"stopped", "failed", "committed"}:
            return False
        await authorize_scan_actor(db, job, actor_id)
        if job.status != "paused":
            return True
        if lock:
            # A paused worker must release its row lock so Continue/Stop can run.
            await db.commit()
        await asyncio.sleep(0.15)


DEFAULT_REGULAR_PAGES = 12
DEFAULT_OCR_PAGES = 2


class ScanJobCreate(BaseModel):
    regular_pages: int = Field(default=DEFAULT_REGULAR_PAGES, ge=1, le=60)
    ocr_pages: int = Field(default=DEFAULT_OCR_PAGES, ge=1, le=60)
    minimum_revenue: float = Field(default=0, ge=0, allow_inf_nan=False)


@router.post("/jobs", status_code=201, response_model=ScanJobCreateOut)
async def create_scan_job(data: ScanJobCreate, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    job = ScanJob(created_by_user_id=user.id, settings_json={"regular_pages": data.regular_pages, "ocr_pages": data.ocr_pages, "minimum_revenue": data.minimum_revenue})
    db.add(job)
    await db.commit()
    await db.refresh(job)
    publish_job_state(job)
    return {"job": job_state(job)}


@router.get("/jobs/{job_id}")
async def get_scan_job(job_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    job = await owned_job(job_id, user, db)
    companies = list((await db.scalars(select(ScanCompanyResult).where(ScanCompanyResult.scan_job_id == job.id).order_by(ScanCompanyResult.created_at))).all())
    documents = list((await db.scalars(select(ScanDocument).where(ScanDocument.scan_job_id == job.id).order_by(ScanDocument.created_at))).all())
    fields_by_company: dict[str, list[dict]] = {}
    if companies:
        fields = (await db.scalars(select(ScanFieldResult).where(
            ScanFieldResult.scan_company_result_id.in_([company.id for company in companies])
        ).order_by(ScanFieldResult.created_at))).all()
        for field in fields:
            sensitive = field.field_name.lower() in SENSITIVE_FIELDS
            fields_by_company.setdefault(field.scan_company_result_id, []).append({
                "id": field.id, "name": field.field_name,
                "value_text": "" if sensitive else field.value_text,
                "value_number": None if sensitive else field.value_number,
                "redacted": sensitive, "state": field.state, "selected": field.selected,
                "source_type": field.source_type, "source_document_id": field.source_document_id,
                "extraction_method": field.extraction_method, "confidence": field.confidence,
            })
    content_paths = await retained_scan_content_paths(documents, user, db)
    return {
        "job": job_state(job),
        "companies": [{"id": c.id, "company_key": c.company_key, "company_name": c.company_name,
                       "dba": c.dba, "score": c.score, "needs_review": c.needs_review,
                       "review_reasons": c.review_reasons_json or [], "committed": c.committed,
                       "lead_id": c.lead_id, "fields": fields_by_company.get(c.id, [])} for c in companies],
        "documents": [{"id": d.id, "source_id": d.source_id, "original_filename": d.original_filename,
                       "display_filename": d.display_filename, "document_type": d.document_type,
                       "statement_month": d.statement_month, "extraction_status": d.extraction_status,
                       "ocr_status": d.ocr_status, "association_status": d.association_status,
                       "page_count": d.page_count, "mime_type": d.mime_type, "size_bytes": d.size_bytes,
                       "sha256": d.sha256, "original_content_path": content_paths.get(d.id),
                       "original_availability": "retained_reference" if d.id in content_paths else "unavailable"} for d in documents],
    }


@router.get("/jobs/{job_id}/documents/{document_id}/viewer")
async def get_scan_document_viewer(job_id: str, document_id: str,
                                   user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    """Return one canonical viewer record without exposing request-scoped source bytes."""
    job = await owned_job(job_id, user, db)
    document = await db.scalar(select(ScanDocument).where(
        ScanDocument.id == document_id, ScanDocument.scan_job_id == job.id))
    if not document:
        raise HTTPException(404, "Scan document not found")
    content_path = (await retained_scan_content_paths([document], user, db)).get(document.id)
    return {
        "document": {
            "id": document.id,
            "source_id": document.source_id,
            "original_filename": document.original_filename,
            "display_filename": document.display_filename,
            "document_type": document.document_type,
            "statement_month": document.statement_month,
            "mime_type": document.mime_type,
            "page_count": document.page_count,
            "sha256": document.sha256,
            "extraction_status": document.extraction_status,
            "ocr_status": document.ocr_status,
            "association_status": document.association_status,
        },
        "content_path": content_path,
        "available": content_path is not None,
        "availability": "retained_reference" if content_path else "request_scoped_unavailable",
    }


class ScanExportIn(BaseModel):
    result_ids: list[str] = Field(default_factory=list, max_length=5000)
    audit_ids: list[str] = Field(default_factory=list, max_length=5000)


@router.post("/jobs/{job_id}/export")
async def export_scan_rows(job_id: str, data: ScanExportIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    """Recheck job access and return only the explicitly requested non-sensitive rows."""
    job = await owned_job(job_id, user, db)
    if len(set(data.result_ids)) != len(data.result_ids) or len(set(data.audit_ids)) != len(data.audit_ids):
        raise HTTPException(422, "Duplicate export identifiers")
    companies = list((await db.scalars(select(ScanCompanyResult).where(
        ScanCompanyResult.scan_job_id == job.id, ScanCompanyResult.id.in_(data.result_ids)
    ))).all()) if data.result_ids else []
    documents = list((await db.scalars(select(ScanDocument).where(
        ScanDocument.scan_job_id == job.id, ScanDocument.id.in_(data.audit_ids)
    ))).all()) if data.audit_ids else []
    if len(companies) != len(data.result_ids) or len(documents) != len(data.audit_ids):
        raise HTTPException(404, "One or more export rows are unavailable")
    from forge_backend.api.ui_router import scanner_record
    results = {row.id: scanner_record(row) for row in companies}
    audit = {row.id: {"id": row.id, "document": row.original_filename, "type": row.document_type,
                       "textStatus": row.extraction_status, "ocrStatus": row.ocr_status,
                       "pages": row.page_count, "extractionStatus": row.association_status} for row in documents}
    return {"results": [{key: results[row_id].get(key) for key in ("id", "company", "dba", "owner", "revenue", "phones", "emails", "appDate", "businessAddress", "dailyCashFlow")} for row_id in data.result_ids],
            "audit": [audit[row_id] for row_id in data.audit_ids]}


@router.get("/jobs/{job_id}/committed-leads")
async def committed_scan_leads(job_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    job = await owned_job(job_id, user, db)
    rows = (await db.execute(select(Lead.external_id, Lead.revision).join(
        ScanCompanyResult, ScanCompanyResult.lead_id == Lead.id).where(
        ScanCompanyResult.scan_job_id == job.id, ScanCompanyResult.committed.is_(True)
    ).order_by(Lead.external_id))).all()
    return [{"external_id": external_id, "revision": revision} for external_id, revision in rows]


class ScanJobStateIn(BaseModel):
    action: str


@router.post("/jobs/{job_id}/control")
async def control_scan_job(job_id: str, data: ScanJobStateIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    job = await owned_job(job_id, user, db, lock=True)
    action = data.action.strip().lower()
    transitions = {"pause": "paused", "stop": "stopped", "continue": "running"}
    if action not in transitions:
        raise HTTPException(422, "Action must be pause, stop, or continue")
    if job.status in {"committed", "failed"}:
        raise HTTPException(409, "Completed scan job cannot be controlled")
    if job.status == "stopped":
        if action == "stop":
            return {"job": job_state(job)}
        raise HTTPException(409, "Stopped scan jobs cannot be restarted; create a new job")
    if action in {"pause", "continue"} and job.status not in {"running", "paused"}:
        raise HTTPException(409, "Only active scan jobs can be paused or continued")
    job.status = transitions[action]
    if action == "continue" and job.started_at is None:
        job.started_at = now()
    await db.commit()
    publish_job_state(job)
    return {"job": job_state(job)}


class ScanDocumentIn(BaseModel):
    source_id: str = Field(min_length=1, max_length=900)
    original_filename: str = Field(min_length=1, max_length=500)
    display_filename: str = Field(default="", max_length=240)
    document_type: str = Field(default="unknown", max_length=32)
    statement_month: str | None = Field(default=None, max_length=20)
    mime_type: str = Field(default="application/pdf", max_length=160)
    page_count: int | None = Field(default=None, ge=0)
    sha256: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-fA-F]{64}$")
    extraction_status: str = Field(default="pending", max_length=32)
    ocr_status: str = Field(default="not_needed", max_length=32)
    association_status: str = Field(default="pending", max_length=32)
    company_key: str = Field(default="", max_length=320)
    warnings: list[str] = Field(default_factory=list)


@router.post("/jobs/{job_id}/documents", status_code=201)
async def stage_scan_document(job_id: str, data: ScanDocumentIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    require_backend_owned_intake()
    job = await owned_job(job_id, user, db, lock=True)
    if job.status in {"committed", "failed", "stopped", "paused"}:
        raise HTTPException(409, "Scan job is not accepting changes")
    existing = await db.scalar(select(ScanDocument).where(ScanDocument.scan_job_id == job.id, ScanDocument.source_id == data.source_id))
    if existing:
        raise HTTPException(409, "Document source already staged")
    doc = ScanDocument(scan_job_id=job.id, **data.model_dump(exclude={"warnings"}), warnings_json=data.warnings)
    db.add(doc)
    job.total_files += 1
    if data.mime_type == "application/pdf": job.pdf_files += 1
    if data.document_type == "application": job.application_files += 1
    if data.document_type in {"statement", "mtd"}: job.statement_files += 1
    if data.ocr_status not in {"not_needed", "skipped"}: job.ocr_files += 1
    await db.commit()
    await db.refresh(doc)
    publish_job_state(job)
    return {"document_id": doc.id}


class ScanFieldIn(BaseModel):
    field_name: str = Field(min_length=1, max_length=80)
    value_text: str = ""
    value_number: float | None = None
    source_type: str = Field(default="", max_length=40)
    source_document_id: str | None = None
    extraction_method: str = Field(default="native_pdf", max_length=32)
    confidence: float | None = Field(default=None, ge=0, le=1)
    state: str = Field(default="found", pattern=r"^(found|present_but_unreadable|absent)$")
    selected: bool = True


class ScanCompanyIn(BaseModel):
    company_key: str = Field(min_length=1, max_length=320)
    company_name: str = Field(default="", max_length=320)
    dba: str = Field(default="", max_length=320)
    staged_data: dict = Field(default_factory=dict)
    contacts: list[dict] = Field(default_factory=list)
    statements: list[dict] = Field(default_factory=list)
    score: int = Field(default=0, ge=0, le=100)
    needs_review: bool = False
    review_reasons: list[str] = Field(default_factory=list)
    fields: list[ScanFieldIn] = Field(default_factory=list)


@router.post("/jobs/{job_id}/results", status_code=201)
async def stage_company_result(job_id: str, data: ScanCompanyIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    require_backend_owned_intake()
    job = await owned_job(job_id, user, db, lock=True)
    if job.status in {"committed", "failed", "stopped", "paused"}:
        raise HTTPException(409, "Scan job is not accepting changes")
    existing = await db.scalar(select(ScanCompanyResult).where(ScanCompanyResult.scan_job_id == job.id, ScanCompanyResult.company_key == data.company_key))
    if existing:
        raise HTTPException(409, "Company result already staged")
    result = ScanCompanyResult(scan_job_id=job.id, company_key=data.company_key, company_name=data.company_name, dba=data.dba, staged_data_json=encrypt_staged_data(data.staged_data), contacts_json=data.contacts, statements_json=data.statements, score=data.score, needs_review=data.needs_review, review_reasons_json=data.review_reasons)
    db.add(result)
    await db.flush()
    for field in data.fields:
        if field.source_document_id:
            doc = await db.get(ScanDocument, field.source_document_id)
            if not doc or doc.scan_job_id != job.id:
                raise HTTPException(422, "Field source document is not part of this scan job")
        values = field.model_dump()
        values["value_text"] = encrypt_staged_value(field.field_name, values["value_text"])
        db.add(ScanFieldResult(scan_company_result_id=result.id, **values))
    job.companies_found += 1
    job.status = "staged"
    await db.commit()
    publish_job_state(job)
    return {"company_result_id": result.id}


@router.post("/jobs/{job_id}/ocr")
async def request_scan_ocr(job_id: str, files: list[UploadFile] | None = File(default=None),
                           ocr_pages: int = Query(default=2, ge=1, le=60),
                           source_id: list[str] | None = Query(default=None),
                           source_id_form: list[str] | None = Form(default=None, alias="source_id"),
                           native_retry: bool = Query(default=False),
                           user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    """Explicit second pass, using re-uploaded originals and already extracted text."""
    await owned_job(job_id, user, db)
    if not files or len(files) > 200:
        raise HTTPException(422, "Supply the original PDF or ZIP files for the recommended OCR pass")
    try:
        inputs = []
        total_bytes = 0
        for file in files:
            name, content, size = await _read_upload_bounded(file, settings.max_upload_bytes - total_bytes)
            inputs.append((name, content))
            total_bytes += size
        # Accept the canonical repeated multipart field used by the browser client,
        # while retaining query support for compatible API callers. Reject conflicting
        # selections instead of silently widening the OCR target set.
        if source_id is not None and source_id_form is not None and source_id != source_id_form:
            raise HTTPException(422, "source_id selections must match across query and multipart fields")
        selected_source_ids = source_id_form if source_id_form is not None else source_id
        return await _process_recommended_ocr(job_id, inputs, ocr_pages, user, db, source_ids=selected_source_ids, native_retry=native_retry)
    finally:
        for file in files:
            await file.close()


class ScannerSyncDocument(BaseModel):
    source_id: str = Field(min_length=1, max_length=900)
    original_filename: str = Field(min_length=1, max_length=500)
    display_filename: str = Field(default="", max_length=240)
    document_type: str = Field(default="unknown", max_length=32)
    statement_month: str | None = Field(default=None, max_length=20)
    mime_type: str = Field(default="application/pdf", max_length=160)
    page_count: int | None = Field(default=None, ge=0)
    sha256: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-fA-F]{64}$")
    extraction_status: str = Field(default="extracted", max_length=32)
    ocr_status: str = Field(default="not_needed", max_length=32)
    association_status: str = Field(default="matched", max_length=32)
    company_key: str = Field(default="", max_length=320)
    warnings: list[str] = Field(default_factory=list)


class ScannerSyncCompany(BaseModel):
    company_key: str = Field(min_length=1, max_length=320)
    company_name: str = Field(default="", max_length=320)
    dba: str = Field(default="", max_length=320)
    staged_data: dict = Field(default_factory=dict)
    contacts: list[dict] = Field(default_factory=list)
    statements: list[dict] = Field(default_factory=list)
    score: int = Field(default=0, ge=0, le=100)
    needs_review: bool = False
    review_reasons: list[str] = Field(default_factory=list)


class ScannerEngineSyncIn(BaseModel):
    engine: dict = Field(default_factory=dict)
    documents: list[ScannerSyncDocument] = Field(default_factory=list)
    companies: list[ScannerSyncCompany] = Field(default_factory=list)
    ocr_mode: bool = False


@router.put("/jobs/{job_id}/sync")
async def sync_scanner_engine(job_id: str, data: ScannerEngineSyncIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    """Idempotently synchronize one Scanner-v44 engine snapshot into backend staging.

    This endpoint deliberately accepts structured engine output, not flattened UI text or
    manually corrected values. Repeated calls update the same job so an OCR pass can
    replace the regular-pass snapshot without creating duplicate companies/documents.
    """
    require_backend_owned_intake()
    job = await owned_job(job_id, user, db, lock=True)
    if job.status in {"committed", "failed", "stopped", "paused"}:
        raise HTTPException(409, "Scan job is not accepting changes")

    document_by_source = {}
    for item in data.documents:
        doc = await db.scalar(select(ScanDocument).where(
            ScanDocument.scan_job_id == job.id, ScanDocument.source_id == item.source_id
        ))
        values = item.model_dump(exclude={"warnings"})
        if doc is None:
            doc = ScanDocument(scan_job_id=job.id, **values, warnings_json=item.warnings)
            db.add(doc)
            await db.flush()
        else:
            for key, value in values.items():
                setattr(doc, key, value)
            doc.warnings_json = item.warnings
        document_by_source[item.source_id] = doc

    for item in data.companies:
        result = await db.scalar(select(ScanCompanyResult).where(
            ScanCompanyResult.scan_job_id == job.id, ScanCompanyResult.company_key == item.company_key
        ))
        values = {
            "company_name": item.company_name, "dba": item.dba, "staged_data_json": encrypt_staged_data(item.staged_data),
            "contacts_json": item.contacts, "statements_json": item.statements, "score": item.score,
            "needs_review": item.needs_review, "review_reasons_json": item.review_reasons,
        }
        if result is None:
            result = ScanCompanyResult(scan_job_id=job.id, company_key=item.company_key, **values)
            db.add(result)
        else:
            if result.committed or any(str(reason).startswith("RESOLVED_BY_REVIEW") for reason in (result.review_reasons_json or [])):
                raise HTTPException(409, f"Company {item.company_key} already has reviewed or committed evidence")
            for key, value in values.items():
                setattr(result, key, value)

    job.total_files = len(data.documents)
    job.pdf_files = sum(1 for d in data.documents if d.mime_type == "application/pdf")
    job.application_files = sum(1 for d in data.documents if d.document_type == "application")
    job.statement_files = sum(1 for d in data.documents if d.document_type in {"statement", "bank", "mtd"})
    job.ocr_files = sum(1 for d in data.documents if d.ocr_status not in {"not_needed", "skipped"})
    job.failures = sum(1 for d in data.documents if d.extraction_status in {"failed", "read_error"})
    job.warnings = sum(len(d.warnings) for d in data.documents)
    job.companies_found = len(data.companies)
    job.settings_json = {**(job.settings_json or {}), "scanner_engine": data.engine}
    job.status = "staged"
    if job.started_at is None:
        job.started_at = now()
    job.completed_at = now()
    await db.commit()
    publish_job_state(job)
    return {"job": job_state(job), "documents": len(data.documents), "companies": len(data.companies), "ocr_mode": data.ocr_mode}


class V44ExtractDocument(BaseModel):
    source_id: str = Field(min_length=1, max_length=900)
    name: str = Field(min_length=1, max_length=500)
    mime_type: str = Field(default="application/pdf", max_length=160)
    text: str = ""
    first_page_text: str = ""
    content_base64: str = ""
    meta: dict = Field(default_factory=dict)

class V44ExtractIn(BaseModel):
    documents: list[V44ExtractDocument] = Field(default_factory=list)

@router.post("/jobs/{job_id}/extract")
async def extract_with_v44(job_id: str, data: V44ExtractIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    """Run the extracted Scanner-v44 processing core inside the backend and stage its output."""
    require_backend_owned_intake()
    return await _extract_with_v44(job_id, data, user, db)


async def _extract_with_v44(job_id: str, data: V44ExtractIn, user: User, db: AsyncSession, *, from_upload: bool = False, from_ocr: bool = False):
    job = await owned_job(job_id, user, db)
    if from_upload:
        if not await wait_for_scan_control(job, db, actor_id=user.id):
            return {"job": job_state(job), "stopped": True}
    elif job.status in {"committed", "failed", "stopped", "paused"}:
        raise HTTPException(409, "Scan job is not accepting changes")
    if len({document.source_id for document in data.documents}) != len(data.documents):
        raise HTTPException(409, "Duplicate document source ID")
    total_text_chars = 0
    for document in data.documents:
        if len(document.text) > 2_000_000 or len(document.first_page_text) > 200_000:
            raise HTTPException(413, "Extracted document text is too large")
        total_text_chars += len(document.text) + len(document.first_page_text)
        if total_text_chars > settings.max_upload_bytes:
            raise HTTPException(413, "Total extracted scan text exceeds resource limit")
    docs = [d.model_dump() for d in data.documents]
    actor = await authorize_scan_actor(db, job, user.id)
    learning_rules = await active_rules(db, actor._forge_organization_id)
    await db.commit()  # release the read transaction before running the engine
    try: output = await run_v44_engine(docs, learning_rules)
    except ScannerEngineError as exc: raise HTTPException(503, str(exc)) from exc
    if not await wait_for_scan_control(job, db, actor_id=user.id, lock=True):
        return {"job": job_state(job), "stopped": True}
    prior_results = (await db.scalars(select(ScanCompanyResult).where(ScanCompanyResult.scan_job_id == job.id))).all()
    if any(row.committed or row.financial_review_history_json or any(
        str(reason).startswith("RESOLVED_BY_REVIEW") for reason in (row.review_reasons_json or [])
    ) for row in prior_results):
        raise HTTPException(409, "Reviewed scan evidence is retained. Reprocess it as a new scan version.")
    companies = engine_rows_to_companies(output.get("rows") or [])
    audit_by_source = {str(a.get("source_id") or ""): a for a in output.get("auditRows") or []}
    source_company_keys: dict[str, set[str]] = {}
    source_statement_months: dict[str, str] = {}
    for row in output.get("rows") or []:
        company_key = str(row.get("_folder") or row.get("Company") or "").strip()
        if company_key:
            for source_id in row.get("_sources") or []:
                source_company_keys.setdefault(str(source_id), set()).add(company_key)
        for statement in row.get("_statementDetails") or []:
            month = str(statement.get("date") or "")[:7]
            if len(month) == 7 and month[4] == "-":
                for source_id in statement.get("sources") or []:
                    source_statement_months[str(source_id)] = month
    if from_ocr:
        # OCR is allowed only before any review or commit. Remove stale, unreviewed
        # company groupings if newly readable text changes the association.
        current_keys = {item["company_key"] for item in companies}
        stale = (await db.scalars(select(ScanCompanyResult).where(ScanCompanyResult.scan_job_id == job.id))).all()
        for item in stale:
            if item.company_key not in current_keys:
                await db.execute(delete(ScanFieldResult).where(ScanFieldResult.scan_company_result_id == item.id))
                await db.delete(item)
    document_by_source = {}
    ocr_by_source = {d.source_id: bool(d.meta.get("used_ocr")) for d in data.documents}
    for d in data.documents:
        audit=audit_by_source.get(d.source_id,{})
        source_keys = source_company_keys.get(d.source_id, set())
        association_key = next(iter(source_keys)) if len(source_keys) == 1 else str(audit.get("folder") or "")
        digest = str(d.meta.get("source_sha256") or "").lower()
        if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
            digest = hashlib.sha256(d.text.encode()).hexdigest()
        staged=await db.scalar(select(ScanDocument).where(ScanDocument.scan_job_id==job.id, ScanDocument.source_id==d.source_id))
        values={"original_filename":d.name.split("/")[-1],"display_filename":str(audit.get("file") or d.name.split("/")[-1]),"document_type":"statement" if audit.get("kind")=="bank" else str(audit.get("kind") or "unknown"),"statement_month":source_statement_months.get(d.source_id),"mime_type":d.mime_type,"page_count":int(d.meta.get("pages") or 0) or None,"sha256":digest,"extraction_status":"read_error" if audit.get("kind") in {"read-error","blank/no-text"} else "extracted","ocr_status":str(d.meta.get("ocr_status") or ("completed" if d.meta.get("used_ocr") else "not_needed")).replace("-","_"),"association_status":"ambiguous" if len(source_keys) > 1 else "matched","company_key":association_key,"warnings_json":[str(audit.get("issues"))] if audit.get("issues") else [],"extracted_text":d.text,"first_page_text":d.first_page_text}
        if staged is None: staged=ScanDocument(scan_job_id=job.id,source_id=d.source_id,**values); db.add(staged); await db.flush()
        else:
            for k,v in values.items(): setattr(staged,k,v)
        document_by_source[d.source_id] = staged
    for item in companies:
        result=await db.scalar(select(ScanCompanyResult).where(ScanCompanyResult.scan_job_id==job.id,ScanCompanyResult.company_key==item["company_key"]))
        vals={"company_name":item["company_name"],"dba":item["dba"],"staged_data_json":encrypt_staged_data(item["staged_data"]),"contacts_json":item["contacts"],"statements_json":item["statements"],"score":item["score"],"needs_review":item["needs_review"],"review_reasons_json":item["review_reasons"]}
        if result is None:
            result=ScanCompanyResult(scan_job_id=job.id,company_key=item["company_key"],**vals)
            db.add(result)
            await db.flush()
        elif not result.committed:
            for k,v in vals.items(): setattr(result,k,v)
            await db.execute(delete(ScanFieldResult).where(ScanFieldResult.scan_company_result_id == result.id))
        if result.committed:
            continue
        for field in item["fields"]:
            values=dict(field)
            source_id=values.pop("source_id",None)
            source_doc=document_by_source.get(source_id)
            values["source_document_id"]=source_doc.id if source_doc else None
            values["extraction_method"]="ocr" if source_id and ocr_by_source.get(source_id, False) else "native_pdf"
            values["value_text"]=encrypt_staged_value(values["field_name"],values["value_text"])
            db.add(ScanFieldResult(scan_company_result_id=result.id,**values))
    job.total_files=len(data.documents)
    job.pdf_files=sum(d.mime_type=="application/pdf" for d in data.documents)
    job.application_files=sum(a.get("kind")=="application" for a in audit_by_source.values())
    job.statement_files=sum(a.get("kind") in {"bank", "mtd"} for a in audit_by_source.values())
    job.ocr_files=sum(bool(d.meta.get("used_ocr")) for d in data.documents)
    job.failures=sum(a.get("kind") in {"read-error", "blank/no-text"} for a in audit_by_source.values())
    job.warnings=sum(bool(a.get("issues")) for a in audit_by_source.values())
    job.companies_found=len(companies)
    job.status="staged"
    job.settings_json={**(job.settings_json or {}),"scanner_engine":output.get("engine") or {}, "ocr_recommended_count":sum(is_ocr_recommended(d.meta.get("ocr_status")) for d in data.documents), "ocr_pass":None}
    if job.started_at is None: job.started_at=now()
    job.completed_at=now()
    await authorize_scan_actor(db, job, user.id)
    await db.commit()
    publish_job_state(job)
    return {"job":job_state(job),"engine":output.get("engine"),"companies":len(companies),"documents":len(data.documents),"blank_count":output.get("blankCount",0),"audit":output.get("auditRows") or []}

async def _process_scan_inputs(job: ScanJob, inputs: list[tuple[str, bytes]], user: User, db: AsyncSession):
    job = await owned_job(job.id, user, db, lock=True)
    job_id = job.id
    actor_id = user.id
    if job.status != "created":
        raise HTTPException(409, "Upload requires a new scan job")
    await authorize_scan_actor(db, job, actor_id)
    job.status = "running"
    job.started_at = job.started_at or now()
    await db.commit()
    publish_job_state(job)
    try:
        source_hashes: dict[str, str] = {}
        source_files = await run_in_threadpool(unpack_inputs, inputs, max_bytes=settings.max_upload_bytes, source_hashes=source_hashes)
        documents = []
        for name, content in source_files:
            if not await wait_for_scan_control(job, db, actor_id=user.id):
                return {"job": job_state(job), "documents_processed": len(documents), "stopped": True}
            document = await run_in_threadpool(
                extract_pdf_document,
                name,
                content,
                job.settings_json.get("regular_pages", DEFAULT_REGULAR_PAGES),
                0,  # regular scan is always native-text only; OCR is a separate user action
            )
            document.setdefault("meta", {})["source_sha256"] = source_hashes[name]
            document["content_base64"] = ""
            if not await wait_for_scan_control(job, db, actor_id=user.id, lock=True):
                return {"job": job_state(job), "documents_processed": len(documents), "stopped": True}
            documents.append(V44ExtractDocument.model_validate(document))
            job.total_files = len(documents)
            await db.commit()
            publish_job_state(job)
        if not await wait_for_scan_control(job, db, actor_id=user.id):
            return {"job": job_state(job), "documents_processed": len(documents), "stopped": True}
        return await _extract_with_v44(job.id, V44ExtractIn(documents=documents), user, db, from_upload=True)
    except Exception as exc:
        # The running upload owns the job. Never leave it running after rejection,
        # and never overwrite a concurrent terminal Stop or committed result.
        await db.rollback()
        interrupted = await db.get(ScanJob, job_id, populate_existing=True, with_for_update=True)
        if interrupted is not None and interrupted.status in {"running", "paused"}:
            interrupted.status = "failed"
            if isinstance(exc, ScannerIntakeError):
                interrupted.error_text = str(exc)
            elif isinstance(exc, HTTPException) and exc.status_code == 403:
                interrupted.error_text = "Scanner access changed during processing. Start a new job and re-upload the original files."
            else:
                interrupted.error_text = "Scan processing failed. Start a new job and re-upload the original files."
            interrupted.completed_at = now()
            await db.commit()
            publish_job_state(interrupted)
        if isinstance(exc, ScannerIntakeError):
            status = 503 if "dependency" in str(exc) else 422
            raise HTTPException(status, str(exc)) from exc
        raise


async def _process_recommended_ocr(job_id: str, inputs: list[tuple[str, bytes]], ocr_pages: int, user: User, db: AsyncSession, *, source_ids: list[str] | None = None, native_retry: bool = False):
    # Unpack outside the job lock. The originals remain request-scoped.
    try:
        source_hashes: dict[str, str] = {}
        sources = dict(await run_in_threadpool(unpack_inputs, inputs, max_bytes=settings.max_upload_bytes, source_hashes=source_hashes))
    except ScannerIntakeError as exc:
        raise HTTPException(422, str(exc)) from exc
    job = await owned_job(job_id, user, db, lock=True)
    if job.status not in {"staged", "needs_review", "committed"}:
        raise HTTPException(409, "Finish the regular scan before reprocessing results")
    original_status = job.status
    await authorize_scan_actor(db, job, user.id)
    results = (await db.scalars(select(ScanCompanyResult).where(ScanCompanyResult.scan_job_id == job.id))).all()
    new_version = job.status == "committed" or any(r.committed or any(str(reason).startswith("RESOLVED_BY_REVIEW") for reason in (r.review_reasons_json or [])) for r in results)
    stored = (await db.scalars(select(ScanDocument).where(ScanDocument.scan_job_id == job.id).order_by(ScanDocument.created_at))).all()
    targets = [d for d in stored if d.extraction_status in {"failed", "read_error"} and not d.extracted_text.strip()] if native_retry else [d for d in stored if is_ocr_recommended(d.ocr_status)]
    if native_retry and not source_ids:
        raise HTTPException(422, "Select failed documents for native retry")
    if source_ids is not None:
        if not source_ids or len(source_ids) > 200 or len(set(source_ids)) != len(source_ids) or any(len(value) > 900 for value in source_ids):
            raise HTTPException(422, "Invalid document selection")
        if not set(source_ids).issubset({d.source_id for d in targets}):
            raise HTTPException(409, "Selected document is not eligible for this rescan")
        targets = [d for d in targets if d.source_id in source_ids]
    if not targets:
        raise HTTPException(409, "No eligible documents for this rescan")
    # Do not accept changed files or new paths into an existing scan.
    stored_hashes = {d.source_id: d.sha256 for d in stored}
    if any(d.source_id not in sources for d in targets) or any(
        stored_hashes.get(source_id) != digest for source_id, digest in source_hashes.items()
    ):
        raise HTTPException(409, "Original recommended files must match the regular scan exactly")
    documents = {d.source_id: V44ExtractDocument(source_id=d.source_id, name=d.source_id, mime_type=d.mime_type,
                    text=d.extracted_text, first_page_text=d.first_page_text, meta={"pages":d.page_count or 0,
                    "source_sha256":d.sha256,"ocr_status":d.ocr_status,"used_ocr":d.ocr_status in {"completed","partial"},
                    **({"read_error":"PDF contains no readable text"} if d.extraction_status=="read_error" and not is_ocr_recommended(d.ocr_status) and not d.extracted_text.strip() else {})}) for d in stored}
    target_ids = [d.source_id for d in targets]
    regular_pages = int((job.settings_json or {}).get("regular_pages", DEFAULT_REGULAR_PAGES))
    if new_version:
        previous_id = job.id
        previous_settings = job.settings_json or {}
        job = ScanJob(created_by_user_id=user.id, status="running", started_at=now(),
            settings_json={"regular_pages": regular_pages, "ocr_pages": ocr_pages,
                "minimum_revenue": previous_settings.get("minimum_revenue", 0),
                "previous_scan_id": previous_id, "root_scan_id": previous_settings.get("root_scan_id") or previous_id})
        db.add(job)
        await db.flush()
        job_id = job.id
        original_status = "failed"
    job.status = "running"
    job.settings_json = {**(job.settings_json or {}), "ocr_pass": {"processed": 0, "total": len(target_ids)}}
    await db.commit()
    publish_job_state(job)
    try:
        for index, source_id in enumerate(target_ids):
            if not await wait_for_scan_control(job, db, actor_id=user.id):
                return {"job": job_state(job), "stopped": True}
            # Use the existing native/weak-page OCR path, not a full-document OCR rerun.
            payload = await run_in_threadpool(extract_pdf_document, source_id, sources.pop(source_id), regular_pages, 0 if native_retry else ocr_pages)
            previous = documents[source_id]
            meta = payload.setdefault("meta", {})
            meta["source_sha256"] = previous.meta["source_sha256"]
            if native_retry:
                # Native retry targets only failed, textless documents; never discard usable text.
                documents[source_id] = V44ExtractDocument.model_validate(payload)
            elif meta.get("used_ocr") and payload.get("text", "").strip() and len(payload["text"]) >= len(previous.text):
                documents[source_id] = V44ExtractDocument.model_validate(payload)
            elif not previous.meta.get("used_ocr"):
                # Keep usable native text if OCR failed. Preserve the real failure status.
                previous.meta["ocr_status"] = meta.get("ocr_status") if not meta.get("used_ocr") else "partial"
                if not is_ocr_recommended(previous.meta["ocr_status"]):
                    previous.meta["ocr_status"] = "no_text"
            if not await wait_for_scan_control(job, db, actor_id=user.id, lock=True):
                return {"job": job_state(job), "stopped": True}
            job.settings_json = {**job.settings_json, "ocr_pass": {"processed": index + 1, "total": len(target_ids)}}
            await db.commit()
            publish_job_state(job)
        return await _extract_with_v44(job_id, V44ExtractIn(documents=list(documents.values())), user, db, from_upload=True, from_ocr=True)
    except Exception:
        await db.rollback()
        interrupted = await db.get(ScanJob, job_id, populate_existing=True, with_for_update=True)
        if interrupted and interrupted.status in {"running", "paused"}:
            # Original staged evidence is unchanged until the final atomic restaging.
            interrupted.status = original_status
            if new_version:
                interrupted.error_text = "Rescan failed; previous reviewed evidence is unchanged."
                interrupted.completed_at = now()
            interrupted.settings_json = {**(interrupted.settings_json or {}), "ocr_pass": None}
            await db.commit()
            publish_job_state(interrupted)
        raise


def _scanner_upload_type(name: str) -> str:
    lowered = name.lower()
    if lowered.endswith(".pdf"):
        return "application/pdf"
    if lowered.endswith(".zip"):
        return "application/zip"
    if lowered.endswith((".png", ".jpg", ".jpeg", ".tif", ".tiff")):
        return "image"
    raise HTTPException(422, "Scanner accepts PDF, image, or ZIP files only")


async def _read_upload_bounded(file: UploadFile, remaining_bytes: int) -> tuple[str, bytes, int]:
    name = file.filename or ""
    _scanner_upload_type(name)
    chunks: list[bytes] = []
    size = 0
    while chunk := await file.read(1024 * 1024):
        size += len(chunk)
        if size > settings.max_upload_bytes or size > remaining_bytes:
            raise HTTPException(413, "Scanner upload exceeds the configured upload limit")
        chunks.append(chunk)
    return name, b"".join(chunks), size


@router.post("/jobs/{job_id}/upload")
async def upload_scan_documents(job_id: str, files: list[UploadFile] = File(...),
                                user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    """Process request-scoped PDF/ZIP uploads without retaining original source files."""
    job = await owned_job(job_id, user, db)
    if job.status != "created":
        raise HTTPException(409, "Upload requires a new scan job")
    if not files or len(files) > 200:
        raise HTTPException(422, "Supply one or more PDF or ZIP files")
    inputs: list[tuple[str, bytes]] = []
    total_bytes = 0
    try:
        for file in files:
            name, content, size = await _read_upload_bounded(file, settings.max_upload_bytes - total_bytes)
            inputs.append((name, content))
            total_bytes += size
        return await _process_scan_inputs(job, inputs, user, db)
    finally:
        # UploadFile uses a spooled temporary file; closing removes its temporary source.
        for file in files:
            await file.close()


class ScanReviewCorrection(BaseModel):
    field_name: str = Field(min_length=1, max_length=80)
    value_text: str = Field(default="", max_length=10000)
    value_number: float | None = None


class ScanReviewResolveIn(BaseModel):
    corrections: list[ScanReviewCorrection] = Field(default_factory=list, max_length=100)
    company_name: str | None = Field(default=None, max_length=320)
    dba: str | None = Field(default=None, max_length=320)
    contacts: list[dict] | None = None
    statements: list[dict] | None = None
    resolution_note: str = Field(default="", max_length=2000)


@router.get("/mca-learning")
async def list_mca_learning(user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    organization_id = user._forge_organization_id
    rules = await active_rules(db, organization_id)
    revoked = (await db.scalars(latest_query(organization_id).where(McaLearningEvent.decision == "revoked")
                              .order_by(McaLearningEvent.created_at.desc(), McaLearningEvent.originator_name,
                                        McaLearningEvent.originator_id))).all()
    history = (await db.scalars(select(McaLearningEvent).where(McaLearningEvent.organization_id == organization_id)
                               .order_by(McaLearningEvent.created_at.desc(), McaLearningEvent.revision.desc()).limit(100))).all()
    return {"rules": rules, "revoked": [event_payload(event) for event in revoked], "history": [event_payload(event) for event in history]}


@router.post("/mca-learning")
async def save_mca_learning(data: LearningDecision, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    organization_id = user._forge_organization_id
    previous = await db.scalar(latest_query(organization_id).where(
        McaLearningEvent.originator_name == data.originator_name,
        McaLearningEvent.originator_id == data.originator_id))
    revision = previous.revision if previous else 0
    if revision != data.expected_revision:
        raise HTTPException(409, "MCA decision changed; reload before saving")
    if data.decision == "revoked" and (not previous or previous.decision == "revoked"):
        raise HTTPException(409, "No active decision to revoke")
    event = McaLearningEvent(organization_id=organization_id, originator_name=data.originator_name,
                             originator_id=data.originator_id, revision=revision+1,
                             decision=data.decision, funder_name=data.funder_name, reviewed_by_user_id=user.id)
    db.add(event)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "MCA decision changed; reload before saving") from exc
    return event_payload(event)


@router.get("/jobs/{job_id}/review")
async def list_scan_review(job_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    job = await owned_job(job_id, user, db)
    results = list((await db.scalars(select(ScanCompanyResult).where(
        ScanCompanyResult.scan_job_id == job.id,
        ScanCompanyResult.needs_review.is_(True),
        ScanCompanyResult.committed.is_(False),
    ).order_by(ScanCompanyResult.created_at))).all())
    payload = []
    for result in results:
        fields = list((await db.scalars(select(ScanFieldResult).where(
            ScanFieldResult.scan_company_result_id == result.id
        ).order_by(ScanFieldResult.created_at))).all())
        payload.append({
            "id": result.id, "company_key": result.company_key, "company_name": result.company_name,
            "dba": result.dba, "score": result.score, "review_reasons": result.review_reasons_json or [],
            "fields": [{
                "id": f.id, "name": f.field_name,
                "value_text": "" if f.field_name.lower() in SENSITIVE_FIELDS else f.value_text,
                "value_number": None if f.field_name.lower() in SENSITIVE_FIELDS else f.value_number,
                "redacted": f.field_name.lower() in SENSITIVE_FIELDS,
                "source_type": f.source_type, "source_document_id": f.source_document_id,
                "extraction_method": f.extraction_method, "confidence": f.confidence,
                "state": f.state, "selected": f.selected,
            } for f in fields],
        })
    return {"job": job_state(job), "review": payload}


def _statement_financial_snapshot(statements: list) -> list[dict]:
    """Retain amounts and dates, not arbitrary fields from submitted statement rows."""
    result = []
    for row in statements:
        if not isinstance(row, dict):
            continue
        raw_date = row.get("date")
        values = {key: statement_amount(row[key]) for key in
                  ("deposits", "ending", "withdrawals", "starting") if key in row}
        values["date"] = raw_date if isinstance(raw_date, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_date) else None
        result.append(values)
    return result


@router.get("/jobs/{job_id}/review/{result_id}/financial-history")
async def scan_financial_review_history(job_id: str, result_id: str, user: User = Depends(current_user),
                                        db: AsyncSession = Depends(db_session)):
    job = await owned_job(job_id, user, db)
    result = await db.get(ScanCompanyResult, result_id)
    if result is None or result.scan_job_id != job.id:
        raise HTTPException(404, "Scan company result not found")
    return {"company_result_id": result.id, "history": result.financial_review_history_json or []}


@router.post("/jobs/{job_id}/review/{result_id}/resolve")
async def resolve_scan_review(job_id: str, result_id: str, data: ScanReviewResolveIn,
                              user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    job = await owned_job(job_id, user, db, lock=True)
    if job.status in {"committed", "failed", "stopped", "paused", "running"}:
        raise HTTPException(409, "Scan job is not accepting review changes")
    result = await db.get(ScanCompanyResult, result_id)
    if not result or result.scan_job_id != job.id:
        raise HTTPException(404, "Scan company result not found")
    if result.committed:
        raise HTTPException(409, "Company result is already committed")
    if not data.corrections and data.company_name is None and data.dba is None and data.contacts is None and data.statements is None:
        raise HTTPException(422, "A review resolution must contain an explicit correction")

    staged = dict(result.staged_data_json or {})
    existing_fields = list((await db.scalars(select(ScanFieldResult).where(
        ScanFieldResult.scan_company_result_id == result.id
    ))).all())
    by_name: dict[str, list[ScanFieldResult]] = {}
    for field in existing_fields:
        by_name.setdefault(field.field_name.lower(), []).append(field)

    # The extraction evidence uses short financial field names; commit uses the
    # canonical staged amount keys. Accept both spellings with one mapping.
    financial_fields = {"revenue": "revenue_amount", "monthly_deposits": "monthly_deposits_amount",
                        "ending_balance": "ending_balance_amount"}
    field_aliases = {key: name for name, key in financial_fields.items()}
    prepared = []
    corrected_names = set()
    for correction in data.corrections:
        name = correction.field_name.strip().lower()
        if not name:
            raise HTTPException(422, "Correction field name is required")
        name = field_aliases.get(name, name)
        if name in corrected_names:
            raise HTTPException(422, "Duplicate correction field")
        corrected_names.add(name)
        value_text = correction.value_text
        value_number = correction.value_number
        staged_key = financial_fields.get(name, name)
        if name in financial_fields:
            raw = value_text.strip().replace("$", "").replace(",", "")
            if raw.startswith("(") and raw.endswith(")"):
                raw = "-" + raw[1:-1]
            if value_text.strip() or value_number is not None:
                number = statement_amount(raw if value_text.strip() else value_number)
                if number is None or (value_number is not None and number != value_number):
                    raise HTTPException(422, "Enter one valid financial correction amount")
                value_number = number
                value_text = str(number)
            else:
                value_text = ""
            staged_value = value_number
        else:
            staged_value = value_text if value_text != "" else value_number
        prepared.append((name, staged_key, value_text, value_number, staged_value))

    financial_changes = {}
    for name, staged_key, _, _, staged_value in prepared:
        if name in financial_fields:
            previous_value = statement_amount(staged.get(staged_key))
            if previous_value != staged_value:
                prior_fields = [f for alias in {name, staged_key} for f in by_name.get(alias, []) if f.selected]
                financial_changes[name] = {
                    "before": previous_value, "after": staged_value,
                    "prior_field_ids": sorted({f.id for f in prior_fields}),
                    "source_document_ids": sorted({f.source_document_id for f in prior_fields if f.source_document_id}),
                }
    statement_change = None
    if data.statements is not None:
        before_statements = _statement_financial_snapshot(result.statements_json or [])
        after_statements = _statement_financial_snapshot(data.statements)
        if before_statements != after_statements:
            statement_change = {"before": before_statements, "after": after_statements}
    if financial_changes or statement_change is not None:
        result.financial_review_history_json = [*(result.financial_review_history_json or []), {
            "reviewed_at": now().isoformat(), "effective_user_id": user.id,
            "actor_user_id": db.info.get("work_account_actor_id") or user.id,
            "amounts": financial_changes, "statements": statement_change,
        }]

    for name, staged_key, value_text, value_number, staged_value in prepared:
        # Keep the scanner's original evidence; only remove it from the selected commit view.
        for alias in {name, staged_key}:
            for field in by_name.get(alias, []):
                if field.selected:
                    field.selected = False
        if name in financial_fields:
            staged[staged_key] = staged_value
            if name == "revenue":
                staged["revenue_source"] = "manual review" if staged_value is not None else ""
        else:
            staged[staged_key] = encrypt_staged_value(name, str(staged_value if staged_value is not None else ""))
        db.add(ScanFieldResult(
            scan_company_result_id=result.id, field_name=name,
            value_text=encrypt_staged_value(name, value_text), value_number=value_number,
            source_type="review", source_document_id=None, extraction_method="manual_review",
            confidence=None, state="found" if value_text or value_number is not None else "absent",
            selected=True,
        ))

    if data.company_name is not None:
        result.company_name = data.company_name.strip()
        for field in by_name.get("company", []) + by_name.get("company_name", []):
            if field.selected:
                field.selected = False
        db.add(ScanFieldResult(scan_company_result_id=result.id, field_name="company_name",
                               value_text=result.company_name, source_type="review", extraction_method="manual_review",
                               state="found" if result.company_name else "absent", selected=True))
    if data.dba is not None:
        result.dba = data.dba.strip()
        for field in by_name.get("dba", []):
            if field.selected:
                field.selected = False
        db.add(ScanFieldResult(scan_company_result_id=result.id, field_name="dba",
                               value_text=result.dba, source_type="review", extraction_method="manual_review",
                               state="found" if result.dba else "absent", selected=True))
    if data.contacts is not None:
        result.contacts_json = data.contacts
    if data.statements is not None:
        result.statements_json = data.statements
    if not str(result.company_name or staged.get("company") or "").strip():
        raise HTTPException(422, "Company name is required before review can be resolved")

    result.staged_data_json = staged
    result.needs_review = False
    # Preserve prior reasons as historical evidence and append an explicit resolution marker.
    reasons = list(result.review_reasons_json or [])
    note = data.resolution_note.strip()
    reasons.append("RESOLVED_BY_REVIEW" + (f": {note}" if note else ""))
    result.review_reasons_json = reasons
    remaining = await db.scalar(select(ScanCompanyResult.id).where(
        ScanCompanyResult.scan_job_id == job.id,
        ScanCompanyResult.needs_review.is_(True),
        ScanCompanyResult.committed.is_(False),
        ScanCompanyResult.id != result.id,
    ).limit(1))
    job.status = "needs_review" if remaining else "staged"
    await db.commit()
    publish_job_state(job)
    return {"job": job_state(job), "company_result_id": result.id, "resolved": True,
            "review_reasons": result.review_reasons_json}


@router.post("/jobs/{job_id}/commit")
async def commit_scan_job(job_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    job = await owned_job(job_id, user, db, lock=True)
    await authorize_scan_actor(db, job, user.id)
    if job.status == "committed":
        # Keep the response schema stable for idempotent retries. A committed job
        # has no remaining review rows, so both counters are explicit zeroes.
        return {"job": job_state(job), "committed": 0, "needs_review": 0}
    if job.status not in {"staged", "needs_review"}:
        raise HTTPException(409, "Only completed staging or review jobs can be committed")
    results = list((await db.scalars(select(ScanCompanyResult).where(ScanCompanyResult.scan_job_id == job.id, ScanCompanyResult.committed.is_(False)))).all())
    review = [r for r in results if r.needs_review]
    ready = [r for r in results if not r.needs_review]
    committed = 0
    for result in ready:
        try:
            async with db.begin_nested():
                await commit_company_result(db, result, actor_id=user.id)
            committed += 1
        except (ValueError, IntegrityError) as exc:
            result.needs_review = True
            result.review_reasons_json = [*(result.review_reasons_json or []), str(exc)]
    if any(not r.committed for r in results):
        job.status = "needs_review"
    else:
        job.status = "committed"
        job.committed_at = now()
    await authorize_scan_actor(db, job, user.id)
    await db.commit()
    publish_job_state(job)
    return {"job": job_state(job), "committed": committed, "needs_review": len(review) + sum(1 for r in ready if r.needs_review)}
