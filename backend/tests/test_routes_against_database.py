"""Route-by-route tests against a real database.

Every test drives one route through the real FastAPI stack, against real DDL and
real SQL, and asserts on both the response and the resulting database state.
Success and failure paths are covered separately.
"""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dbfixtures import TEST_ORGANIZATION, temporary_database, utcnow
from forge_backend.api.dependencies import current_user
from forge_backend.core.config import settings
from forge_backend.core.database import db_session
from forge_backend.main import app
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
    MessageTemplate,
    PhoneClassification,
    Presence,
    SmsCampaign,
    SmsCampaignRecipient,
    SmsOptOut,
    SmsTemplate,
    User,
)

owner = "owner-user"
ADMIN = "admin-user"
REP = "rep-user"


def people():
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return [
        User(id=owner, username="owner", email="owner@example.com", display_name="owner", role="owner", active=True, created_at=base),
        User(id=ADMIN, username="admin", email="admin@example.com", display_name="Admin", role="admin", active=True, created_at=base + timedelta(seconds=1)),
        User(id=REP, username="rep", email="rep@example.com", display_name="Rep One", role="rep", active=True, created_at=base + timedelta(seconds=2)),
    ]


class Harness:
    def __init__(self, client, database, engine_calls):
        self.client = client
        self.db = database
        self.engine_calls = engine_calls

    def scalar(self, statement):
        return self.db.run(lambda session: session.scalar(statement))

    def all(self, statement):
        async def query(session):
            return list((await session.scalars(statement)).all())

        return self.db.run(query)

    def count(self, model):
        return len(self.all(select(model)))


@pytest.fixture()
def api(request, monkeypatch, tmp_path):
    """A live app on a real database, acting as the role named by the marker."""
    role = getattr(request, "param", "owner")
    from forge_backend.api import router as api_router
    from forge_backend.services import campaign_engine

    engine_calls = []
    # Match the current PhoneEngine contract: an SMS success must include the
    # handset acknowledgement used to distinguish acceptance from delivery.
    engine_result = {"value": {"ok": True, "acceptedByPhone": True, "deviceId": "dev-1"}}

    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        engine_calls.append({"method": method, "path": path, "payload": payload, "query": query})
        if path == "/devices" or path == "/refresh-devices":
            return {"ok": True, "devices": [
                {"id": "dev-1", "name": "Phone One", "bluetoothConnectionStatus": "Connected", "selected": True, "sendCount": 0},
                {"id": "dev-2", "name": "Phone Two", "bluetoothConnectionStatus": "Disconnected", "sendCount": 0},
            ]}
        if path == "/health":
            return {"ok": True, "service": "Phone Engine Bridge"}
        return engine_result["value"]

    monkeypatch.setattr(api_router, "phone_request", fake_phone_request)
    monkeypatch.setattr(campaign_engine, "phone_request", fake_phone_request)

    from forge_backend.api import wa_router as wa_router_module
    from forge_backend.services import inbound_sync

    wa_calls = []
    wa_result = {"value": {"id": "wa-test-1", "status": "sent"}, "messages": []}

    async def fake_wa_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        wa_calls.append({"method": method, "path": path, "payload": payload, "query": query})
        if path == "/health":
            return {"ok": True, "connected": True, "hasQr": False}
        if path == "/provider-identity":
            return {"account": "synthetic-fixture-wa-account"}
        if path == "/qr":
            return {"linked": True}
        if path.startswith("/messages"):
            return {"messages": wa_result["messages"]}
        return wa_result["value"]

    monkeypatch.setattr(api_router, "wa_request", fake_wa_request)
    monkeypatch.setattr(wa_router_module, "wa_request", fake_wa_request)
    # POST /wa/refresh-inbound delegates to inbound_sync.sync_inbound_whatsapp,
    # which holds its own `wa_request` import binding -- patching the router
    # module alone (above) doesn't reach it.
    monkeypatch.setattr(inbound_sync, "wa_request", fake_wa_request)

    saved_storage = (settings.storage_backend, settings.storage_local_root, settings.public_base_url)
    settings.storage_backend = "local"
    settings.storage_local_root = str(tmp_path / "storage")
    settings.public_base_url = ""

    with temporary_database() as database:
        for person in people():
            if person.role == "admin":
                person.role = "rep"
            database.seed_identity(person, permissions=("cascade.use", "leads.write", "email.send", "ai.drafts.use", "leads.read", "scanner.use", "scanner.scan", "scanner.review", "scanner.commit", "calls.make", "sms.send", "whatsapp.send", "email.read", "email.connect", "campaigns.manage") if person.id == owner else ("cascade.use", "leads.write", "email.send", "ai.drafts.use", "leads.read", "scanner.use", "scanner.scan", "scanner.review", "scanner.commit", "calls.make", "sms.send", "whatsapp.send", "email.read", "email.connect"))
        actor = {"owner": owner, "admin": ADMIN, "rep": REP}[role]
        # The provider double represents an authenticated bridge for this actor.
        # No global/localhost fallback: the inventory uses the real routing logic.
        from forge_backend.services.bridge_registry import phone_bridges, wa_bridges
        from types import SimpleNamespace
        async def relay_command(path, method, query=None, payload=None, **kwargs):
            return await fake_phone_request(method, path, payload, query, user_id=actor)
        relay = SimpleNamespace(owner_user_id=actor, connection_id="fixture-bridge", send_command=relay_command)
        monkeypatch.setattr(phone_bridges, "connected_relays",
                            lambda *args, user_id=None, **kwargs: [relay] if user_id in (None, actor) else [])

        async def wa_relay_command(path, method, query=None, payload=None, **kwargs):
            return await fake_wa_request(method, path, payload, query, user_id=actor)
        wa_relay = SimpleNamespace(owner_user_id=actor, connection_id="fixture-wa-bridge", send_command=wa_relay_command)
        monkeypatch.setattr(wa_bridges, "connected_relays",
                            lambda *args, user_id=None, **kwargs: [wa_relay] if user_id in (None, actor) else [])

        # Resolved from the request's own session, exactly as the real
        # current_user dependency is, so handlers that mutate the operator row
        # still persist on commit.
        async def override_user(session: AsyncSession = Depends(db_session)):
            user = await session.get(User, actor)
            user._forge_organization_id = TEST_ORGANIZATION
            # This fixture replaces authentication, so it must supply the
            # effective grants that current_user normally resolves from SQL.
            user._forge_permissions = {
                "leads.read", "leads.write", "email.read", "email.send", "email.connect", "calls.make", "sms.send", "whatsapp.send",
                "scanner.use", "scanner.scan", "scanner.review", "scanner.commit", "campaigns.read", "activity.read", "notifications.read", "voice.use", "cascade.use", "ai.drafts.use",
            }
            if role in {"owner", "admin"}:
                user._forge_permissions |= {"campaigns.manage", "organization.manage"}
            return user

        app.dependency_overrides[current_user] = override_user
        app.dependency_overrides[db_session] = database.dependency
        try:
            with TestClient(app) as client:
                harness = Harness(client, database, engine_calls)
                harness.engine_result = engine_result
                harness.wa_calls = wa_calls
                harness.wa_result = wa_result
                yield harness
        finally:
            app.dependency_overrides.clear()
            settings.storage_backend, settings.storage_local_root, settings.public_base_url = saved_storage


# --------------------------------------------------------------------------
# Identity, profile, users
# --------------------------------------------------------------------------

def test_current_user_returns_the_acting_operator(api):
    body = api.client.get("/api/v1/current-user").json()
    assert body == {"id": owner, "username": "owner", "name": "owner", "email": "owner@example.com", "role": "owner"}


def test_profile_update_persists_and_stamps_completion(api):
    response = api.client.post("/api/v1/profile", json={"display_name": "owner Two", "email": "owner.Two@Example.COM"})
    assert response.status_code == 200
    assert response.json()["email"] == "owner.two@example.com"

    stored = api.scalar(select(User).where(User.id == owner))
    assert stored.display_name == "owner Two"
    assert stored.email == "owner.two@example.com"
    assert stored.profile_completed_at is not None


def test_profile_update_rejects_an_email_another_user_already_holds(api):
    response = api.client.post("/api/v1/profile", json={"display_name": "owner", "email": "rep@example.com"})
    assert response.status_code == 409
    assert api.scalar(select(User).where(User.id == owner)).email == "owner@example.com"


@pytest.mark.parametrize("payload", [
    {"display_name": "S", "email": "owner@example.com"},          # display name too short
    {"display_name": "owner", "email": "not-an-email"},           # no @
    {"display_name": "owner", "email": "@example.com"},           # leading @
    {"display_name": "owner", "email": "owner@@example.com"},       # two @
])
def test_profile_update_rejects_invalid_input(api, payload):
    assert api.client.post("/api/v1/profile", json=payload).status_code == 422


def test_listing_users_marks_the_caller_and_hides_deactivated_accounts(api):
    api.db.seed(User(id="gone", username="gone", email="gone@example.com", display_name="Gone", role="rep", active=False))
    rows = api.client.get("/api/v1/users").json()
    assert {row["name"]:row["self"] for row in rows} == {"Admin":False, "Rep One":False, "owner":True}


# --------------------------------------------------------------------------
# Presence
# --------------------------------------------------------------------------

def test_heartbeat_creates_then_updates_a_single_presence_row(api):
    first = api.client.post("/api/v1/presence/heartbeat", json={"state": "online", "current_page": "leads"})
    assert first.status_code == 200 and first.json()["ok"] is True

    api.client.post("/api/v1/presence/heartbeat", json={"state": "on-call", "current_call_id": "call-1"})

    rows = api.all(select(Presence))
    assert len(rows) == 1
    assert rows[0].state == "on-call" and rows[0].current_call_id == "call-1"
    assert rows[0].current_page is None


def test_heartbeat_rejects_an_unknown_presence_state(api):
    assert api.client.post("/api/v1/presence/heartbeat", json={"state": "napping"}).status_code == 422


# --------------------------------------------------------------------------
# Team messaging
# --------------------------------------------------------------------------

# --------------------------------------------------------------------------
# Team attachments
# --------------------------------------------------------------------------

# --------------------------------------------------------------------------
# Message templates
# --------------------------------------------------------------------------

def test_saving_an_sms_template_mirrors_it_into_the_campaign_template_table(api):
    response = api.client.post("/api/v1/templates", json={
        "channel": "sms", "name": " Intro ", "body": "Hi {{name}}", "published": True})
    assert response.status_code == 200
    template_id = response.json()["id"]

    mirrored = api.scalar(select(SmsTemplate).where(SmsTemplate.id == template_id))
    assert mirrored.name == "Intro" and mirrored.active is True


def test_archiving_an_sms_template_deactivates_the_campaign_copy(api):
    created = api.client.post("/api/v1/templates", json={"channel": "sms", "name": "Intro", "body": "Hi", "published": True}).json()
    api.client.post("/api/v1/templates", json={
        "id": created["id"], "channel": "sms", "name": "Intro", "body": "Hi", "published": True, "archived": True})

    assert api.scalar(select(SmsTemplate).where(SmsTemplate.id == created["id"])).active is False


def test_switching_a_template_to_email_deactivates_the_sms_copy_and_keeps_a_subject(api):
    created = api.client.post("/api/v1/templates", json={"channel": "sms", "name": "Intro", "body": "Hi", "published": True}).json()
    updated = api.client.post("/api/v1/templates", json={
        "id": created["id"], "channel": "email", "name": "Intro", "subject": " Hello ", "body": "Hi"}).json()

    assert updated["subject"] == "Hello" and updated["version"] == 2
    assert api.scalar(select(SmsTemplate).where(SmsTemplate.id == created["id"])).active is False


def test_an_sms_template_never_keeps_a_subject(api):
    body = api.client.post("/api/v1/templates", json={"channel": "sms", "name": "Intro", "subject": "ignored", "body": "Hi"}).json()
    assert body["subject"] == ""


def test_a_duplicate_template_name_in_thesame_channel_is_refused(api):
    api.client.post("/api/v1/templates", json={"channel": "sms", "name": "Intro", "body": "Hi"})
    assert api.client.post("/api/v1/templates", json={"channel": "sms", "name": "intro", "body": "Other"}).status_code == 409


def test_an_invalid_template_channel_is_rejected(api):
    assert api.client.post("/api/v1/templates", json={"channel": "fax", "name": "X", "body": "Y"}).status_code == 422


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_a_rep_can_manage_shared_templates(api):
    api.db.seed(
        MessageTemplate(id="t1", channel="sms", name="Live", body="b", published=True, archived=False, created_by_user_id=owner),
        MessageTemplate(id="t2", channel="sms", name="Draft", body="b", published=False, archived=False, created_by_user_id=owner),
        MessageTemplate(id="t3", channel="sms", name="Old", body="b", published=True, archived=True, created_by_user_id=owner),
    )
    assert [row["name"] for row in api.client.get("/api/v1/templates").json()] == ["Draft", "Live"]
    assert api.client.post("/api/v1/templates", json={"channel": "sms", "name": "New", "body": "b"}).status_code == 200


def test_owner_can_include_archived_templates(api):
    api.db.seed(MessageTemplate(id="t3", channel="sms", name="Old", body="b", published=True, archived=True, created_by_user_id=owner))
    assert api.client.get("/api/v1/templates").json() == []
    assert len(api.client.get("/api/v1/templates?include_archived=true").json()) == 1
