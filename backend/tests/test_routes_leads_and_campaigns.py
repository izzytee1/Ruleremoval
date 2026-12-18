"""Lead, campaign, communication, and command routes against a real database."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from dbfixtures import utcnow
from forge_backend.core.database import as_utc
from forge_backend.models import (
    ActivityEvent,
    CallRecording,
    CallSession,
    CallTranscript,
    EmailOptOut,
    EmailTracking,
    Lead,
    LeadContactIdentity,
    LeadDocument,
    LeadSheet,
    MailFolder,
    MailMessage,
    Mailbox,
    PhoneClassification,
    SmsCampaign,
    SmsCampaignRecipient,
    SmsOptOut,
    SmsTemplate,
    User,
)
from test_routes_against_database import ADMIN, REP, owner, api  # noqa: F401  (fixture import)


def verified_mobile(number="+12125550100"):
    return PhoneClassification(phone_number=number, classification="mobile", confidence=100,
                               source="manual", verified_at=utcnow(), disconnected=False,
                               do_not_sms=False, do_not_engage=False)


def lead_with_phone(api, external_id="L-1", number="+12125550100", owner=None, status="new"):
    api.db.seed(
        Lead(id=f"id-{external_id}", external_id=external_id, company_name="Acme", contact_name="Jane Doe",
             status=status, owner_user_id=owner),
        LeadContactIdentity(id=f"pi-{external_id}", lead_id=f"id-{external_id}", kind="phone",
                            normalized_value=number, display_value=number),
        LeadContactIdentity(id=f"ei-{external_id}", lead_id=f"id-{external_id}", kind="email",
                            normalized_value=f"{external_id.lower()}@example.com", display_value=f"{external_id}@example.com"),
    )
    return f"id-{external_id}"


# --------------------------------------------------------------------------
# Lead registry
# --------------------------------------------------------------------------

def test_registry_sync_inserts_leads_identities_and_an_audit_event(api):
    response = api.client.post("/api/v1/leads/registry/sync", json={"leads": [{
        "external_id": "L-1", "company": "Acme LLC", "name": "Jane Doe", "status": "Engaged",
        "phones": ["(212) 555-0100"], "emails": ["Jane@Example.com"], "owner": "Rep One",
        "approval": "$50,000", "revenue": "$400,000", "sheet": "Sheet A", "notes": "call back",
    }]})
    assert response.status_code == 200
    lead = response.json()["leads"][0]
    assert lead["external_id"] == "L-1" and lead["status"] == "engaging"
    assert lead["phones"] == ["(212) 555-0100"]
    assert lead["emails"] == [{"id": lead["emails"][0]["id"], "value": "Jane@Example.com", "invalid": False, "invalid_reason": None}]
    assert lead["owner"] == "Rep One"

    stored = api.scalar(select(Lead).where(Lead.external_id == "L-1"))
    assert stored.owner_user_id == REP and stored.attempted is True and stored.revision == 2
    identities = api.all(select(LeadContactIdentity))
    assert {row.normalized_value for row in identities} == {"+12125550100", "jane@example.com"}
    assert api.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "lead_registry_synced")) is not None


def test_registry_sync_encrypts_ssn_ein_dob_and_bank_account_at_rest(api):
    response = api.client.post("/api/v1/leads/registry/sync", json={"leads": [{
        "external_id": "L-1", "company": "Acme LLC", "ssn": "078-05-1120", "ein": "11-2234419",
        "dob": "March 14, 1984", "bank_account": "4482014419",
    }]})
    assert response.status_code == 200
    lead = response.json()["leads"][0]
    # Routine lead payloads never decrypt high-risk PII.
    assert lead["ssn"] == ""
    assert lead["ein"] == ""
    assert lead["dob"] == ""
    assert lead["bank_account"] == ""
    assert lead["sensitive_available"] is True

    # But what's actually stored is not the plaintext.
    stored = api.scalar(select(Lead).where(Lead.external_id == "L-1"))
    assert stored.ssn != "078-05-1120" and "078-05-1120" not in stored.ssn
    assert stored.ein != "11-2234419" and "11-2234419" not in stored.ein
    assert stored.date_of_birth != "March 14, 1984"
    assert stored.bank_account != "4482014419" and "4482014419" not in stored.bank_account


def test_registry_sync_updates_an_existing_lead_and_bumps_the_revision(api):
    api.client.post("/api/v1/leads/registry/sync", json={"leads": [{"external_id": "L-1", "company": "First"}]})
    api.client.post("/api/v1/leads/registry/sync", json={"leads": [{"external_id": "L-1", "company": "Second"}]})

    rows = api.all(select(Lead))
    assert len(rows) == 1
    assert rows[0].company_name == "Second" and rows[0].revision == 3


def test_registry_sync_skips_records_without_an_external_id(api):
    response = api.client.post("/api/v1/leads/registry/sync", json={"leads": [{"company": "No id"}, {"external_id": "  "}]})
    assert response.status_code == 200 and response.json()["leads"] == []
    assert api.count(Lead) == 0


def test_registry_sync_parses_a_followup_timestamp_and_clears_a_blank_one(api):
    api.client.post("/api/v1/leads/registry/sync", json={"leads": [{"external_id": "L-1", "followup": "2026-10-01T09:00:00Z"}]})
    # SQLite has no timezone type, so the stored value reads back naive-UTC.
    assert as_utc(api.scalar(select(Lead)).followup_at) == datetime(2026, 10, 1, 9, tzinfo=timezone.utc)

    api.client.post("/api/v1/leads/registry/sync", json={"leads": [{"external_id": "L-1", "followup": "not-a-date"}]})
    assert api.scalar(select(Lead)).followup_at is None


def test_registry_sync_never_moves_a_phone_between_leads(api):
    api.client.post("/api/v1/leads/registry/sync", json={"leads": [{"external_id": "L-1", "phones": ["2125550100"]}]})
    api.client.post("/api/v1/leads/registry/sync", json={"leads": [{"external_id": "L-2", "phones": ["2125550100"]}]})

    identity = api.scalar(select(LeadContactIdentity).where(LeadContactIdentity.normalized_value == "+12125550100"))
    first = api.scalar(select(Lead).where(Lead.external_id == "L-1"))
    assert identity.lead_id == first.id
    assert api.count(LeadContactIdentity) == 1


def test_syncing_an_unsubscribed_lead_cancels_its_pending_campaign_recipients(api):
    lead_id = lead_with_phone(api)
    api.db.seed(
        SmsTemplate(id="tpl", name="T", body="Hi", active=True),
        SmsCampaign(id="camp", name="C", owner_user_id=owner, template_id="tpl", state="running"),
        SmsCampaignRecipient(id="r1", campaign_id="camp", lead_id=lead_id, phone_number="+12125550100",
                             rendered_message="Hi", status="pending"),
    )
    api.client.post("/api/v1/leads/registry/sync", json={"leads": [{"external_id": "L-1", "unsubscribed": True}]})

    recipient = api.scalar(select(SmsCampaignRecipient))
    assert recipient.status == "skipped"
    assert recipient.failure_reason == "Lead is unsubscribed or Ignore"


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_rep_syncs_shared_rep_lead_without_reassigning(api):
    lead_with_phone(api, "L-1", owner=ADMIN)
    assert api.client.post("/api/v1/leads/registry/sync", json={"leads": [{"external_id": "L-1", "company": "Updated"}]}).status_code == 200
    row = api.scalar(select(Lead))
    assert row.company_name == "Updated" and row.owner_user_id == ADMIN


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_a_rep_sync_claims_ownership_of_new_leads(api):
    api.client.post("/api/v1/leads/registry/sync", json={"leads": [{"external_id": "L-9", "owner": "owner"}]})
    assert api.scalar(select(Lead)).owner_user_id == REP


def test_listing_leads_hydrates_identities_and_filters_by_sheet(api):
    lead_with_phone(api, "L-1")
    api.db.seed(Lead(id="id-L-2", external_id="L-2", sheet_name="Other"))

    everything = api.client.get("/api/v1/leads").json()["leads"]
    assert {row["external_id"] for row in everything} == {"L-1", "L-2"}
    assert sorted(next(row for row in everything if row["external_id"] == "L-1")["phones"]) == ["+12125550100"]

    filtered = api.client.get("/api/v1/leads?sheet=Other").json()["leads"]
    assert [row["external_id"] for row in filtered] == ["L-2"]


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_rep_browses_other_rep_leads(api):
    lead_with_phone(api, "MINE", owner=REP)
    lead_with_phone(api, "THEIRS", "+12125550111", owner=ADMIN)
    rows = api.client.get("/api/v1/leads").json()["leads"]
    assert {row["external_id"] for row in rows} == {"MINE", "THEIRS"}


def test_registry_state_returns_only_the_requested_leads(api):
    lead_with_phone(api, "L-1")
    api.db.seed(Lead(id="id-L-2", external_id="L-2"))

    assert api.client.post("/api/v1/leads/registry/state", json={"external_ids": []}).json() == {"leads": []}
    assert api.client.post("/api/v1/leads/registry/state", json={"external_ids": ["   "]}).json() == {"leads": []}
    rows = api.client.post("/api/v1/leads/registry/state", json={"external_ids": ["L-2", "missing"]}).json()["leads"]
    assert [row["external_id"] for row in rows] == ["L-2"]


# --------------------------------------------------------------------------
# Lead sheets
# --------------------------------------------------------------------------

def test_sheet_sync_creates_deduplicates_and_archives(api):
    api.client.post("/api/v1/lead-sheets/sync", json={"names": [" Sheet A ", "Sheet A", "Sheet B"]})
    assert [row["name"] for row in api.client.get("/api/v1/lead-sheets").json()["sheets"]] == ["Sheet A", "Sheet B"]

    api.client.post("/api/v1/lead-sheets/sync", json={"names": ["Sheet A"]})
    assert [row["name"] for row in api.client.get("/api/v1/lead-sheets").json()["sheets"]] == ["Sheet A"]
    assert api.scalar(select(LeadSheet).where(LeadSheet.name == "Sheet B")).archived is True


def test_sheet_sync_restores_a_previously_archived_sheet(api):
    api.db.seed(LeadSheet(id="s1", name="Sheet A", archived=True))
    api.client.post("/api/v1/lead-sheets/sync", json={"names": ["Sheet A"]})
    assert api.scalar(select(LeadSheet).where(LeadSheet.name == "Sheet A")).archived is False


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_a_rep_can_archive_shared_sheets(api):
    api.db.seed(LeadSheet(id="s1", name="Sheet A", archived=False))
    api.client.post("/api/v1/lead-sheets/sync", json={"names": ["Sheet B"]})
    assert api.scalar(select(LeadSheet).where(LeadSheet.name == "Sheet A")).archived is True


# --------------------------------------------------------------------------
# Lead status, attempts, assignment
# --------------------------------------------------------------------------

def test_status_change_persists_and_records_an_event(api):
    lead_with_phone(api)
    response = api.client.post("/api/v1/leads/L-1/status", json={"status": "Engaged"})
    assert response.status_code == 200 and response.json()["status"] == "engaging"

    stored = api.scalar(select(Lead))
    assert stored.status == "engaging" and stored.attempted is True
    assert api.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "lead_status_changed")).lead_id == "L-1"


def test_setting_a_lead_to_ignore_suppresses_its_pending_campaign_recipients(api):
    lead_id = lead_with_phone(api)
    api.db.seed(
        SmsTemplate(id="tpl", name="T", body="Hi", active=True),
        SmsCampaign(id="camp", name="C", owner_user_id=owner, template_id="tpl", state="running"),
        SmsCampaignRecipient(id="r1", campaign_id="camp", lead_id=lead_id, phone_number="+12125550100",
                             rendered_message="Hi", status="pending"),
    )
    api.client.post("/api/v1/leads/L-1/status", json={"status": "ignore"})

    assert api.scalar(select(Lead)).do_not_engage is True
    assert api.scalar(select(SmsCampaignRecipient)).status == "skipped"


def test_status_change_on_an_unknown_lead_is_a_not_found(api):
    assert api.client.post("/api/v1/leads/missing/status", json={"status": "new"}).status_code == 404


def test_an_outbound_attempt_advances_a_new_lead_to_attempted(api):
    lead_with_phone(api)
    response = api.client.post("/api/v1/leads/L-1/outbound-attempt", json={"channel": "SMS"})
    assert response.status_code == 200 and response.json()["status"] == "attempted"
    assert api.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "sms_attempted")) is not None


def test_an_outbound_attempt_on_an_ignored_lead_is_still_recorded(api):
    # User rule (2026-09-21): lead status never blocks contact.
    lead_with_phone(api, status="ignore")
    response = api.client.post("/api/v1/leads/L-1/outbound-attempt", json={"channel": "call"})
    assert response.status_code == 200


def test_an_unknown_channel_is_rejected(api):
    lead_with_phone(api)
    assert api.client.post("/api/v1/leads/L-1/outbound-attempt", json={"channel": "carrier-pigeon"}).status_code == 422


@pytest.mark.parametrize("mode,expected", [("unassign", None), ("take-back", owner)])
def test_bulk_assignment_modes_that_need_no_names(api, mode, expected):
    lead_with_phone(api, "L-1", owner=REP)
    response = api.client.post("/api/v1/leads/assign", json={"external_ids": ["L-1"], "mode": mode})
    assert response.status_code == 200 and response.json() == {"updated": 1, "mode": mode}
    assert api.scalar(select(Lead)).owner_user_id == expected


def test_direct_assignment_uses_the_named_representative(api):
    lead_with_phone(api, "L-1")
    response = api.client.post("/api/v1/leads/assign", json={
        "external_ids": ["L-1"], "mode": "direct", "assignee_name": "Rep One"})
    assert response.status_code == 200
    assert api.scalar(select(Lead)).owner_user_id == REP


def test_round_robin_assignment_alternates_between_representatives(api):
    lead_with_phone(api, "L-1", "+12125550101")
    lead_with_phone(api, "L-2", "+12125550102")
    response = api.client.post("/api/v1/leads/assign", json={
        "external_ids": ["L-1", "L-2"], "mode": "round-robin", "round_robin_names": ["Rep One", "Admin"]})
    assert response.status_code == 200

    owners = {row.external_id: row.owner_user_id for row in api.all(select(Lead))}
    assert owners == {"L-1": REP, "L-2": ADMIN}


def test_assignment_fails_when_a_lead_is_not_synchronized(api):
    assert api.client.post("/api/v1/leads/assign", json={"external_ids": ["missing"], "mode": "unassign"}).status_code == 409


def test_assignment_fails_for_an_unknown_representative(api):
    lead_with_phone(api)
    response = api.client.post("/api/v1/leads/assign", json={
        "external_ids": ["L-1"], "mode": "direct", "assignee_name": "Nobody"})
    assert response.status_code == 422 and "does not uniquely match a member of this organization" in response.json()["detail"]


def test_round_robin_without_names_is_refused(api):
    lead_with_phone(api)
    assert api.client.post("/api/v1/leads/assign", json={"external_ids": ["L-1"], "mode": "round-robin"}).status_code == 422


@pytest.mark.parametrize("api", ["admin"], indirect=True)
def test_rep_assignment_requires_revision_and_allows_shared_lead(api):
    lead_with_phone(api, owner=REP)
    payload = {"external_ids": ["L-1"], "mode": "unassign"}
    row = api.scalar(select(Lead))
    assert api.client.post("/api/v1/leads/assign", json={**payload, "expected_revisions": {"L-1": row.revision + 1}}).status_code == 409
    assert api.client.post("/api/v1/leads/assign", json={**payload, "expected_revisions": {"L-1": row.revision}}).status_code == 200
    assert api.scalar(select(Lead)).owner_user_id is None


# --------------------------------------------------------------------------
# Lead documents
# --------------------------------------------------------------------------

PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n%%EOF\n"


def test_uploading_a_document_stores_it_and_streams_it_back(api):
    lead_with_phone(api)
    response = api.client.post("/api/v1/leads/L-1/documents?category=statement&statement_month=2026-08",
                               files={"file": ("aug.pdf", PDF, "application/pdf")})
    assert response.status_code == 200
    body = response.json()
    assert body["duplicate"] is False
    document = body["document"]
    assert document["category"] == "statement" and document["statement_month"] == "2026-08"
    assert document["size_bytes"] == len(PDF) and len(document["sha256"]) == 64

    stored = api.scalar(select(LeadDocument))
    assert stored.sha256 == document["sha256"] and stored.storage_backend == "local"
    assert api.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "document_uploaded")) is not None

    content = api.client.get(document["content_path"])
    assert content.status_code == 200 and content.content == PDF


@pytest.mark.parametrize("filename,mime,content", [
    ("statement.pdf", "application/pdf", b"<html><script>alert(1)</script></html>"),
    ("photo.png", "image/png", b"<html><script>alert(1)</script></html>"),
    ("photo.jpg", "image/jpeg", b"<html><script>alert(1)</script></html>"),
])
def test_document_upload_rejects_spoofed_file_types(api, filename, mime, content):
    lead_with_phone(api)
    response = api.client.post("/api/v1/leads/L-1/documents", files={"file": (filename, content, mime)})
    assert response.status_code == 422
    assert api.count(LeadDocument) == 0


def test_uploading_thesame_file_twice_returns_the_original_without_a_second_row(api):
    lead_with_phone(api)
    first = api.client.post("/api/v1/leads/L-1/documents", files={"file": ("a.pdf", PDF, "application/pdf")}).json()
    second = api.client.post("/api/v1/leads/L-1/documents", files={"file": ("b.pdf", PDF, "application/pdf")}).json()

    assert second["duplicate"] is True
    assert second["document"]["id"] == first["document"]["id"]
    assert api.count(LeadDocument) == 1


def test_uploading_to_an_unknown_lead_is_a_not_found(api):
    response = api.client.post("/api/v1/leads/missing/documents", files={"file": ("a.pdf", PDF, "application/pdf")})
    assert response.status_code == 404


def test_an_invalid_document_category_is_refused(api):
    lead_with_phone(api)
    response = api.client.post("/api/v1/leads/L-1/documents?category=secret", files={"file": ("a.pdf", PDF, "application/pdf")})
    assert response.status_code == 422
    assert api.count(LeadDocument) == 0


def test_a_disallowed_content_type_is_refused_even_if_the_uploader_claims_it(api):
    lead_with_phone(api)
    response = api.client.post("/api/v1/leads/L-1/documents", files={"file": ("a.html", b"<script>alert(1)</script>", "text/html")})
    assert response.status_code == 422
    assert "Unsupported file type" in response.json()["detail"]
    assert api.count(LeadDocument) == 0


def test_a_png_screenshot_upload_is_accepted(api):
    # The PC screenshot tool and the phone Shortcut both upload PNGs here.
    lead_with_phone(api)
    response = api.client.post("/api/v1/leads/L-1/documents", files={"file": ("shot.png", b"\x89PNG\r\n\x1a\n" + b"0" * 20, "image/png")})
    assert response.status_code == 200
    assert response.json()["document"]["mime_type"] == "image/png"


def test_listing_documents_omits_deleted_ones(api):
    lead_with_phone(api)
    document = api.client.post("/api/v1/leads/L-1/documents", files={"file": ("a.pdf", PDF, "application/pdf")}).json()["document"]
    assert len(api.client.get("/api/v1/leads/L-1/documents").json()["documents"]) == 1

    assert api.client.delete(f"/api/v1/documents/{document['id']}").json() == {"deleted": True}
    assert api.client.get("/api/v1/leads/L-1/documents").json()["documents"] == []
    assert api.scalar(select(LeadDocument)).deleted_at is not None
    assert api.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "document_deleted")) is not None


def test_a_deleted_document_can_no_longer_be_streamed_or_deleted_again(api):
    lead_with_phone(api)
    document = api.client.post("/api/v1/leads/L-1/documents", files={"file": ("a.pdf", PDF, "application/pdf")}).json()["document"]
    api.client.delete(f"/api/v1/documents/{document['id']}")

    assert api.client.get(document["content_path"]).status_code == 404
    assert api.client.delete(f"/api/v1/documents/{document['id']}").status_code == 404


def test_streaming_a_document_supports_range_requests(api):
    lead_with_phone(api)
    document = api.client.post("/api/v1/leads/L-1/documents", files={"file": ("a.pdf", PDF, "application/pdf")}).json()["document"]

    ranged = api.client.get(document["content_path"], headers={"Range": "bytes=0-7"})
    assert ranged.status_code == 206
    assert ranged.content == PDF[:8]
    assert ranged.headers["Content-Range"] == f"bytes 0-7/{len(PDF)}"
    assert ranged.headers["Cache-Control"] == "private, max-age=300"


def test_streaming_a_missing_document_is_a_not_found(api):
    assert api.client.get("/api/v1/documents/nope/content").status_code == 404


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_a_rep_cannot_stream_another_reps_document(api):
    lead_with_phone(api, "L-1", owner=ADMIN)
    api.db.seed(LeadDocument(id="doc", lead_id="id-L-1", uploaded_by_user_id=ADMIN, object_key="leads/x/doc/a.pdf",
                             original_name="a.pdf", display_name="a.pdf", sha256="a" * 64, size_bytes=1))
    assert api.client.get("/api/v1/documents/doc/content").status_code == 404


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_rep_can_write_documents_for_shared_lead(api):
    lead_with_phone(api, "L-1", owner=ADMIN)
    response = api.client.post("/api/v1/leads/L-1/documents", files={"file": ("a.pdf", PDF, "application/pdf")})
    assert response.status_code == 200
    document = response.json()["document"]
    assert api.client.delete("/api/v1/documents/" + document["id"]).status_code == 200
    assert api.client.delete("/api/v1/documents/anything").status_code == 404


# --------------------------------------------------------------------------
# Phone classification
# --------------------------------------------------------------------------

def test_a_phone_classification_is_created_then_updated_in_place(api):
    first = api.client.put("/api/v1/phones/classification", json={
        "phone_number": "+12125550100", "classification": "mobile", "confidence": 95})
    assert first.status_code == 200 and first.json()["classification"] == "mobile"

    api.client.put("/api/v1/phones/classification", json={
        "phone_number": "+12125550100", "classification": "landline", "do_not_sms": True})

    rows = api.all(select(PhoneClassification))
    assert len(rows) == 1
    assert rows[0].classification == "landline" and rows[0].do_not_sms is True and rows[0].confidence == 100


@pytest.mark.parametrize("payload", [
    {"phone_number": "12345", "classification": "mobile"},                         # too short
    {"phone_number": "+12125550100", "classification": "cellular"},                # unknown class
    {"phone_number": "+12125550100", "classification": "mobile", "confidence": 101},
])
def test_invalid_phone_classifications_are_rejected(api, payload):
    assert api.client.put("/api/v1/phones/classification", json=payload).status_code == 422


def test_phone_classifications_are_listed_newest_verification_first(api):
    api.db.seed(
        PhoneClassification(phone_number="+12125550100", classification="mobile", verified_at=utcnow() - timedelta(days=1)),
        PhoneClassification(phone_number="+12125550111", classification="landline", verified_at=utcnow()),
    )
    rows = api.client.get("/api/v1/command/phone-classifications").json()
    assert [row["phone_number"] for row in rows] == ["+12125550111", "+12125550100"]


# --------------------------------------------------------------------------
# Campaigns
# --------------------------------------------------------------------------

def campaign_setup(api, state="draft", routing="least_used", device=None):
    api.db.seed(SmsTemplate(id="tpl", name="Intro", body="Hi {{name}} at {{company}}", active=True))
    api.db.seed(SmsCampaign(id="camp", name="Autumn", owner_user_id=owner, template_id="tpl", state=state,
                            routing_mode=routing, fixed_device_id=device,
                            min_delay_seconds=1, max_delay_seconds=1, timezone="UTC"))
    return "camp"


def test_campaign_draft_can_be_edited_without_changing_audience(api):
    campaign_setup(api)
    response = api.client.patch("/api/v1/sms/campaigns/camp", json={"name": " Winter ", "min_delay_seconds": 20, "max_delay_seconds": 30, "start_at": "2026-12-01T09:00:00Z"})
    assert response.status_code == 200
    row = api.scalar(select(SmsCampaign))
    assert row.name == "Winter" and row.min_delay_seconds == 20 and row.max_delay_seconds == 30
    assert api.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "campaign_edited")) is not None
    assert api.client.patch("/api/v1/sms/campaigns/camp", json={"max_delay_seconds": 1}).status_code == 422


def test_campaign_creation_keeps_scheduled_start(api):
    api.db.seed(SmsTemplate(id="tpl", name="Intro", body="Hi", active=True))
    response = api.client.post("/api/v1/sms/campaigns", json={"name": "Scheduled", "owner_user_id": owner, "template_id": "tpl", "start_at": "2026-12-01T09:00:00Z"})
    assert response.status_code == 200
    assert api.scalar(select(SmsCampaign)).start_at.isoformat().startswith("2026-12-01T09:00:00")


def test_campaign_duplicate_rechecks_opt_outs_and_starts_as_draft(api):
    campaign_setup(api)
    lead_with_phone(api)
    api.db.seed(verified_mobile(), SmsCampaignRecipient(id="recipient", campaign_id="camp", lead_id="id-L-1", phone_number="+12125550100", rendered_message="old body"))
    response = api.client.post("/api/v1/sms/campaigns/camp/duplicate")
    assert response.status_code == 200 and response.json()["recipients_copied"] == 1
    copied = api.scalar(select(SmsCampaignRecipient).where(SmsCampaignRecipient.campaign_id == response.json()["id"]))
    assert copied.rendered_message == "Hi Jane at Acme" and copied.status == "pending"
    api.db.seed(SmsOptOut(phone_number="+12125550100", source="inbound_reply"))
    blocked = api.client.post("/api/v1/sms/campaigns/camp/duplicate")
    assert blocked.status_code == 200 and blocked.json()["recipients_skipped"] == 1


def test_only_unsent_drafts_can_be_deleted(api):
    campaign_setup(api)
    api.db.seed(SmsCampaignRecipient(id="recipient", campaign_id="camp", lead_id="lead", phone_number="+12125550100", rendered_message="hello"))
    assert api.client.delete("/api/v1/sms/campaigns/camp").status_code == 204
    assert api.count(SmsCampaign) == api.count(SmsCampaignRecipient) == 0
    assert api.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "campaign_deleted")) is not None


def test_running_campaign_cannot_be_edited_or_deleted(api):
    campaign_setup(api, state="running")
    assert api.client.patch("/api/v1/sms/campaigns/camp", json={"name": "Changed"}).status_code == 409
    assert api.client.delete("/api/v1/sms/campaigns/camp").status_code == 409


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_rep_can_manage_shared_campaign_draft(api):
    campaign_setup(api)
    assert api.client.patch("/api/v1/sms/campaigns/camp", json={"name": "Changed"}).status_code == 200
    assert api.scalar(select(SmsCampaign)).name == "Changed"
    copied = api.client.post("/api/v1/sms/campaigns/camp/duplicate")
    assert copied.status_code == 200 and copied.json()["id"] != "camp"
    assert api.client.delete("/api/v1/sms/campaigns/camp").status_code == 204


def test_creating_a_campaign_preserves_selected_pacing_and_routing(api):
    api.db.seed(SmsTemplate(id="tpl", name="Intro", body="Hi", active=True))
    response = api.client.post("/api/v1/sms/campaigns", json={
        "name": " Autumn ", "owner_user_id": owner, "template_id": "tpl",
        "min_delay_seconds": 30, "max_delay_seconds": 90, "daily_limit_per_phone": 40,
        "routing_mode": "round_robin"})
    assert response.status_code == 200 and response.json()["state"] == "draft"

    stored = api.scalar(select(SmsCampaign))
    assert stored.name == "Autumn" and stored.min_delay_seconds == 30 and stored.max_delay_seconds == 90
    assert stored.routing_mode == "round_robin"
    assert not hasattr(stored, "max_retries")
    assert not hasattr(stored, "campaign_limit")


def test_owner_can_select_rep_whatsapp_sender(api):
    api.db.seed(SmsTemplate(id="tpl", name="Intro", body="Hello", active=True))
    response = api.client.post("/api/v1/sms/campaigns", json={
        "name": "Rep WA", "owner_user_id": owner, "sender_user_id": REP,
        "template_id": "tpl", "channel": "whatsapp"})
    assert response.status_code == 200
    row = api.scalar(select(SmsCampaign))
    assert row.owner_user_id == owner and row.sender_user_id == REP
    assert api.client.get("/api/v1/command/sms-campaigns").json()[0]["sender_user_id"] == REP


@pytest.mark.parametrize("api", ["admin"], indirect=True)
def test_non_owner_cannot_select_other_rep_sender(api):
    api.db.seed(SmsTemplate(id="tpl", name="Intro", body="Hello", active=True))
    response = api.client.post("/api/v1/sms/campaigns", json={
        "name": "Forbidden", "owner_user_id": ADMIN, "sender_user_id": REP,
        "template_id": "tpl", "channel": "whatsapp"})
    assert response.status_code == 403
    assert api.count(SmsCampaign) == 0


def test_only_active_templates_are_available_for_campaign_drafts(api):
    api.db.seed(SmsTemplate(id="active", name="Approved", body="Hello", active=True),
                SmsTemplate(id="inactive", name="Archived", body="Old", active=False))
    result = api.client.get("/api/v1/ui/campaigns/usable-templates")
    assert result.status_code == 200
    assert {item["id"] for item in result.json()} == {"active"}


def test_owner_whatsapp_campaign_sends_only_through_the_selected_rep(api, monkeypatch):
    from forge_backend.services import wa_engine
    from forge_backend.models import SendLog

    lead_id = lead_with_phone(api, "L-REP-WA", "+12125550199", owner=REP)
    api.db.seed(
        SmsTemplate(id="tpl", name="Intro", body="Hello {{name}}", active=True),
        SmsCampaign(id="camp", name="Rep channel", owner_user_id=owner, sender_user_id=REP,
                    template_id="tpl", channel="whatsapp", state="running",
                    min_delay_seconds=1, max_delay_seconds=1, timezone="UTC",
                    ),
        SmsCampaignRecipient(id="rec", campaign_id="camp", lead_id=lead_id,
                             phone_number="+12125550199", rendered_message="Hello Jane",
                             status="pending"),
    )
    routed = []

    async def engine(method, path, payload=None, query=None, authenticated=True, **routing):
        routed.append((method, path, payload, routing))
        if path == "/health":
            return {"ok": True, "connected": True}
        if path.startswith("/check/"):
            return {"exists": True}
        if path == "/send":
            return {"id": "wa-rep-001", "status": "sent"}
        raise AssertionError("Unexpected WhatsApp engine path " + path)

    monkeypatch.setattr(wa_engine, "wa_request", engine)
    response = api.client.post("/api/v1/sms/campaigns/camp/enqueue-next")
    assert response.status_code == 200, response.text
    assert response.json()["sent"] is False and response.json()["accepted"] is True
    assert response.json()["channel"] == "whatsapp"
    assert any(method == "POST" and path == "/send" and payload["to"] == "+12125550199"
               and routing["user_id"] == REP and routing["connection_id"] is None
               for method, path, payload, routing in routed)
    assert all(routing.get("user_id") == REP for _, _, _, routing in routed)
    saved = api.scalar(select(SmsCampaignRecipient))
    assert saved.status == "accepted" and saved.sent_at is None and saved.device_id == "wa:" + REP
    assert api.scalar(select(SendLog)) is None


def test_owner_sms_campaign_uses_only_selected_rep_phone(api, monkeypatch):
    from forge_backend.services import campaign_engine
    from forge_backend.models import SendLog

    lead_id = lead_with_phone(api, "L-REP-SMS", "+12125550198", owner=REP)
    api.db.seed(
        SmsTemplate(id="tpl", name="Intro", body="Hello", active=True),
        SmsCampaign(id="camp", name="Rep SMS", owner_user_id=owner, sender_user_id=REP,
                    template_id="tpl", channel="sms", state="running",
                    min_delay_seconds=1, max_delay_seconds=1, timezone="UTC",
                    ),
        SmsCampaignRecipient(id="rec", campaign_id="camp", lead_id=lead_id,
                             phone_number="+12125550198", rendered_message="Hello", status="pending"),
    )
    calls = []

    async def devices(refresh=False):
        return [{"id": "rep-device", "name": "Rep phone", "connected": True,
                 "selected": True, "send_count": 0, "owner_user_id": REP},
                {"id": "owner-device", "name": "owner phone", "connected": True,
                 "selected": False, "send_count": 0, "owner_user_id": owner}]

    async def send(method, path, payload=None, query=None, authenticated=True, **route):
        calls.append((method, path, payload, route))
        return {"ok": True, "deviceId": "rep-device", "acceptedByPhone": True}

    monkeypatch.setattr(campaign_engine, "get_phone_devices", devices)
    monkeypatch.setattr(campaign_engine, "phone_request", send)
    response = api.client.post("/api/v1/sms/campaigns/camp/enqueue-next")
    assert response.status_code == 200, response.text
    assert response.json()["sent"] is False and response.json()["accepted_by_phone"] is True
    assert response.json()["device_id"] == "rep-device"
    assert calls == [("POST", "/send-sms", {"phone": "+12125550198",
                     "message": "Hello", "deviceMode": "device:rep-device"},
                     {"user_id": REP, "connection_id": None})]
    assert api.scalar(select(SendLog)) is None
    event = api.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "sms_accepted_by_phone"))
    assert event.actor_user_id == owner and event.metadata_json["bridge_user_id"] == REP


def test_delegated_campaign_waits_for_selected_sender_on_unassigned_shared_lead(api, monkeypatch):
    from forge_backend.services import campaign_engine
    lead_id = lead_with_phone(api, "L-UNASSIGNED", "+12125550196")
    api.db.seed(
        SmsTemplate(id="tpl", name="Intro", body="Hello", active=True),
        SmsCampaign(id="camp", name="Delegated", owner_user_id=owner, sender_user_id=REP,
                    template_id="tpl", channel="sms", state="running", min_delay_seconds=1,
                    max_delay_seconds=1, timezone="UTC"),
        SmsCampaignRecipient(id="rec", campaign_id="camp", lead_id=lead_id,
                             phone_number="+12125550196", rendered_message="Hello", status="pending"),
    )
    called = []
    async def send(method, path, *args, **kwargs):
        if path == "/devices":
            return {"ok": True, "devices": [{"id": "dev-1", "bluetoothConnectionStatus": "Connected"}]}
        called.append(path)
        raise AssertionError("Provider dispatch should not occur")
    monkeypatch.setattr(campaign_engine, "phone_request", send)
    response = api.client.post("/api/v1/sms/campaigns/camp/enqueue-next")
    assert response.status_code == 200
    assert response.json()["reason"] == "no_eligible_connected_device"
    assert not called
    assert api.scalar(select(SmsCampaignRecipient)).status == "pending"


def test_offline_rep_whatsapp_campaign_never_uses_owner_bridge(api, monkeypatch):
    from forge_backend.services import wa_engine

    lead_id = lead_with_phone(api, "L-OFFLINE-WA", "+12125550197", owner=REP)
    api.db.seed(
        SmsTemplate(id="tpl", name="Intro", body="Hello", active=True),
        SmsCampaign(id="camp", name="Rep offline", owner_user_id=owner, sender_user_id=REP,
                    template_id="tpl", channel="whatsapp", state="running",
                    min_delay_seconds=1, max_delay_seconds=1, timezone="UTC",
                    ),
        SmsCampaignRecipient(id="rec", campaign_id="camp", lead_id=lead_id,
                             phone_number="+12125550197", rendered_message="Hello", status="pending"),
    )
    calls = []

    async def engine(method, path, payload=None, query=None, authenticated=True, **route):
        calls.append((path, route))
        assert path == "/health"
        return {"ok": True, "connected": False}

    monkeypatch.setattr(wa_engine, "wa_request", engine)
    response = api.client.post("/api/v1/sms/campaigns/camp/enqueue-next")
    assert response.status_code == 200, response.text
    assert response.json()["reason"] == "whatsapp_not_connected"
    assert calls == [("/health", {"user_id": REP, "connection_id": None})]
    saved = api.scalar(select(SmsCampaignRecipient))
    assert saved.status == "pending" and saved.attempt_count == 0






def test_campaign_sender_and_owner_cannot_be_outside_the_organization(api):
    api.db.seed(
        User(id="outside", username="external", email="external@example.test",
             display_name="External", role="rep", active=True),
        SmsTemplate(id="tpl", name="Intro", body="Hi", active=True),
    )
    base = {"name": "No cross-org access", "template_id": "tpl", "channel": "whatsapp"}
    foreign_owner = api.client.post("/api/v1/sms/campaigns", json={
        **base, "owner_user_id": "outside",
    })
    foreign_sender = api.client.post("/api/v1/sms/campaigns", json={
        **base, "owner_user_id": owner, "sender_user_id": "outside",
    })
    assert foreign_owner.status_code in {403, 404}
    assert foreign_sender.status_code in {403, 404}
    assert api.count(SmsCampaign) == 0


def test_creating_a_campaign_with_an_inverted_delay_range_is_refused(api):
    api.db.seed(SmsTemplate(id="tpl", name="Intro", body="Hi", active=True))
    response = api.client.post("/api/v1/sms/campaigns", json={
        "name": "X", "owner_user_id": owner, "template_id": "tpl", "min_delay_seconds": 120, "max_delay_seconds": 60})
    assert response.status_code == 422


def test_creating_a_campaign_with_an_inactive_template_is_refused(api):
    api.db.seed(SmsTemplate(id="tpl", name="Intro", body="Hi", active=False))
    response = api.client.post("/api/v1/sms/campaigns", json={"name": "X", "owner_user_id": owner, "template_id": "tpl"})
    assert response.status_code == 422
    assert api.count(SmsCampaign) == 0


def test_fixed_routing_requires_a_connected_phone(api):
    api.db.seed(SmsTemplate(id="tpl", name="Intro", body="Hi", active=True))
    base = {"name": "X", "owner_user_id": owner, "template_id": "tpl", "routing_mode": "fixed"}

    assert api.client.post("/api/v1/sms/campaigns", json=base).status_code == 422
    assert api.client.post("/api/v1/sms/campaigns", json={**base, "fixed_device_id": "dev-2"}).status_code == 422
    assert api.client.post("/api/v1/sms/campaigns", json={**base, "fixed_device_id": "dev-1"}).status_code == 200


@pytest.mark.parametrize("api", ["admin"], indirect=True)
def test_campaign_creator_is_authenticated_rep_even_with_legacy_owner_field(api):
    api.db.seed(SmsTemplate(id="tpl", name="Intro", body="Hi", active=True))
    assert api.client.post("/api/v1/sms/campaigns", json={"name": "X", "owner_user_id": owner, "template_id": "tpl"}).status_code == 200
    assert api.scalar(select(SmsCampaign)).owner_user_id == ADMIN


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_rep_creates_campaign_with_shared_sms_sender(api):
    api.db.seed(SmsTemplate(id="tpl", name="Intro", body="Hi", active=True))
    response = api.client.post("/api/v1/sms/campaigns", json={"name": "X", "owner_user_id": REP, "sender_user_id": ADMIN, "template_id": "tpl"})
    assert response.status_code == 200
    row = api.scalar(select(SmsCampaign))
    assert row.owner_user_id == REP and row.sender_user_id == ADMIN
    assert api.client.patch("/api/v1/sms/campaigns/" + row.id, json={"sender_user_id": owner}).status_code == 200
    assert api.scalar(select(SmsCampaign)).sender_user_id == owner


def test_bulk_recipients_accept_any_number_on_the_lead(api):
    # User rule (2026-09-21): no verified-mobile screening; only a missing lead is rejected.
    campaign = campaign_setup(api)
    lead_with_phone(api, "L-1", "+12125550100")
    lead_with_phone(api, "L-2", "+12125550111")
    lead_with_phone(api, "L-3", "+12125550122")
    api.db.seed(verified_mobile("+12125550100"),
                PhoneClassification(phone_number="+12125550111", classification="landline", verified_at=utcnow()))

    response = api.client.post(f"/api/v1/sms/campaigns/{campaign}/recipients/bulk", json={"recipients": [
        {"lead_id": "id-L-1", "phone_number": "+12125550100"},
        {"lead_id": "id-L-2", "phone_number": "+12125550111"},
        {"lead_id": "id-L-3", "phone_number": "+12125550122"},
        {"lead_id": "missing", "phone_number": "+12125550133"},
    ]})
    assert response.status_code == 200
    body = response.json()
    assert body["accepted"] == 3
    reasons = {item["lead_id"]: item["reason"] for item in body["rejected"]}
    assert reasons == {"missing": "Lead not found"}

    recipients = {row.phone_number: row for row in api.all(select(SmsCampaignRecipient))}
    assert recipients["+12125550100"].rendered_message == "Hi Jane at Acme"
    assert recipients["+12125550100"].mobile_classification == "mobile"
    assert recipients["+12125550111"].mobile_classification == "landline"
    assert recipients["+12125550122"].mobile_classification == "unverified"


def test_independent_jobs_allowed_but_unattached_number_rejected(api):
    campaign = campaign_setup(api)
    lead_with_phone(api, "L-1", "+12125550100")
    api.db.seed(verified_mobile("+12125550100"))

    api.client.post(f"/api/v1/sms/campaigns/{campaign}/recipients/bulk",
                    json={"recipients": [{"lead_id": "id-L-1", "phone_number": "+12125550100"}]})
    again = api.client.post(f"/api/v1/sms/campaigns/{campaign}/recipients/bulk",
                            json={"recipients": [{"lead_id": "id-L-1", "phone_number": "2125550100"}]}).json()
    assert again["accepted"] == 1 and again["rejected"] == []
    assert len({row.id for row in api.all(select(SmsCampaignRecipient))}) == 2

    unattached = api.client.post(f"/api/v1/sms/campaigns/{campaign}/recipients/bulk",
                                 json={"recipients": [{"lead_id": "id-L-1", "phone_number": "+12125559999"}]}).json()
    assert unattached["rejected"][0]["reason"] == "Phone number is not attached to this lead"


def test_an_opted_out_number_is_rejected(api):
    # Explicit opt-outs must be checked at intake and again at dispatch.
    campaign = campaign_setup(api)
    lead_with_phone(api, "L-1", "+12125550100")
    api.db.seed(verified_mobile("+12125550100"), SmsOptOut(phone_number="+12125550100", source="inbound_reply"))

    body = api.client.post(f"/api/v1/sms/campaigns/{campaign}/recipients/bulk",
                           json={"recipients": [{"lead_id": "id-L-1", "phone_number": "+12125550100"}]}).json()
    assert body["accepted"] == 0
    assert "opted out" in body["rejected"][0]["reason"]


def test_campaign_accepts_multiple_eligible_recipients_without_legacy_cap(api):
    api.db.seed(SmsTemplate(id="tpl", name="Intro", body="Hi", active=True))
    api.db.seed(SmsCampaign(id="camp", name="Small", owner_user_id=owner, template_id="tpl", state="draft"))
    for index, number in enumerate(["+12125550100", "+12125550111"], start=1):
        lead_with_phone(api, f"L-{index}", number)
        api.db.seed(verified_mobile(number))

    body = api.client.post("/api/v1/sms/campaigns/camp/recipients/bulk", json={"recipients": [
        {"lead_id": "id-L-1", "phone_number": "+12125550100"},
        {"lead_id": "id-L-2", "phone_number": "+12125550111"},
    ]}).json()
    assert body["accepted"] == 2
    assert body["rejected"] == []


def test_recipients_can_only_be_added_while_a_campaign_is_a_draft(api):
    campaign = campaign_setup(api, state="running")
    response = api.client.post(f"/api/v1/sms/campaigns/{campaign}/recipients/bulk",
                               json={"recipients": [{"lead_id": "x", "phone_number": "+12125550100"}]})
    assert response.status_code == 409


def test_adding_recipients_to_an_unknown_campaign_is_a_not_found(api):
    response = api.client.post("/api/v1/sms/campaigns/missing/recipients/bulk",
                               json={"recipients": [{"lead_id": "x", "phone_number": "+12125550100"}]})
    assert response.status_code == 404


def test_a_campaign_cannot_start_without_recipients(api):
    campaign = campaign_setup(api)
    response = api.client.post(f"/api/v1/sms/campaigns/{campaign}/state", json={"action": "start"})
    assert response.status_code == 409 and "at least one recipient" in response.json()["detail"]


def test_the_campaign_state_machine_walks_start_pause_resume_stop(api):
    campaign = campaign_setup(api)
    lead_with_phone(api, "L-1", "+12125550100")
    api.db.seed(verified_mobile("+12125550100"))
    api.client.post(f"/api/v1/sms/campaigns/{campaign}/recipients/bulk",
                    json={"recipients": [{"lead_id": "id-L-1", "phone_number": "+12125550100"}]})

    review = api.client.get(f"/api/v1/sms/campaigns/{campaign}/audience-review")
    assert review.status_code == 200
    for action, expected in [("start", "running"), ("pause", "paused"), ("resume", "running"), ("stop", "stopped")]:
        response = api.client.post(f"/api/v1/sms/campaigns/{campaign}/state", json={"action": action})
        assert response.status_code == 200, (action, response.text)
        assert response.json()["state"] == expected

    stored = api.scalar(select(SmsCampaign))
    assert stored.stopped_at is not None
    assert api.scalar(select(SmsCampaignRecipient)).status == "cancelled"
    assert {row.event_type for row in api.all(select(ActivityEvent))} >= {"campaign_start", "campaign_stop"}


@pytest.mark.parametrize("action", ["pause", "resume"])
def test_an_illegal_state_transition_is_refused(api, action):
    campaign = campaign_setup(api, state="draft")
    response = api.client.post(f"/api/v1/sms/campaigns/{campaign}/state", json={"action": action})
    assert response.status_code == 409


def test_an_emergency_stop_cancels_pending_recipients(api):
    campaign = campaign_setup(api, state="running")
    api.db.seed(SmsCampaignRecipient(id="r1", campaign_id=campaign, lead_id="l", phone_number="+12125550100",
                                     rendered_message="Hi", status="pending"))
    assert api.client.post(f"/api/v1/sms/campaigns/{campaign}/state", json={"action": "emergency_stop"}).json()["state"] == "stopped"
    assert api.scalar(select(SmsCampaignRecipient)).status == "cancelled"


def test_an_unknown_campaign_action_is_rejected(api):
    campaign = campaign_setup(api)
    assert api.client.post(f"/api/v1/sms/campaigns/{campaign}/state", json={"action": "explode"}).status_code == 422


def test_campaign_results_and_listing_report_stored_state(api):
    campaign = campaign_setup(api, state="running")
    lead_with_phone(api, "L1", "+12125550100")
    lead_with_phone(api, "L2", "+12125550111")
    api.db.seed(SmsCampaignRecipient(id="r1", campaign_id=campaign, lead_id="id-L1", phone_number="+12125550100",
                                     rendered_message="Hi", status="sent", device_id="dev-1", sent_at=utcnow()),
                SmsCampaignRecipient(id="r2", campaign_id=campaign, lead_id="id-L2", phone_number="+12125550111",
                                     rendered_message="Hi", status="failed", failure_reason="rejected"))

    results = api.client.get(f"/api/v1/sms/campaigns/{campaign}/results").json()
    assert {row["status"] for row in results} == {"sent", "failed"}

    listed = api.client.get("/api/v1/command/sms-campaigns").json()
    assert listed[0]["state"] == "running" and listed[0]["routing_mode"] == "least_used"

    activity = api.client.get("/api/v1/command/sms-activity").json()
    assert {row["status"] for row in activity} == {"sent", "failed"}


@pytest.mark.parametrize("api", ["admin"], indirect=True)
def test_other_rep_can_list_shared_campaign_but_cannot_start_empty_campaign(api):
    campaign_setup(api)
    assert api.client.get("/api/v1/command/sms-campaigns").json()[0]["id"] == "camp"
    assert api.client.get("/api/v1/sms/campaigns/camp/results").status_code == 200
    assert api.client.post("/api/v1/sms/campaigns/camp/state", json={"action": "start"}).status_code == 409


def test_enqueue_next_reports_why_nothing_was_sent(api):
    campaign = campaign_setup(api, state="draft")
    assert api.client.post(f"/api/v1/sms/campaigns/{campaign}/enqueue-next").json() == {
        "sent": False, "reason": "campaign_not_running"}


def test_enqueue_next_waits_until_user_selected_start(api):
    api.db.seed(SmsTemplate(id="tpl", name="Intro", body="Hi", active=True))
    api.db.seed(SmsCampaign(id="closed", name="Closed", owner_user_id=owner, template_id="tpl", state="running",
                            timezone="UTC", start_at=utcnow() + timedelta(days=1)))
    assert api.client.post("/api/v1/sms/campaigns/closed/enqueue-next").json()["reason"] == "campaign_not_started"


def test_enqueue_next_completes_a_campaign_with_nothing_left_to_send(api):
    campaign = campaign_setup(api, state="running")
    body = api.client.post(f"/api/v1/sms/campaigns/{campaign}/enqueue-next").json()
    assert body["reason"] == "no_pending_recipient"
    assert api.scalar(select(SmsCampaign)).state == "completed"


def test_enqueue_next_sends_through_the_engine_and_marks_the_recipient(api):
    campaign = campaign_setup(api, state="running")
    lead_id = lead_with_phone(api, "L-1", "+12125550100")
    api.db.seed(SmsCampaignRecipient(id="r1", campaign_id=campaign, lead_id=lead_id, phone_number="+12125550100",
                                     rendered_message="Hi Jane", status="pending"))

    body = api.client.post(f"/api/v1/sms/campaigns/{campaign}/enqueue-next").json()
    assert body["sent"] is False and body["accepted_by_phone"] is True and body["device_id"] == "dev-1"

    recipient = api.scalar(select(SmsCampaignRecipient))
    assert recipient.status == "accepted" and recipient.sent_at is None and recipient.device_id == "dev-1" and recipient.attempt_count == 1
    send = next(call for call in api.engine_calls if call["path"] == "/send-sms")
    assert send["payload"] == {"phone": "+12125550100", "message": "Hi Jane", "deviceMode": "device:dev-1"}


def test_enqueue_next_on_an_unknown_campaign_is_a_not_found(api):
    assert api.client.post("/api/v1/sms/campaigns/missing/enqueue-next").status_code == 404



@pytest.mark.parametrize("api", ["admin"], indirect=True)
def test_second_rep_can_read_shared_rep_lead(api):
    lead_with_phone(api, "L-private", owner=REP)
    response = api.client.get("/api/v1/leads")
    assert response.status_code == 200
    assert response.json()["total"] == 1
    response = api.client.post("/api/v1/leads/registry/state", json={"external_ids": ["L-private"]})
    assert response.status_code == 200
    assert response.json()["leads"][0]["external_id"] == "L-private"
    assert api.client.get("/api/v1/leads/L-private/documents").status_code == 200


@pytest.mark.parametrize("channel", ["sms", "whatsapp"])
def test_campaign_recipient_whose_phone_belongs_to_different_lead_is_skipped(api, monkeypatch, channel):
    from forge_backend.services import campaign_engine, wa_engine
    lead_id = lead_with_phone(api, "A", "+12125550100")
    lead_with_phone(api, "B", "+12125550101")
    api.db.seed(
        SmsTemplate(id="tpl", name="Intro", body="Hello", active=True),
        SmsCampaign(id="camp", name="Synthetic", owner_user_id=owner, sender_user_id=owner,
                    template_id="tpl", channel=channel, state="running", min_delay_seconds=1,
                    max_delay_seconds=1, timezone="UTC"),
        SmsCampaignRecipient(id="rec", campaign_id="camp", lead_id=lead_id,
                             phone_number="+12125550101", rendered_message="Hello", status="pending"),
    )
    async def forbidden(*args, **kwargs):
        pytest.fail("Must not contact a different lead from the queued recipient")
    monkeypatch.setattr(campaign_engine, "phone_request", forbidden)
    monkeypatch.setattr(wa_engine, "wa_request", forbidden)
    result = api.client.post("/api/v1/sms/campaigns/camp/enqueue-next")
    assert result.status_code == 200 and result.json()["reason"] == "recipient_unavailable"
    assert api.scalar(select(SmsCampaignRecipient)).status == "skipped"
