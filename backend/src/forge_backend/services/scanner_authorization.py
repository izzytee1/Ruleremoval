"""Shared Scanner job ownership and execution-time permissions."""
from fastapi import HTTPException
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from forge_backend.api.dependencies import refresh_member_authorization
from forge_backend.models import Lead, LeadDocument, ScanCompanyResult, ScanDocument, ScanJob, User
from forge_backend.services.lead_access import lead_scope, lead_reference_scope


def _own_scan_scope(user, job):
    hidden_company = select(ScanCompanyResult.id).where(
        ScanCompanyResult.scan_job_id == job.id,
        or_(~lead_reference_scope(user, ScanCompanyResult.lead_id),
            and_(ScanCompanyResult.lead_id.is_(None), select(Lead.id).where(
                ~lead_scope(user),
                or_(and_(ScanCompanyResult.company_name != "", func.lower(Lead.company_name) == func.lower(ScanCompanyResult.company_name)),
                    and_(ScanCompanyResult.dba != "", func.lower(Lead.dba) == func.lower(ScanCompanyResult.dba)))
            ).correlate(ScanCompanyResult).exists()))).correlate(job).exists()
    hidden_document = select(ScanDocument.id).join(LeadDocument, LeadDocument.id == ScanDocument.lead_document_id).where(
        ScanDocument.scan_job_id == job.id, ~lead_reference_scope(user, LeadDocument.lead_id)
    ).correlate(job).exists()
    return ~hidden_company & ~hidden_document



def scanner_job_scope(user):
    # Versions retain the source-job privacy boundary, including if a lead
    # becomes private after a rescan was started. New results are checked too.
    conditions = [_own_scan_scope(user, ScanJob)]
    for key in ("previous_scan_id", "root_scan_id"):
        parent = aliased(ScanJob)
        reference = ScanJob.settings_json[key].as_string()
        conditions.append(or_(reference.is_(None), select(parent.id).where(
            parent.id == reference, _own_scan_scope(user, parent)
        ).correlate(ScanJob).exists()))
    return and_(*conditions)


async def require_scan_job_access(db, job, actor):
    if not await db.scalar(select(ScanJob.id).where(ScanJob.id == job.id, scanner_job_scope(actor))):
        raise HTTPException(404, "Scan job not found")


async def authorize_scan_actor(db: AsyncSession, job: ScanJob, actor_id: str) -> User:
    actor = await refresh_member_authorization(db, actor_id)
    await require_scan_job_access(db, job, actor)
    return actor
