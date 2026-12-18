"""The remaining failure and edge paths, each driven deliberately.

These are the branches a happy-path suite never reaches: storage outages mid
upload, the phone engine dropping out between checks, permission denials for a
representative, validator rejections, and the scheduler's own error handling.
"""

import asyncio
import io
import smtplib
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from dbfixtures import utcnow
from forge_backend.core.config import Settings, settings
from forge_backend.core.database import as_utc
from forge_backend.models import (
    ActivityEvent,
    Lead,
    LeadDocument,
    Mailbox,
    Organization,
    SmsCampaign,
    SmsTemplate,
)
from forge_backend.services import campaign_engine, email_transport, lead_identity, lead_quality, object_storage, phone_engine
from test_routes_against_database import ADMIN, REP, owner, api  # noqa: F401  (fixture import)
from test_routes_leads_and_campaigns import lead_with_phone, verified_mobile


def run(coro):
    return asyncio.run(coro)


class BrokenStorage:
    """A storage backend that fails on demand, mirroring a Supabase outage."""

    def __init__(self, fail_on="put", after=0, fail_delete=False):
        self.fail_on = fail_on
        self.after = after
        self.fail_delete = fail_delete
        self.puts = 0
        self.deleted = []
        self.inner = None

    def put(self, key, fileobj, content_type):
        self.puts += 1
        if self.fail_on == "put" and self.puts > self.after:
            raise object_storage.StorageError("Supabase Storage upload failed")
        return self.inner.put(key, fileobj, content_type)

    def open(self, key, byte_range=None):
        if self.fail_on == "open":
            raise object_storage.StorageError("Stored file not found")
        return self.inner.open(key, byte_range)

    def delete(self, key):
        self.deleted.append(key)
        if self.fail_delete or self.fail_on == "delete":
            raise object_storage.StorageError("Supabase Storage deletion failed")
        return self.inner.delete(key)


def broken(api, monkeypatch, target, **kwargs):
    from forge_backend.api import router as api_router

    store = BrokenStorage(**kwargs)
    store.inner = object_storage.LocalObjectStorage(settings.storage_local_root)
    monkeypatch.setattr(api_router, target, lambda *_args, **_kw: store)
    return store


# --------------------------------------------------------------------------
# Validators
# --------------------------------------------------------------------------

def test_a_new_user_with_a_malformed_email_is_rejected():
    # Authentication and valid account creation are tested with real signed sessions.
    # Exercise the current payload rather than an old invite body without a password.
    from forge_backend.api.account_settings import UserCreateIn
    from pydantic import ValidationError
    for email in ["no-at-sign", "@example.com", "a@@b.com", "trailing@"]:
        with pytest.raises(ValidationError):
            UserCreateIn(username="newrep", email=email, display_name="New Rep", password="synthetic-password")


def test_an_unknown_campaign_routing_mode_is_rejected(api):
    api.db.seed(SmsTemplate(id="tpl", name="T", body="Hi", active=True))
    response = api.client.post("/api/v1/sms/campaigns", json={
        "name": "X", "owner_user_id": owner, "template_id": "tpl", "routing_mode": "carrier-pigeon"})
    assert response.status_code == 422


def test_an_unknown_assignment_mode_is_rejected(api):
    assert api.client.post("/api/v1/leads/assign", json={"external_ids": ["L-1"], "mode": "shuffle"}).status_code == 422


def test_direct_assignment_without_an_assignee_is_refused(api):
    lead_with_phone(api)
    response = api.client.post("/api/v1/leads/assign", json={
        "external_ids": ["L-1"], "mode": "direct", "round_robin_names": ["Rep One"]})
    assert response.status_code == 422
    assert response.json()["detail"] == "Select an assignee"


@pytest.mark.parametrize("overrides,message", [
    ({"storage_backend": "s3"}, "local or supabase"),
    ({"allowed_origins": "  ,  "}, "at least one exact origin"),
    ({"storage_backend": "supabase", "supabase_url": "https://x.invalid",
      "supabase_service_key": "k" * 40, "storage_bucket": ""}, "FORGE_STORAGE_BUCKET"),
    ({"storage_backend": "local", "storage_local_root": "   "}, "FORGE_STORAGE_LOCAL_ROOT"),
])
def test_every_cross_field_configuration_rule_is_enforced(overrides, message):
    base = dict(database_url="postgresql+asyncpg://u:p@localhost:5432/forge",
                allowed_origins="http://127.0.0.1:5173", storage_backend="local",
                storage_local_root="/tmp/forge", phone_engine_url="http://127.0.0.1:8765",
                secret_key="test-secret-key-" + "x" * 32)
    with pytest.raises(ValidationError) as exc:
        Settings(**{**base, **overrides})
    assert message in str(exc.value)


# --------------------------------------------------------------------------
# Storage outages
# --------------------------------------------------------------------------

def test_a_storage_outage_during_document_upload_is_reported_as_unavailable(api, monkeypatch):
    lead_with_phone(api)
    broken(api, monkeypatch, "get_object_storage", fail_on="put")

    response = api.client.post("/api/v1/leads/L-1/documents", files={"file": ("a.pdf", b"%PDF-1.4\n%%EOF", "application/pdf")})
    assert response.status_code == 503
    assert api.count(LeadDocument) == 0


def test_a_missing_document_file_is_reported_as_not_found(api, monkeypatch):
    lead_with_phone(api)
    document = api.client.post("/api/v1/leads/L-1/documents", files={"file": ("a.pdf", b"%PDF-1.4\n%%EOF", "application/pdf")}).json()["document"]
    broken(api, monkeypatch, "get_object_storage", fail_on="open")
    assert api.client.get(document["content_path"]).status_code == 404


def test_a_storage_outage_during_delete_leaves_the_document_in_place(api, monkeypatch):
    lead_with_phone(api)
    document = api.client.post("/api/v1/leads/L-1/documents", files={"file": ("a.pdf", b"%PDF-1.4\n%%EOF", "application/pdf")}).json()["document"]
    broken(api, monkeypatch, "get_object_storage", fail_on="delete")

    assert api.client.delete(f"/api/v1/documents/{document['id']}").status_code == 503
    assert api.scalar(select(LeadDocument)).deleted_at is None


def test_several_documents_on_one_lead_are_all_hydrated(api):
    lead_with_phone(api)
    api.client.post("/api/v1/leads/L-1/documents", files={"file": ("a.pdf", b"%PDF-A", "application/pdf")})
    api.client.post("/api/v1/leads/L-1/documents?category=statement", files={"file": ("b.pdf", b"%PDF-B", "application/pdf")})

    lead = api.client.get("/api/v1/leads").json()["leads"][0]
    assert sorted(document["name"] for document in lead["documents"]) == ["a.pdf", "b.pdf"]


# --------------------------------------------------------------------------
# Phone engine outages reached through the CRM routes
# --------------------------------------------------------------------------

def engine_down(monkeypatch):
    from forge_backend.api import router as api_router
    from forge_backend.services import campaign_engine as engine_module

    async def down(*_args, **_kwargs):
        raise phone_engine.PhoneEngineError("Phone engine is unavailable")

    monkeypatch.setattr(api_router, "phone_request", down)
    monkeypatch.setattr(engine_module, "phone_request", down)


def test_a_call_cannot_start_while_the_engine_is_down(api, monkeypatch):
    lead_with_phone(api)
    engine_down(monkeypatch)
    response = api.client.post("/api/v1/communications/calls/start", json={
        "device_id": "dev-1", "lead_id": "L-1", "phone_number": "+12125550100"})
    assert response.status_code == 503
    outcome = api.scalar(select(ActivityEvent))
    assert outcome.event_type == "call_unknown" and outcome.metadata_json["outcome"] == "unknown"
    from forge_backend.models import CallSession
    assert api.count(CallSession) == 0


def test_a_call_cannot_be_ended_while_the_engine_is_down(api, monkeypatch):
    from forge_backend.models import CallSession

    api.db.seed(CallSession(id="call-1", user_id=owner, device_id="dev-1", remote_number="+1", state="active"))
    engine_down(monkeypatch)
    assert api.client.post("/api/v1/communications/calls/call-1/end").status_code == 503


def test_an_sms_cannot_be_sent_while_the_engine_is_down(api, monkeypatch):
    lead_with_phone(api)
    api.db.seed(verified_mobile())
    engine_down(monkeypatch)
    response = api.client.post("/api/v1/communications/sms", headers={"Idempotency-Key": "fixture-test_failure_paths-0001"}, json={
        "device_id": "dev-1", "lead_id": "L-1", "phone_number": "+12125550100", "body": "Hi"})
    assert response.status_code == 503


def test_a_fixed_device_campaign_cannot_be_created_while_the_engine_is_down(api, monkeypatch):
    api.db.seed(SmsTemplate(id="tpl", name="T", body="Hi", active=True))
    engine_down(monkeypatch)
    response = api.client.post("/api/v1/sms/campaigns", json={
        "name": "X", "owner_user_id": owner, "template_id": "tpl", "routing_mode": "fixed", "fixed_device_id": "dev-1"})
    assert response.status_code == 503
    assert api.count(SmsCampaign) == 0


def test_bulk_recipients_are_refused_once_the_template_is_deactivated(api):
    api.db.seed(SmsTemplate(id="tpl", name="T", body="Hi", active=False))
    api.db.seed(SmsCampaign(id="camp", name="C", owner_user_id=owner, template_id="tpl", state="draft"))
    response = api.client.post("/api/v1/sms/campaigns/camp/recipients/bulk",
                               json={"recipients": [{"lead_id": "x", "phone_number": "+12125550100"}]})
    assert response.status_code == 422
    assert response.json()["detail"] == "Campaign template is unavailable"


# --------------------------------------------------------------------------
# Representative-scoped denials
# --------------------------------------------------------------------------

def protect_owner_leads(api):
    async def enable(db):
        org = await db.get(Organization, "test-organization")
        org.owner_leads_private = True
        await db.commit()
    api.db.run(enable)


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_a_rep_cannot_reach_protected_owner_lead_through_any_route(api):
    protect_owner_leads(api)
    lead_with_phone(api, "L-1", owner=owner)

    assert api.client.post("/api/v1/leads/L-1/status", json={"status": "new"}).status_code == 404
    assert api.client.post("/api/v1/leads/L-1/outbound-attempt", json={"channel": "call"}).status_code == 404
    assert api.client.get("/api/v1/leads/L-1/documents").status_code == 404
    assert api.client.post("/api/v1/email/tracking", json={
        "lead_id": "L-1", "recipient_email": "l-1@example.com"}).status_code == 404
    assert api.client.post("/api/v1/communications/inbound", json={
        "channel": "sms", "contact": "+12125550100", "body": "hi"}).status_code == 404


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_a_rep_cannot_send_to_protected_owner_lead(api):
    protect_owner_leads(api)
    lead_with_phone(api, "L-1", owner=owner)
    api.db.seed(verified_mobile(),
                Mailbox(id="mb", owner_user_id=REP, email_address="rep@scottdaleinvestments.com", display_name="Rep"))

    sms = api.client.post("/api/v1/communications/sms", headers={"Idempotency-Key": "fixture-test_failure_paths-0002"}, json={
        "device_id": "dev-1", "phone_number": "+12125550100", "body": "Hi"})
    assert sms.status_code == 404

    email = api.client.post("/api/v1/communications/email/send", headers={"Idempotency-Key": "fixture-test_failure_paths-0003"}, json={
        "from_mailbox": "rep@scottdaleinvestments.com", "to": "l-1@example.com", "body": "Hi"})
    assert email.status_code == 404


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_registry_lookup_shares_leads_until_owner_enables_privacy(api):
    lead_with_phone(api, "MINE", owner=REP)
    lead_with_phone(api, "THEIRS", "+12125550111", owner=owner)
    rows = api.client.post("/api/v1/leads/registry/state", json={"external_ids": ["MINE", "THEIRS"]}).json()["leads"]
    assert {row["external_id"] for row in rows} == {"MINE", "THEIRS"}
    protect_owner_leads(api)
    rows = api.client.post("/api/v1/leads/registry/state", json={"external_ids": ["MINE", "THEIRS"]}).json()["leads"]
    assert [row["external_id"] for row in rows] == ["MINE"]


# --------------------------------------------------------------------------
# Multipart email failure paths
# --------------------------------------------------------------------------

def multipart(api, **overrides):
    data = {"from_mailbox": "sales@scottdaleinvestments.com", "to": "l-1@example.com", "body": "Hello", "lead_id": "L-1"}
    data.update(overrides)
    return api.client.post("/api/v1/communications/email/send-multipart", headers={"Idempotency-Key": "fixture-test_failure_paths-0004"}, data=data,
                           files={"files": ("a.txt", b"x", "text/plain")})


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_a_rep_cannot_send_multipart_from_another_operators_mailbox(api):
    api.db.seed(Mailbox(id="mb", owner_user_id=owner, email_address="private@example.test", display_name="Private"))
    assert multipart(api, from_mailbox="private@example.test").status_code == 503


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_a_rep_cannot_send_multipart_to_protected_owner_lead(api):
    protect_owner_leads(api)
    api.db.seed(Mailbox(id="mb", owner_user_id=REP, email_address="sales@scottdaleinvestments.com", display_name="Sales"))
    lead_with_phone(api, "L-1", owner=owner)
    assert multipart(api, lead_id="").status_code == 404


def test_a_multipart_email_to_an_unsubscribed_address_is_refused(api):
    from forge_backend.models import EmailOptOut

    api.db.seed(Mailbox(id="mb", owner_user_id=owner, email_address="sales@scottdaleinvestments.com", display_name="Sales"))
    lead_with_phone(api)
    api.db.seed(EmailOptOut(email_address="l-1@example.com", source="inbound"))
    response = multipart(api)
    assert response.status_code == 422 and "unsubscribed" in response.json()["detail"]


def test_more_than_twenty_multipart_attachments_are_refused(api):
    api.db.seed(Mailbox(id="mb", owner_user_id=owner, email_address="sales@scottdaleinvestments.com", display_name="Sales"))
    lead_with_phone(api)
    files = [("files", (f"n{index}.txt", b"x", "text/plain")) for index in range(21)]
    response = api.client.post("/api/v1/communications/email/send-multipart", headers={"Idempotency-Key": "fixture-test_failure_paths-0005"},
                               data={"from_mailbox": "sales@scottdaleinvestments.com", "to": "l-1@example.com", "body": "x"},
                               files=files)
    assert response.status_code == 422


def test_a_tracked_multipart_email_carries_the_pixel_and_stores_the_message_id(api, monkeypatch):
    from forge_backend.api import router as api_router
    from forge_backend.models import EmailTracking

    captured = {}
    monkeypatch.setattr(api_router, "send_email", lambda **kwargs: captured.update(kwargs) or "<mid@example.com>")
    monkeypatch.setattr(settings, "public_base_url", "https://track.example.com/")
    api.db.seed(Mailbox(id="mb", owner_user_id=owner, email_address="sales@scottdaleinvestments.com", display_name="Sales"))
    lead_with_phone(api)

    assert multipart(api).status_code == 200
    tracking = api.scalar(select(EmailTracking))
    assert tracking.message_id == "<mid@example.com>"
    import re
    from forge_backend.services.email_tracking import parse_tracking_token
    pixel = re.search(r'/api/v1/email/tracking/([^"<>]+)\.gif', captured["html"])
    assert pixel is not None
    assert parse_tracking_token(pixel.group(1)) == (tracking.token, "test-organization")
    assert captured["html"].startswith("<div>Hello</div>")


def test_a_multipart_email_smtp_failure_is_reported_as_unavailable(api, monkeypatch):
    from forge_backend.api import router as api_router

    def refuse(**_kwargs):
        raise api_router.EmailTransportError("Email delivery failed")

    monkeypatch.setattr(api_router, "send_email", refuse)
    api.db.seed(Mailbox(id="mb", owner_user_id=owner, email_address="sales@scottdaleinvestments.com", display_name="Sales"))
    lead_with_phone(api)

    response = multipart(api)
    assert response.status_code == 503
    assert response.json()["detail"] == "Email delivery failed"


# --------------------------------------------------------------------------
# Scheduler
# --------------------------------------------------------------------------

def test_the_scheduler_drives_every_running_campaign_each_cycle(monkeypatch):
    import forge_backend.main as main

    processed = []

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def scalars(self, statement):
            return SimpleNamespace(all=lambda: [] if "email_campaigns" in str(statement) else ["c1", "c2"])

        async def scalar(self, statement):
            campaign_id = next(value for value in statement.compile().params.values() if value in {"c1", "c2"})
            return SimpleNamespace(id=campaign_id)

        async def commit(self):
            processed.append("commit")

    async def enqueue(_session, campaign):
        processed.append(campaign.id)

    async def organizations():
        return ["org-1"]

    async def bind_context(*_args, **_kwargs):
        return None

    monkeypatch.setattr(main, "get_session_factory", lambda: (lambda: Session()))
    monkeypatch.setattr(main, "active_organization_ids", organizations)
    monkeypatch.setattr(main, "set_request_context", bind_context)
    monkeypatch.setattr(main, "enqueue_next_recipient", enqueue)

    async def scenario():
        task = asyncio.create_task(main.campaign_scheduler())
        for _ in range(200):
            await asyncio.sleep(0)
            if processed.count("commit") >= 4:
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run(scenario())
    # Each campaign commits (or rolls back) on its own now, instead of one
    # commit for the whole batch -- one campaign's own failure can no longer
    # roll back a send another campaign in the same tick already made.
    assert processed == ["commit", "c1", "commit", "c2", "commit", "commit"]


def test_a_cancellation_inside_a_scheduler_cycle_is_re_raised(monkeypatch):
    import forge_backend.main as main

    started = asyncio.Event()

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def scalars(self, _statement):
            started.set()
            await asyncio.sleep(30)          # cancelled here, inside the try block
            return SimpleNamespace(all=list)

    async def organizations():
        return ["org-1"]

    async def bind_context(*_args, **_kwargs):
        return None

    monkeypatch.setattr(main, "get_session_factory", lambda: (lambda: Session()))
    monkeypatch.setattr(main, "active_organization_ids", organizations)
    monkeypatch.setattr(main, "set_request_context", bind_context)

    async def scenario():
        task = asyncio.create_task(main.campaign_scheduler())
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run(scenario())


# --------------------------------------------------------------------------
# Service-level edges
# --------------------------------------------------------------------------

def test_legacy_sending_window_is_absent():
    assert not hasattr(campaign_engine, 'within_sending_window')


def test_smtp_delivery_failures_are_wrapped(monkeypatch):
    class Refusing:
        def __init__(self, *_args, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def starttls(self, *, context):
            pass

        def login(self, *_args):
            raise smtplib.SMTPAuthenticationError(535, b"bad credentials")

    monkeypatch.setattr(email_transport.smtplib, "SMTP", Refusing)
    with pytest.raises(email_transport.EmailTransportError, match="Mail server rejected the outgoing login"):
        email_transport.send_email(sender_name="owner", sender_address="owner@example.com", to="a@b.com",
                                   cc=None, bcc=None, subject="Hi", body="Text",
                                   smtp_host="smtp.test", smtp_port=587, smtp_use_tls=True,
                                   smtp_username="u", smtp_password="p")


def test_smtp_connection_failures_are_wrapped(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(email_transport.smtplib, "SMTP", refuse)
    with pytest.raises(email_transport.EmailTransportError):
        email_transport.send_email(sender_name="owner", sender_address="owner@example.com", to="a@b.com",
                                   cc=None, bcc=None, subject="Hi", body="Text",
                                   smtp_host="smtp.test", smtp_port=587, smtp_use_tls=True,
                                   smtp_username="u", smtp_password="p")


def test_a_naive_followup_timestamp_is_labelled_utc():
    class Session:
        def __init__(self):
            self.added = []

        async def scalar(self, _statement):
            return None

        async def scalars(self, _statement):
            return SimpleNamespace(all=list)

        async def get(self, _model, _key):
            return None

        def add(self, row):
            self.added.append(row)

        async def flush(self):
            return None

        async def execute(self, _statement):
            return SimpleNamespace(all=list)

    session = Session()
    rows = run(lead_identity.upsert_lead_registry(session, [{"external_id": "L-1", "followup": "2026-10-01T09:00:00"}], "u1"))
    assert rows[0].followup_at == datetime(2026, 10, 1, 9, tzinfo=timezone.utc)


def test_resolving_a_contact_that_matches_no_identity_returns_nothing():
    class Empty:
        async def scalar(self, _statement):
            return None

        async def get(self, _model, _key):
            return None

    assert run(lead_identity.resolve_lead_by_contact(Empty(), "phone", "+12125550100")) is None
    assert run(lead_identity.resolve_lead_by_contact(Empty(), "email", "   ")) is None


def test_marking_an_inbound_response_without_a_lead_is_a_no_op():
    assert run(lead_identity.mark_inbound_response(None, None, "u1", "sms", "hello")) is None


def test_a_money_value_that_cannot_be_parsed_reads_as_zero():
    assert lead_quality._money("-") == 0
    assert lead_quality._money("..") == 0
    assert lead_quality._money("$1,200.55") == 1200


def test_leads_sharing_only_a_company_name_are_not_called_duplicates():
    groups = lead_quality.duplicate_groups([
        {"company": "Acme LLC", "phones": ["2125550100"], "emails": ["a@x.com"], "address": "1 Main St"},
        {"company": "Acme LLC", "phones": ["2125550111"], "emails": ["b@x.com"], "address": "99 Other Rd"},
    ])
    assert groups == []


def test_smart_paste_strips_a_leading_country_code():
    parsed = lead_quality.parse_smart_paste("Call +1 (917) 555-0199 today")
    assert parsed["phones"] == ["9175550199"]


def test_a_local_read_that_runs_short_stops_cleanly(tmp_path):
    store = object_storage.LocalObjectStorage(str(tmp_path))
    store.put("k.bin", io.BytesIO(b"0123456789"), "application/octet-stream")
    chunks, _total, _start, _end = store.open("k.bin")

    # The file is truncated after the range was computed but before it is read.
    (tmp_path / "k.bin").write_bytes(b"012")
    assert b"".join(chunks) == b"012"


def test_a_query_whose_values_are_all_empty_adds_no_query_string(monkeypatch):
    seen = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def read(self):
            return b"{}"

    def capture(request, timeout=None):
        seen["url"] = request.full_url
        return Response()

    monkeypatch.setattr(phone_engine, "urlopen", capture)
    phone_engine._request_sync("GET", "/devices", None, {"device": None, "note": ""}, authenticated=False)
    assert seen["url"].endswith("/devices")
    assert "?" not in seen["url"]


# --------------------------------------------------------------------------
# SMTP recipient assembly
# --------------------------------------------------------------------------

class RecordingSmtp:
    sent = []

    def __init__(self, *_args, **_kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def starttls(self, *, context):
        pass

    def login(self, *_args):
        pass

    def send_message(self, message, from_addr, to_addrs):
        RecordingSmtp.sent.append({"from": from_addr, "to": list(to_addrs), "message": message})


@pytest.fixture()
def smtp(monkeypatch):
    RecordingSmtp.sent = []
    monkeypatch.setattr(email_transport.smtplib, "SMTP", RecordingSmtp)
    yield RecordingSmtp


def send(**overrides):
    payload = dict(sender_name="owner", sender_address="owner@example.com", to="lead@example.com",
                   cc=None, bcc=None, subject="Hello", body="Text",
                   smtp_host="smtp.test", smtp_port=587, smtp_use_tls=True,
                   smtp_username="user", smtp_password="secret")
    payload.update(overrides)
    return email_transport.send_email(**payload)


def test_an_ordinary_email_with_no_cc_or_bcc_reaches_its_recipient(smtp):
    """Build 042 lost the recipient here and refused to send every plain email."""
    message_id = send()
    assert message_id.startswith("<") and message_id.endswith("@example.com>")
    assert smtp.sent[0]["to"] == ["lead@example.com"]
    assert smtp.sent[0]["from"] == "owner@example.com"


def test_cc_and_bcc_recipients_are_added_to_the_envelope(smtp):
    send(cc="cc@example.com", bcc="bcc@example.com")
    assert smtp.sent[0]["to"] == ["lead@example.com", "cc@example.com", "bcc@example.com"]


def test_bcc_is_never_written_into_the_message_headers(smtp):
    send(cc="cc@example.com", bcc="bcc@example.com")
    message = smtp.sent[0]["message"]
    assert message["To"] == "lead@example.com"
    assert message["Cc"] == "cc@example.com"
    assert message["Bcc"] is None


def test_multiple_addresses_in_one_header_are_all_delivered(smtp):
    send(to="one@example.com, Two <two@example.com>")
    assert smtp.sent[0]["to"] == ["one@example.com", "two@example.com"]


def test_blank_cc_and_bcc_strings_are_ignored_rather_than_breaking_parsing(smtp):
    send(cc="", bcc="   ")
    assert smtp.sent[0]["to"] == ["lead@example.com"]


def test_an_email_with_no_usable_recipient_is_refused(smtp):
    for empty in ["", "   ", ",", " , "]:
        with pytest.raises(email_transport.EmailTransportError, match="valid email recipient"):
            send(to=empty)
    assert smtp.sent == []


def test_a_syntactically_invalid_address_is_rejected_before_smtp(smtp):
    with pytest.raises(email_transport.EmailRejected):
        send(to="not-an-address")
    assert smtp.sent == []


def test_a_plain_text_email_carries_one_body_and_a_tracked_one_carries_two(smtp):
    send()
    plain = smtp.sent[0]["message"]
    assert plain.get_content_type() == "text/plain"

    send(html="<b>Text</b>")
    alternative = smtp.sent[1]["message"]
    assert alternative.get_content_type() == "multipart/alternative"
    assert {part.get_content_type() for part in alternative.iter_parts()} == {"text/plain", "text/html"}


def test_attachments_are_added_with_a_safe_basename_and_split_media_type(smtp):
    send(attachments=[("../../etc/passwd.pdf", "application/pdf", b"%PDF-1.4\n%%EOF"),
                      ("notes.txt", "", b"hello")])
    parts = [part for part in smtp.sent[0]["message"].iter_attachments()]
    assert [part.get_filename() for part in parts] == ["passwd.pdf", "notes.txt"]
    assert parts[0].get_content_type() == "application/pdf"
    assert parts[1].get_content_type() == "application/octet-stream"


def test_tls_is_negotiated_only_when_configured(smtp, monkeypatch):
    calls = []
    monkeypatch.setattr(RecordingSmtp, "starttls", lambda self, *, context: calls.append("tls"))
    send(smtp_use_tls=True)
    assert calls == ["tls"]

    send(smtp_use_tls=False)
    assert calls == ["tls"]


def test_sending_without_smtp_configured_is_refused_before_connecting(smtp):
    assert email_transport.configured("", "user", "secret") is False
    with pytest.raises(email_transport.EmailTransportError, match="not configured"):
        send(smtp_host="")
    assert smtp.sent == []


def test_the_message_id_domain_follows_the_sender_address(smtp):
    assert send(sender_address="owner@forge.example").endswith("@forge.example>")
    assert "@" in send(sender_address="malformed-sender")


# --------------------------------------------------------------------------
# Last remaining branches
# --------------------------------------------------------------------------

def test_saving_an_email_template_that_never_had_an_sms_mirror_is_fine(api):
    from forge_backend.models import SmsTemplate as CampaignTemplate

    response = api.client.post("/api/v1/templates", json={
        "channel": "email", "name": "Welcome", "subject": "Hi", "body": "Hello"})
    assert response.status_code == 200
    assert api.count(CampaignTemplate) == 0


def test_ending_a_call_that_never_connected_records_no_duration(api):
    from forge_backend.models import CallSession

    api.db.seed(CallSession(id="call-1", user_id=owner, device_id="dev-1", remote_number="+1",
                            state="requested", connected_at=None))
    assert api.client.post("/api/v1/communications/calls/call-1/end").status_code == 200
    call = api.scalar(select(CallSession))
    assert call.connected_duration_seconds == 0 and call.ended_at is not None


def test_a_disposition_on_a_call_with_no_lead_and_an_end_time_already_set(api):
    from forge_backend.models import CallSession

    ended = utcnow() - timedelta(minutes=5)
    api.db.seed(CallSession(id="call-1", user_id=owner, device_id="dev-1", lead_id=None,
                            remote_number="+12125550100", state="ended", ended_at=ended))

    body = api.client.post("/api/v1/communications/calls/call-1/disposition", json={"disposition": "voicemail"}).json()
    assert body["lead_status"] is None and body["do_not_engage"] is False

    call = api.scalar(select(CallSession))
    assert call.state == "completed" and call.disposition == "voicemail"
    # The original end time is preserved rather than overwritten.
    assert abs((as_utc(call.ended_at) - ended).total_seconds()) < 1


def test_a_campaign_with_a_non_final_recipient_is_not_completed(monkeypatch):
    from unittest.mock import AsyncMock
    monkeypatch.setattr(campaign_engine, 'park_uncertain_campaign_jobs', AsyncMock(return_value=0))
    moment = datetime(2026, 9, 14, 12, tzinfo=timezone.utc)
    campaign = SimpleNamespace(id="c", owner_user_id="u", state="running", start_at=None, timezone="UTC",
                               window_start="00:00", window_end="23:59", allowed_weekdays=list(range(7)),
                               daily_limit_per_rep=100, campaign_limit=100, daily_limit_per_phone=10,
                               routing_mode="least_used", fixed_device_id=None,
                               min_delay_seconds=1, max_delay_seconds=1, completed_at=None)

    class Queue:
        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))

        def __init__(self, values):
            self.values = list(values)

        async def scalar(self, _statement):
            return self.values.pop(0) if self.values else None

    # Due recipient, pending count, unfinished count
    result = run(campaign_engine.enqueue_next_recipient(Queue([None, 0, 3]), campaign, moment))
    assert result["reason"] == "no_pending_recipient"
    assert campaign.state == "running" and campaign.completed_at is None


def test_blank_contact_values_are_skipped_when_identities_are_upserted():
    class Session:
        def __init__(self):
            self.added = []

        async def scalar(self, _statement):
            return None

        def add(self, row):
            self.added.append(row)

    session = Session()
    lead = Lead(id="l1", external_id="L-1")
    run(lead_identity.upsert_contact_identities(session, lead, {
        "phones": ["", "   ", "letters only"],
        "emails": ["", "no-at-sign", "  "],
    }))
    assert session.added == []


def test_an_existing_opt_out_is_not_recorded_twice():
    from forge_backend.models import LeadContactIdentity, SmsOptOut

    identity = LeadContactIdentity(id="i1", lead_id="l1", kind="phone",
                                   normalized_value="+12125550100", display_value="x")

    class Session:
        def __init__(self):
            self.added = []

        async def scalars(self, _statement):
            return SimpleNamespace(all=lambda: [identity])

        async def get(self, _model, _key):
            return SmsOptOut(phone_number="+12125550100", source="earlier")

        def add(self, row):
            self.added.append(row)

        async def execute(self, _statement):
            return SimpleNamespace(all=list)

    session = Session()
    lead = Lead(id="l1", external_id="L-1", status="new", unsubscribed=False, do_not_engage=False)
    run(lead_identity.mark_inbound_response(session, lead, "u1", "sms", "STOP"))
    assert [row for row in session.added if isinstance(row, SmsOptOut)] == []
    assert lead.unsubscribed is True


def test_smart_paste_ignores_repeated_and_wrong_length_numbers():
    parsed = lead_quality.parse_smart_paste("Call 917-555-0199 or (917) 555-0199, not 555-0199")
    assert parsed["phones"] == ["9175550199"]


def test_a_tracking_pixel_with_missing_lead_lookup_still_records_the_open(api, monkeypatch):
    from forge_backend.models import EmailTracking
    from forge_backend.services.email_tracking import tracking_path
    from sqlalchemy.ext.asyncio import AsyncSession

    api.db.seed(Lead(id="deleted-lead", external_id="deleted-lead", status="new", owner_user_id=owner))
    api.db.seed(EmailTracking(token="orphan-token", lead_id="deleted-lead", recipient_email="a@b.com"))
    actual_get = AsyncSession.get
    async def missing_lead_get(self, entity, ident, *args, **kwargs):
        if entity is Lead and ident == "deleted-lead":
            return None
        return await actual_get(self, entity, ident, *args, **kwargs)
    monkeypatch.setattr(AsyncSession, "get", missing_lead_get)
    response = api.client.get(tracking_path("orphan-token", "test-organization"))

    assert response.status_code == 200 and response.content.startswith(b"GIF89a")
    tracking = api.scalar(select(EmailTracking))
    assert tracking.open_count == 1 and tracking.first_opened_at is not None


def test_an_existing_email_opt_out_is_not_recorded_twice():
    from forge_backend.models import EmailOptOut, LeadContactIdentity

    identity = LeadContactIdentity(id="i1", lead_id="l1", kind="email",
                                   normalized_value="a@b.com", display_value="A@B.com")

    class Session:
        def __init__(self):
            self.added = []

        async def scalars(self, _statement):
            return SimpleNamespace(all=lambda: [identity])

        async def get(self, _model, _key):
            return EmailOptOut(email_address="a@b.com", source="earlier")

        def add(self, row):
            self.added.append(row)

        async def execute(self, _statement):
            return SimpleNamespace(all=list)

    session = Session()
    lead = Lead(id="l1", external_id="L-1", status="new", unsubscribed=False, do_not_engage=False)
    run(lead_identity.mark_inbound_response(session, lead, "u1", "email", "unsubscribe me"))
    assert [row for row in session.added if isinstance(row, EmailOptOut)] == []
    assert lead.unsubscribed is True and lead.status == "ignore"
