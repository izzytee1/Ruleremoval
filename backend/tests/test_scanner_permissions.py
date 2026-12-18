"""Scanner access for active members and shared organization leads."""
import asyncio

import pytest
from fastapi import Depends, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select, func

from dbfixtures import TEST_ORGANIZATION, temporary_database
from forge_backend.api import scanner_router
from forge_backend.api.dependencies import current_user, refresh_member_authorization
from forge_backend.core.database import db_session
from forge_backend.main import app
from forge_backend.models import Lead, OrganizationMembership, ScanCompanyResult, ScanDocument, ScanJob, User
from forge_backend.services import whatsapp_enrichment
from forge_backend.services.scanner_commit import commit_company_result

GRANTS = ("scanner.use", "scanner.scan", "scanner.review", "scanner.commit", "leads.read", "leads.write")


def seed_scanner(db):
    for user_id in ("rep", "other"):
        db.seed_identity(User(id=user_id, username=user_id, email=user_id+"@example.test",
                              display_name=user_id, role="rep", active=True), permissions=GRANTS)


async def deactivate(session):
    member = await session.get(OrganizationMembership, (TEST_ORGANIZATION, "rep"))
    member.active = False
    await session.commit()


@pytest.mark.parametrize("method,path,payload", [
    ("POST", "/jobs", {}),
    ("POST", "/jobs/job/extract", {"documents": []}),
    ("PUT", "/jobs/job/sync", {}),
    ("POST", "/jobs/job/ocr", None),
    ("POST", "/jobs/job/review/result/resolve", {"company_name": "Changed"}),
    ("GET", "/mca-learning", None),
    ("POST", "/mca-learning", {"originator_name":"Synthetic ACH","originator_id":"ABC1234567","decision":"rejected_mca","reviewed":True}),
    ("POST", "/jobs/job/commit", None),
])
def test_inactive_member_cannot_use_scanner(method, path, payload):
    with temporary_database() as db:
        seed_scanner(db)
        db.seed(ScanJob(id="job", created_by_user_id="rep", status="staged"))
        db.run(deactivate)

        async def actor(session=Depends(db_session)):
            return await refresh_member_authorization(session, "rep")

        saved = dict(app.dependency_overrides)
        app.dependency_overrides.update({current_user: actor, db_session: db.dependency})
        try:
            with TestClient(app) as client:
                response = client.request(method, "/api/v1/scanner"+path, json=payload)
                assert response.status_code == 403, response.text
                assert client.get("/api/v1/scanner/jobs/job").status_code == 403
        finally:
            app.dependency_overrides.clear()
            app.dependency_overrides.update(saved)


def test_scanner_deactivation_during_engine_discards_upload(monkeypatch):
    with temporary_database() as db:
        seed_scanner(db)
        db.seed(ScanJob(id="job", created_by_user_id="rep"))
        monkeypatch.setattr(scanner_router, "extract_pdf_document", lambda *args: {
            "source_id": "test.pdf", "name": "test.pdf", "text": "Synthetic company",
        })

        async def engine(_documents, _learning_rules):
            await asyncio.to_thread(db.run, deactivate)
            return {"rows": [], "auditRows": []}
        monkeypatch.setattr(scanner_router, "run_v44_engine", engine)

        async def work(session):
            actor = await session.get(User, "rep")
            job = await session.get(ScanJob, "job")
            with pytest.raises(HTTPException) as error:
                await scanner_router._process_scan_inputs(job, [("test.pdf", b"test")], actor, session)
            assert error.value.status_code == 403
        db.run(work)

        async def verify(session):
            job = await session.get(ScanJob, "job")
            assert job.status == "failed"
            assert "access changed" in job.error_text
            assert await session.scalar(select(func.count()).select_from(ScanCompanyResult)) == 0
            assert await session.scalar(select(func.count()).select_from(ScanDocument)) == 0
        db.run(verify)


@pytest.mark.parametrize("explicit_match", [False, True])
def test_rep_scanner_can_update_another_reps_lead(explicit_match):
    with temporary_database() as db:
        seed_scanner(db)
        db.seed(Lead(id="foreign-lead", external_id="foreign", company_name="Acme",
                     owner_user_id="other", revenue_amount=50000),
                ScanJob(id="job", created_by_user_id="rep", status="staged"),
                ScanCompanyResult(id="result", scan_job_id="job", company_key="Acme", company_name="Acme",
                                  lead_id="foreign-lead" if explicit_match else None,
                                  staged_data_json={"revenue_amount": 90000}))

        async def work(session):
            actor = await refresh_member_authorization(session, "rep")
            response = await scanner_router.commit_scan_job("job", actor, session)
            assert response["committed"] == 1
            lead = await session.get(Lead, "foreign-lead")
            assert lead.owner_user_id == "other" and lead.revenue_amount == 100000
            assert await session.scalar(select(func.count()).select_from(Lead)) == 1
            result = await session.get(ScanCompanyResult, "result")
            assert result.committed
        db.run(work)


def test_commit_service_checks_active_membership():
    with temporary_database() as db:
        seed_scanner(db)
        db.seed(ScanJob(id="job", created_by_user_id="rep", status="staged"),
                ScanCompanyResult(id="result", scan_job_id="job", company_key="Acme", company_name="Acme"))
        db.run(deactivate)

        async def work(session):
            result = await session.get(ScanCompanyResult, "result")
            with pytest.raises(HTTPException) as error:
                await commit_company_result(session, result, actor_id="rep")
            assert error.value.status_code == 403
            assert not result.committed
            assert await session.scalar(select(func.count()).select_from(Lead)) == 0
        db.run(work)


def test_rep_scanner_commit_uses_own_whatsapp_bridge(monkeypatch):
    calls = []

    async def lookup(method, path, *, user_id):
        calls.append((method, path, user_id))
        return {"exists": False}
    monkeypatch.setattr(whatsapp_enrichment, "wa_request", lookup)

    with temporary_database() as db:
        seed_scanner(db)
        db.seed(ScanJob(id="job", created_by_user_id="rep", status="staged"),
                ScanCompanyResult(id="result", scan_job_id="job", company_key="Acme", company_name="Acme",
                                  contacts_json=[{"name": "Synthetic Contact", "phones": ["+12125550100"]}]))

        async def work(session):
            actor = await session.get(User, "rep")
            response = await scanner_router.commit_scan_job("job", actor, session)
            assert response["committed"] == 1
            lead = await session.scalar(select(Lead))
            assert lead.owner_user_id == "rep"
        db.run(work)
        assert calls == [("GET", "/profile/12125550100", "rep")]
