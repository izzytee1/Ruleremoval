from __future__ import annotations
from datetime import datetime, timezone
from uuid import uuid4
from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from forge_backend.core.database import Base


def uid() -> str:
    return str(uuid4())


def now() -> datetime:
    return datetime.now(timezone.utc)


class ScanJob(Base):
    __tablename__ = "scan_jobs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    created_by_user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    status: Mapped[str] = mapped_column(String(32), default="created", index=True)
    total_files: Mapped[int] = mapped_column(Integer, default=0)
    pdf_files: Mapped[int] = mapped_column(Integer, default=0)
    application_files: Mapped[int] = mapped_column(Integer, default=0)
    statement_files: Mapped[int] = mapped_column(Integer, default=0)
    ocr_files: Mapped[int] = mapped_column(Integer, default=0)
    failures: Mapped[int] = mapped_column(Integer, default=0)
    warnings: Mapped[int] = mapped_column(Integer, default=0)
    companies_found: Mapped[int] = mapped_column(Integer, default=0)
    settings_json: Mapped[dict] = mapped_column(JSON, default=dict)
    error_text: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    committed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ScanDocument(Base):
    __tablename__ = "scan_documents"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    scan_job_id: Mapped[str] = mapped_column(ForeignKey("scan_jobs.id"), index=True)
    lead_document_id: Mapped[str | None] = mapped_column(ForeignKey("lead_documents.id"), nullable=True, index=True)
    source_id: Mapped[str] = mapped_column(String(900))
    original_filename: Mapped[str] = mapped_column(String(500))
    display_filename: Mapped[str] = mapped_column(String(240), default="")
    document_type: Mapped[str] = mapped_column(String(32), default="unknown", index=True)
    statement_month: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)
    mime_type: Mapped[str] = mapped_column(String(160), default="application/pdf")
    object_key: Mapped[str | None] = mapped_column(String(900), nullable=True, unique=True)
    storage_backend: Mapped[str | None] = mapped_column(String(20), nullable=True)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    extraction_status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    ocr_status: Mapped[str] = mapped_column(String(32), default="not_needed", index=True)
    association_status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    company_key: Mapped[str] = mapped_column(String(320), default="")
    warnings_json: Mapped[list] = mapped_column(JSON, default=list)
    extracted_text: Mapped[str] = mapped_column(Text, default="")
    first_page_text: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    __table_args__ = (UniqueConstraint("scan_job_id", "source_id"),)


class ScanCompanyResult(Base):
    __tablename__ = "scan_company_results"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    scan_job_id: Mapped[str] = mapped_column(ForeignKey("scan_jobs.id"), index=True)
    company_key: Mapped[str] = mapped_column(String(320), index=True)
    company_name: Mapped[str] = mapped_column(String(320), default="")
    dba: Mapped[str] = mapped_column(String(320), default="")
    staged_data_json: Mapped[dict] = mapped_column(JSON, default=dict)
    contacts_json: Mapped[list] = mapped_column(JSON, default=list)
    statements_json: Mapped[list] = mapped_column(JSON, default=list)
    financial_review_history_json: Mapped[list] = mapped_column(JSON, default=list)
    score: Mapped[int] = mapped_column(Integer, default=0)
    needs_review: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    review_reasons_json: Mapped[list] = mapped_column(JSON, default=list)
    lead_id: Mapped[str | None] = mapped_column(ForeignKey("leads.id"), nullable=True, index=True)
    committed: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)
    __table_args__ = (UniqueConstraint("scan_job_id", "company_key"),)


class ScanFieldResult(Base):
    __tablename__ = "scan_field_results"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    scan_company_result_id: Mapped[str] = mapped_column(ForeignKey("scan_company_results.id"), index=True)
    field_name: Mapped[str] = mapped_column(String(80), index=True)
    value_text: Mapped[str] = mapped_column(Text, default="")
    value_number: Mapped[float | None] = mapped_column(Float, nullable=True)
    source_type: Mapped[str] = mapped_column(String(40), default="", index=True)
    source_document_id: Mapped[str | None] = mapped_column(ForeignKey("scan_documents.id"), nullable=True, index=True)
    extraction_method: Mapped[str] = mapped_column(String(32), default="native_pdf")
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    state: Mapped[str] = mapped_column(String(32), default="found", index=True)
    selected: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)


class McaLearningEvent(Base):
    """Append-only review decisions; a newer revision can revoke an earlier one."""
    __tablename__ = "mca_learning_events"
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True)
    originator_name: Mapped[str] = mapped_column(String(80), primary_key=True)
    originator_id: Mapped[str] = mapped_column(String(10), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    funder_name: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    reviewed_by_user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, nullable=False)
