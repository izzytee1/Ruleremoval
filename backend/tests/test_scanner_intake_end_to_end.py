"""Real PDF bytes through the backend scanner and normal CRM document API."""
from __future__ import annotations

import base64
import hashlib
import pytest
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from dbfixtures import temporary_database
from forge_backend.core.config import settings
from forge_backend.core.crypto import decrypt_lead_pii
from forge_backend.core.database import db_session
from forge_backend.api.dependencies import current_user
from forge_backend.main import app
from forge_backend.models import Lead, ScanCompanyResult, ScanDocument, ScanFieldResult, ScanJob, User
from forge_backend.services.scanner_intake import ScannerIntakeError, unpack_inputs
from forge_backend.services.live_events import live_hub




SCANNER_TEST_PERMISSIONS = ("scanner.use", "scanner.scan", "scanner.review", "scanner.commit", "leads.read", "leads.write")


@pytest.fixture(autouse=True)
def scanner_test_auth():
    user = User(id="scan-owner", username="owner", email="owner@example.com", display_name="owner", role="owner", active=True)
    user._forge_permissions = set(SCANNER_TEST_PERMISSIONS)
    app.dependency_overrides[current_user] = lambda: user
    yield
    app.dependency_overrides.pop(current_user, None)

def pdf_with_lines(*lines: str) -> bytes:
    escaped = [line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for line in lines]
    content = ("BT /F1 12 Tf 72 750 Td 20 TL " + " ".join(f"({line}) Tj T*" for line in escaped) + " ET").encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
    ]
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, value in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf.extend(f"{index} 0 obj\n".encode() + value + b"\nendobj\n")
    xref = len(pdf)
    pdf.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        pdf.extend(f"{offset:010} 00000 n \n".encode())
    pdf.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode())
    return bytes(pdf)


def test_pdf_upload_keeps_scanner_results_without_retaining_source_files(tmp_path):
    saved = (settings.storage_backend, settings.storage_local_root)
    settings.storage_backend, settings.storage_local_root = "local", str(tmp_path / "storage")
    pdf = pdf_with_lines("Business Name: Acme LLC", "Owner Name: John Smith", "Monthly Revenue: $87,001",
                         "Business Address: 123 Main St Miami FL 33101", "EIN: 12-3456789",
                         "SSN: 123-45-6789", "Date of Birth: 03/14/1984")
    statement_pdf = pdf_with_lines(
        "Chase Business Checking", "Statement Period: 01/01/2026 to 01/31/2026",
        "Account Number: 123456789", "Routing Number: 021000021",
        "CHECKING SUMMARY", "Beginning Balance $1,000.00",
        "Deposits and Additions $87,500.00", "Electronic Withdrawals $88,000.00",
        "Ending Balance ($500.00)", "*end*summary",
    )
    owner_events = live_hub.subscribe("scan-owner", "owner")
    other_events = live_hub.subscribe("other-user", "rep")
    try:
        with temporary_database() as database:
            from fastapi import Depends
            from forge_backend.api.dependencies import current_user, refresh_member_authorization
            database.seed_identity(User(id="scan-owner", username="owner", email="owner@example.com", display_name="owner", role="owner", active=True), permissions=SCANNER_TEST_PERMISSIONS)
            async def scan_actor(session=Depends(db_session)):
                return await refresh_member_authorization(session, "scan-owner")
            app.dependency_overrides[db_session] = database.dependency
            app.dependency_overrides[current_user] = scan_actor
            client = TestClient(app)
            job_id = client.post("/api/v1/scanner/jobs", json={}).json()["job"]["id"]
            uploaded = client.post(f"/api/v1/scanner/jobs/{job_id}/upload",
                                   files=[("files", ("app.pdf", pdf, "application/pdf")),
                                          ("files", ("jan.pdf", statement_pdf, "application/pdf"))])
            assert uploaded.status_code == 200, uploaded.text
            assert uploaded.json()["job"]["application_files"] == 1
            assert uploaded.json()["job"]["statement_files"] == 1
            staged = database.run(lambda db: db.scalar(select(ScanCompanyResult)))
            assert staged.staged_data_json["ein"].startswith("enc:")
            assert staged.staged_data_json["ssn"].startswith("enc:")
            assert staged.staged_data_json["dob"].startswith("enc:")
            assert staged.staged_data_json["account_number"].startswith("enc:")
            assert staged.staged_data_json["routing_number"].startswith("enc:")
            assert staged.score > 0 and not staged.needs_review
            field_count = database.run(lambda db: db.scalar(select(func.count()).select_from(ScanFieldResult)))
            assert field_count >= 10
            job_details = client.get(f"/api/v1/scanner/jobs/{job_id}").json()
            job_fields = {field["name"]: field for field in job_details["companies"][0]["fields"]}
            assert job_fields["revenue"]["source_document_id"]
            assert job_fields["ein"]["redacted"] and job_fields["ein"]["value_text"] == ""
            assert job_fields["account_number"]["redacted"]
            assert job_fields["routing_number"]["redacted"]
            committed = client.post(f"/api/v1/scanner/jobs/{job_id}/commit")
            assert committed.status_code == 200 and committed.json()["committed"] == 1
            assert owner_events.queue.qsize() >= 3
            assert owner_events.queue.qsize() >= 3  # Target 77: scanner events shared within authenticated tenant
            lead = database.run(lambda db: db.scalar(select(Lead)))
            candidates = client.get(f"/api/v1/scanner/jobs/{job_id}/committed-leads")
            assert candidates.status_code == 200
            assert candidates.json() == [{"external_id": lead.external_id, "revision": lead.revision}]
            scan_documents = database.run(lambda db: db.scalars(select(ScanDocument)))
            assert lead.owner_user_id == "scan-owner"
            assert (lead.revenue_amount, lead.approval_amount) == (100000, 250000)
            assert decrypt_lead_pii(lead.ein) == "12-3456789"
            assert decrypt_lead_pii(lead.ssn) == "123-45-6789"
            assert decrypt_lead_pii(lead.date_of_birth) == "03/14/84"
            assert decrypt_lead_pii(lead.bank_account) == "123456789"
            assert decrypt_lead_pii(lead.routing_number) == "021000021"
            assert lead.scanner_provenance_json["revenue"]["document_id"]
            assert {document.sha256 for document in scan_documents} == {
                hashlib.sha256(pdf).hexdigest(), hashlib.sha256(statement_pdf).hexdigest(),
            }
            assert all(document.object_key is None for document in scan_documents)
            assert all(document.storage_backend is None for document in scan_documents)
            assert all(document.association_status == "content_not_stored" for document in scan_documents)
            assert not (tmp_path / "storage").exists()
            response_lead = client.get("/api/v1/leads").json()["leads"][0]
            assert response_lead["scanner_score"] == staged.score
            assert response_lead["revenue_source"] == "application monthly revenue"
            assert client.post(f"/api/v1/scanner/jobs/{job_id}/commit").json()["committed"] == 0
            second_job = client.post("/api/v1/scanner/jobs", json={}).json()["job"]["id"]
            assert client.post(f"/api/v1/scanner/jobs/{second_job}/upload", files=[
                ("files", ("app.pdf", pdf, "application/pdf")),
                ("files", ("jan.pdf", statement_pdf, "application/pdf")),
            ]).status_code == 200
            assert client.post(f"/api/v1/scanner/jobs/{second_job}/commit").json()["committed"] == 1
            assert database.run(lambda db: db.scalar(select(func.count()).select_from(Lead))) == 1
            assert database.run(lambda db: db.scalar(select(func.count()).select_from(ScanDocument))) == 4
    finally:
        live_hub.unsubscribe(owner_events)
        live_hub.unsubscribe(other_events)
        app.dependency_overrides.clear()
        settings.storage_backend, settings.storage_local_root = saved


def test_nested_zip_bad_pdf_does_not_end_whole_job(tmp_path):
    saved = (settings.storage_backend, settings.storage_local_root)
    settings.storage_backend, settings.storage_local_root = "local", str(tmp_path / "storage")
    good = pdf_with_lines("Business Name: Acme LLC", "Owner Name: John Smith", "Monthly Revenue: $87,001",
                          "Business Address: 123 Main St Miami FL 33101")
    inner = BytesIO()
    with ZipFile(inner, "w", ZIP_DEFLATED) as archive:
        archive.writestr("Acme/app.pdf", good)
        archive.writestr("Acme/bad.pdf", b"not a pdf")
    outer = BytesIO()
    with ZipFile(outer, "w", ZIP_DEFLATED) as archive:
        archive.writestr("batch.zip", inner.getvalue())
    try:
        with temporary_database() as database:
            database.seed_identity(User(id="scan-owner", username="owner", email="owner@example.com", display_name="owner", role="owner", active=True), permissions=SCANNER_TEST_PERMISSIONS)
            app.dependency_overrides[db_session] = database.dependency
            client = TestClient(app)
            job_id = client.post("/api/v1/scanner/jobs", json={}).json()["job"]["id"]
            response = client.post(f"/api/v1/scanner/jobs/{job_id}/upload",
                                   files=[("files", ("outer.zip", outer.getvalue(), "application/zip"))])
            assert response.status_code == 200, response.text
            assert (response.json()["companies"], response.json()["job"]["failures"]) == (1, 1)
            assert {row["kind"] for row in response.json()["audit"]} == {"application", "read-error"}
    finally:
        app.dependency_overrides.clear()
        settings.storage_backend, settings.storage_local_root = saved


def test_scanner_viewer_contract_keeps_request_scoped_original_unavailable():
    with temporary_database() as database:
        database.seed_identity(User(id="scan-owner", username="owner", email="owner@example.com",
                                    display_name="owner", role="owner", active=True),
                               permissions=SCANNER_TEST_PERMISSIONS)
        job = ScanJob(id="viewer-job", created_by_user_id="scan-owner", status="staged")
        document = ScanDocument(
            id="viewer-document", scan_job_id=job.id, source_id="Acme/app.pdf",
            original_filename="app.pdf", sha256="a" * 64, page_count=2,
            extraction_status="extracted", association_status="matched",
        )
        database.seed(job, document)
        app.dependency_overrides[db_session] = database.dependency
        try:
            client = TestClient(app)
            response = client.get(f"/api/v1/scanner/jobs/{job.id}/documents/{document.id}/viewer")
            assert response.status_code == 200
            body = response.json()
            assert body["document"]["id"] == document.id
            assert body["document"]["source_id"] == "Acme/app.pdf"
            assert body["content_path"] is None
            assert body["available"] is False
            assert body["availability"] == "request_scoped_unavailable"
        finally:
            app.dependency_overrides.clear()


def test_embedded_source_bytes_are_not_persisted_by_legacy_extract_route(tmp_path):
    saved = (settings.storage_backend, settings.storage_local_root)
    saved_env = settings.env
    settings.storage_backend, settings.storage_local_root = "local", str(tmp_path / "storage")
    text = "Business Name: Acme LLC\nOwner Name: John Smith\nMonthly Revenue: $87,001"
    first = pdf_with_lines("First file")
    second = pdf_with_lines("Second file")
    def payload(content):
        return {"documents": [{"source_id": "Acme/app.pdf", "name": "Acme/app.pdf", "text": text,
                               "content_base64": base64.b64encode(content).decode()}]}
    try:
        with temporary_database() as database:
            database.seed_identity(User(id="scan-owner", username="owner", email="owner@example.com", display_name="owner", role="owner", active=True), permissions=SCANNER_TEST_PERMISSIONS)
            app.dependency_overrides[db_session] = database.dependency
            client = TestClient(app)
            job_id = client.post("/api/v1/scanner/jobs", json={}).json()["job"]["id"]
            assert client.post(f"/api/v1/scanner/jobs/{job_id}/extract", json=payload(first)).status_code == 200
            stored = database.run(lambda db: db.scalar(select(ScanDocument)))
            assert stored.object_key is None and stored.storage_backend is None
            assert client.post(f"/api/v1/scanner/jobs/{job_id}/extract", json=payload(second)).status_code == 200
            stored = database.run(lambda db: db.scalar(select(ScanDocument)))
            assert stored.object_key is None and stored.storage_backend is None
            settings.env = "production"
            assert client.post(f"/api/v1/scanner/jobs/{job_id}/extract", json=payload(first)).status_code == 410
            assert client.post(f"/api/v1/scanner/jobs/{job_id}/documents", json={
                "source_id": "app.pdf", "original_filename": "app.pdf", "sha256": "0" * 64,
            }).status_code == 410
            assert client.post(f"/api/v1/scanner/jobs/{job_id}/results", json={
                "company_key": "Acme",
            }).status_code == 410
            assert client.put(f"/api/v1/scanner/jobs/{job_id}/sync", json={}).status_code == 410
    finally:
        settings.env = saved_env
        app.dependency_overrides.clear()
        settings.storage_backend, settings.storage_local_root = saved


def test_zip_path_traversal_is_rejected():
    archive_bytes = BytesIO()
    with ZipFile(archive_bytes, "w", ZIP_DEFLATED) as archive:
        archive.writestr("../outside.pdf", b"%PDF-1.4")
    try:
        unpack_inputs([("batch.zip", archive_bytes.getvalue())])
    except ScannerIntakeError:
        pass
    else:
        raise AssertionError("ZIP path traversal was accepted")


def test_image_upload_is_converted_for_the_existing_pdf_ocr_pipeline():
    from PIL import Image
    from forge_backend.api.scanner_router import _scanner_upload_type

    assert _scanner_upload_type("application.png") == "image"

    image = Image.new("RGB", (80, 40), "white")
    source = BytesIO()
    image.save(source, format="PNG")
    converted = unpack_inputs([("application.png", source.getvalue())])
    assert len(converted) == 1
    assert converted[0][0] == "application.png.pdf"
    assert converted[0][1].startswith(b"%PDF-")


def test_corrupt_image_is_rejected():
    with pytest.raises(ScannerIntakeError, match="Image cannot be opened"):
        unpack_inputs([("application.png", b"not an image")])


def test_scanner_intake_rejects_above_total_byte_limit():
    from forge_backend.services.scanner_intake import MAX_INTAKE_BYTES
    large_pdf = b"%PDF-1.4\n" + (b"x" * MAX_INTAKE_BYTES)
    with pytest.raises(ScannerIntakeError, match="input exceeds the byte limit"):
        unpack_inputs([("large.pdf", large_pdf)])
