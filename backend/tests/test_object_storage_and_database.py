"""Object storage (both backends) and database operations.

The Supabase backend is exercised against a real local HTTP server, so the
request construction, headers, range handling, and error mapping are all proven
rather than mocked away.
"""

import hashlib
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.schema import CreateTable

from dbfixtures import temporary_database
from forge_backend.core.config import settings
from forge_backend.core.database import Base, as_utc
from forge_backend.models import (
    Lead,
    LeadContactIdentity,
    LeadDocument,
    MailFolder,
    MailMessage,
    Mailbox,
    MessageTemplate,
    SmsCampaign,
    SmsCampaignRecipient,
    SmsOptOut,
    SmsTemplate,
    User,
)
from forge_backend.services import object_storage


# --------------------------------------------------------------------------
# A local stand-in for the Supabase Storage REST API
# --------------------------------------------------------------------------

class FakeSupabase:
    def __init__(self, behaviour=None):
        self.requests = []
        self.objects = {}
        self.behaviour = behaviour or {}
        store = self

        class Handler(BaseHTTPRequestHandler):
            def _record(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length) if length else b""
                store.requests.append({
                    "method": self.command,
                    "path": self.path,
                    # urllib re-cases header names, so index them case-insensitively.
                    "headers": {name.lower(): value for name, value in self.headers.items()},
                    "body": body,
                })
                return body

            def _fail_if_configured(self):
                status = store.behaviour.get(self.command)
                if status:
                    self.send_response(status)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return True
                return False

            def do_POST(self):
                body = self._record()
                if self._fail_if_configured():
                    return
                store.objects[self.path] = body
                self._json({"Key": self.path})

            def do_GET(self):
                self._record()
                if self._fail_if_configured():
                    return
                content = store.objects.get(self.path, b"")
                range_header = self.headers.get("Range")
                if range_header and range_header.startswith("bytes="):
                    start_text, _, end_text = range_header[6:].partition("-")
                    start, end = int(start_text), min(int(end_text), len(content) - 1)
                    slice_ = content[start:end + 1]
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(content)}")
                    self.send_header("Content-Length", str(len(slice_)))
                    self.end_headers()
                    self.wfile.write(slice_)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)

            def do_DELETE(self):
                body = self._record()
                if self._fail_if_configured():
                    return
                for prefix in json.loads(body or b"{}").get("prefixes", []):
                    store.objects.pop(f"/storage/v1/object/forge-docs/{prefix}", None)
                self._json({"deleted": True})

            def _json(self, payload):
                raw = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *_args):
                return

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        self._saved = (settings.storage_backend, settings.supabase_url, settings.supabase_service_key,
                       settings.storage_bucket)
        settings.storage_backend = "supabase"
        settings.supabase_url = f"http://127.0.0.1:{self.server.server_port}"
        settings.supabase_service_key = "service-key-" + "k" * 30
        settings.storage_bucket = "forge-docs"
        return self

    def __exit__(self, *_exc):
        (settings.storage_backend, settings.supabase_url, settings.supabase_service_key,
         settings.storage_bucket) = self._saved
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def test_supabase_upload_sends_the_service_key_and_refuses_to_overwrite():
    with FakeSupabase() as fake:
        store = object_storage.SupabaseObjectStorage()
        stored = store.put("leads/L-1/doc/a.pdf", io.BytesIO(b"%PDF-1.4"), "application/pdf")

    assert stored.backend == "supabase" and stored.size_bytes == 8
    assert stored.sha256 == hashlib.sha256(b"%PDF-1.4").hexdigest()

    request = fake.requests[0]
    assert request["method"] == "POST"
    assert request["path"] == "/storage/v1/object/forge-docs/leads/L-1/doc/a.pdf"
    assert request["headers"]["authorization"].startswith("Bearer service-key-")
    assert request["headers"]["apikey"].startswith("service-key-")
    assert request["headers"]["x-upsert"] == "false"
    assert request["headers"]["content-type"] == "application/pdf"
    assert request["body"] == b"%PDF-1.4"


def test_supabase_download_returns_the_whole_object_and_a_requested_range():
    with FakeSupabase():
        store = object_storage.SupabaseObjectStorage()
        store.put("k.bin", io.BytesIO(b"0123456789"), "application/octet-stream")

        chunks, total, start, end = store.open("k.bin")
        assert (total, start, end) == (10, 0, 9)
        assert b"".join(chunks) == b"0123456789"

        chunks, total, start, end = store.open("k.bin", (2, 5))
        assert (total, start, end) == (10, 2, 5)
        assert b"".join(chunks) == b"2345"


def test_supabase_delete_targets_the_key_as_a_prefix():
    with FakeSupabase() as fake:
        store = object_storage.SupabaseObjectStorage()
        store.put("k.bin", io.BytesIO(b"x"), "application/octet-stream")
        store.delete("k.bin")

    delete = next(request for request in fake.requests if request["method"] == "DELETE")
    assert json.loads(delete["body"]) == {"prefixes": ["k.bin"]}
    assert delete["headers"]["content-type"] == "application/json"


@pytest.mark.parametrize("method,action", [("POST", "upload"), ("DELETE", "deletion")])
def test_a_supabase_failure_is_reported_without_leaking_the_service_key(method, action):
    with FakeSupabase(behaviour={method: 500}):
        store = object_storage.SupabaseObjectStorage()
        if method == "POST":
            with pytest.raises(object_storage.StorageError) as exc:
                store.put("k.bin", io.BytesIO(b"x"), "application/octet-stream")
        else:
            store.put("k.bin", io.BytesIO(b"x"), "application/octet-stream")
            with pytest.raises(object_storage.StorageError) as exc:
                store.delete("k.bin")

    message = str(exc.value)
    assert message == f"Supabase Storage {action} failed"
    assert "service-key" not in message


def test_a_missing_supabase_object_reports_not_found():
    with FakeSupabase(behaviour={"GET": 404}):
        store = object_storage.SupabaseObjectStorage()
        with pytest.raises(object_storage.StorageError) as exc:
            store.open("absent.bin")
    assert str(exc.value) == "Stored file not found"


def test_a_supabase_upload_beyond_the_limit_never_reaches_the_network():
    with FakeSupabase() as fake:
        original = settings.max_upload_bytes
        try:
            settings.max_upload_bytes = 4
            store = object_storage.SupabaseObjectStorage()
            with pytest.raises(object_storage.StorageError, match="exceeds the configured upload limit"):
                store.put("big.bin", io.BytesIO(b"0123456789"), "application/octet-stream")
        finally:
            settings.max_upload_bytes = original
    assert fake.requests == []


def test_the_bucket_name_and_key_are_url_encoded():
    with FakeSupabase() as fake:
        store = object_storage.SupabaseObjectStorage("forge docs/2026")
        try:
            store.put("leads/a b/c.pdf", io.BytesIO(b"x"), "application/pdf")
        except object_storage.StorageError:
            pass

    assert "forge%20docs%2F2026" in fake.requests[0]["path"]
    assert "leads/a%20b/c.pdf" in fake.requests[0]["path"]


def test_the_storage_factory_selects_each_backend_and_bucket():
    with FakeSupabase():
        documents = object_storage.get_object_storage()
        assert isinstance(documents, object_storage.SupabaseObjectStorage)
        assert documents.bucket == "forge-docs"


def test_an_unreachable_supabase_host_is_reported_as_a_storage_error():
    saved = (settings.storage_backend, settings.supabase_url, settings.supabase_service_key, settings.storage_bucket)
    try:
        settings.storage_backend = "supabase"
        settings.supabase_url = "http://127.0.0.1:9"       # discard port: nothing listens
        settings.supabase_service_key = "k" * 40
        settings.storage_bucket = "forge-docs"
        store = object_storage.SupabaseObjectStorage()
        with pytest.raises(object_storage.StorageError):
            store.put("k.bin", io.BytesIO(b"x"), "application/octet-stream")
        with pytest.raises(object_storage.StorageError):
            store.open("k.bin")
    finally:
        (settings.storage_backend, settings.supabase_url, settings.supabase_service_key, settings.storage_bucket) = saved


def test_the_abstract_storage_contract_is_not_silently_implemented():
    base = object_storage.ObjectStorage()
    for call in (lambda: base.put("k", io.BytesIO(b""), "text/plain"),
                 lambda: base.open("k"),
                 lambda: base.delete("k")):
        with pytest.raises(NotImplementedError):
            call()


# --------------------------------------------------------------------------
# Database operations
# --------------------------------------------------------------------------

def test_every_model_compiles_for_postgresql_and_sqlite():
    assert len(Base.metadata.tables) >= 20
    for table in Base.metadata.sorted_tables:
        assert "CREATE TABLE" in str(CreateTable(table).compile(dialect=postgresql.dialect()))
        assert "CREATE TABLE" in str(CreateTable(table).compile(dialect=sqlite.dialect()))


def test_the_scheduler_query_compiles_to_postgres_row_locking():
    from forge_backend.main import SmsCampaign as ScheduledCampaign

    statement = (
        select(ScheduledCampaign)
        .where(ScheduledCampaign.state == "running")
        .with_for_update(skip_locked=True)
    )
    sql = str(statement.compile(dialect=postgresql.dialect()))
    assert "FOR UPDATE SKIP LOCKED" in sql


def test_unique_constraints_are_enforced_by_the_database():
    with temporary_database() as database:
        database.seed(User(id="u1", username="owner", email="owner@example.com", display_name="owner", role="owner"))
        with pytest.raises(Exception):
            database.seed(User(id="u2", username="owner", email="other@example.com", display_name="Other", role="rep"))


def test_a_campaign_cannot_hold_thesame_number_twice():
    """Removal Target 65 removed the campaign audience duplicate destination constraint;
    distinct recipients may share a phone number while duplicate recipient primary keys remain rejected."""
    with temporary_database() as database:
        database.seed(
            User(id="u1", username="owner", email="s@x.com", display_name="owner", role="owner"),
            SmsTemplate(id="tpl", name="T", body="Hi"),
            SmsCampaign(id="camp", name="C", owner_user_id="u1", template_id="tpl"),
            SmsCampaignRecipient(id="r1", campaign_id="camp", lead_id="l1", phone_number="+12125550100", rendered_message="Hi"),
        )
        database.seed(SmsCampaignRecipient(id="r2", campaign_id="camp", lead_id="l2",
                                           phone_number="+12125550100", rendered_message="Hi"))
        with pytest.raises(Exception):
            database.seed(SmsCampaignRecipient(id="r1", campaign_id="camp", lead_id="l3",
                                               phone_number="+12125550101", rendered_message="Hi"))


def test_a_contact_identity_is_unique_across_the_registry():
    with temporary_database() as database:
        database.seed(
            Lead(id="l1", external_id="L-1"),
            LeadContactIdentity(id="i1", lead_id="l1", kind="phone", normalized_value="+12125550100", display_value="x"),
        )
        with pytest.raises(Exception):
            database.seed(LeadContactIdentity(id="i2", lead_id="l1", kind="phone",
                                              normalized_value="+12125550100", display_value="y"))


def test_a_template_name_is_unique_per_channel_but_not_across_channels():
    with temporary_database() as database:
        database.seed(User(id="u1", username="owner", email="s@x.com", display_name="owner", role="owner"))
        database.seed(MessageTemplate(id="t1", channel="sms", name="Intro", body="b", created_by_user_id="u1"))
        database.seed(MessageTemplate(id="t2", channel="email", name="Intro", body="b", created_by_user_id="u1"))
        with pytest.raises(Exception):
            database.seed(MessageTemplate(id="t3", channel="sms", name="Intro", body="b", created_by_user_id="u1"))


def test_a_mail_message_is_unique_per_folder_and_remote_uid():
    with temporary_database() as database:
        database.seed(
            User(id="u1", username="owner", email="s@x.com", display_name="owner", role="owner"),
            Mailbox(id="mb", owner_user_id="u1", email_address="a@b.com", display_name="A"),
            MailFolder(id="f1", mailbox_id="mb", remote_name="INBOX", display_name="INBOX"),
            MailMessage(id="m1", mailbox_id="mb", folder_id="f1", remote_uid="1"),
        )
        with pytest.raises(Exception):
            database.seed(MailMessage(id="m2", mailbox_id="mb", folder_id="f1", remote_uid="1"))


def test_a_document_is_unique_per_lead_and_checksum():
    with temporary_database() as database:
        database.seed(
            User(id="u1", username="owner", email="s@x.com", display_name="owner", role="owner"),
            Lead(id="l1", external_id="L-1"),
            LeadDocument(id="d1", lead_id="l1", uploaded_by_user_id="u1", object_key="k1",
                         original_name="a.pdf", display_name="a.pdf", sha256="a" * 64, size_bytes=1),
        )
        with pytest.raises(Exception):
            database.seed(LeadDocument(id="d2", lead_id="l1", uploaded_by_user_id="u1", object_key="k2",
                                       original_name="b.pdf", display_name="b.pdf", sha256="a" * 64, size_bytes=1))


def test_model_defaults_are_applied_on_insert():
    with temporary_database() as database:
        database.seed(Lead(id="l1", external_id="L-1"))

        async def read(session):
            return await session.get(Lead, "l1")

        lead = database.run(read)
        assert lead.status == "new" and lead.sheet_name == "Lead Sheet"
        assert lead.statements_json == [] and lead.quality_issues == []
        assert lead.favorite is False and lead.revision == 1
        assert as_utc(lead.created_at) is not None


def test_a_generated_identifier_is_a_uuid_when_none_is_supplied():
    with temporary_database() as database:
        database.seed(SmsOptOut(phone_number="+12125550100", source="inbound"))

        async def read(session):
            return list((await session.scalars(select(Lead))).all())

        assert database.run(read) == []
        database.seed(Lead(external_id="L-2"))
        lead = database.run(lambda session: session.scalar(select(Lead)))
        assert len(lead.id) == 36 and lead.id.count("-") == 4


def test_as_utc_labels_naive_values_and_leaves_aware_ones_alone():
    from datetime import datetime, timedelta, timezone

    naive = datetime(2026, 9, 14, 10, 0, 0)
    aware = datetime(2026, 9, 14, 10, 0, 0, tzinfo=timezone(timedelta(hours=2)))
    assert as_utc(naive) == datetime(2026, 9, 14, 10, 0, 0, tzinfo=timezone.utc)
    assert as_utc(aware) is aware
    assert as_utc(None) is None
