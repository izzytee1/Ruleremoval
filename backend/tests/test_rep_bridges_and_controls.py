"""Authenticated PC relay routing and campaign controls."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from dbfixtures import temporary_database, seed_campaign_rows
from forge_backend.models import (
    Lead,
    PhoneMessage,
    SmsOptOut,
    SmsCampaign,
    SmsCampaignRecipient,
    SmsTemplate,
    User,
)
from forge_backend.services import campaign_engine, wa_engine
from forge_backend.services.bridge_registry import wa_bridges
from test_routes_against_database import ADMIN, REP, owner, api  # noqa: F401  (shared fixture)
from test_routes_leads_and_campaigns import lead_with_phone

MOMENT = datetime(2026, 9, 15, 15, tzinfo=timezone.utc)


class FakeSocket:
    def __init__(self):
        self.sent: list[str] = []

    async def send_text(self, text):
        self.sent.append(text)


@pytest.fixture(autouse=True)
def clean_registry():
    wa_bridges.reset()
    yield
    wa_bridges.reset()


# --------------------------------------------------------------------------
# Bridge registration
# --------------------------------------------------------------------------

@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_retired_manual_bridge_registration_is_not_available(api):
    response = api.client.post("/api/v1/bridges", json={"kind": "wa", "token": "r" * 48})
    assert response.status_code in {404, 405}


# --------------------------------------------------------------------------
# Routing: a rep's sends only ever use the rep's own bridge
# --------------------------------------------------------------------------

def test_wa_request_goes_through_the_reps_own_bridge():

    async def scenario():
        socket = FakeSocket()
        from unittest.mock import AsyncMock
        manager = wa_bridges.manager_for(REP)
        manager._socket = socket
        manager.connection_authorized = AsyncMock(return_value=True)
        task = asyncio.ensure_future(wa_engine.wa_request("POST", "/send", {"to": "+12125550100", "message": "hi"}, user_id=REP))
        for _ in range(100):
            if socket.sent:
                break
            await asyncio.sleep(0.01)
        envelope = json.loads(socket.sent[0])
        assert envelope["path"] == "/send" and envelope["body"]["message"] == "hi"
        await manager.dispatch_incoming(json.dumps({"id": envelope["id"], "status": 200, "body": {"id": "wa-1"}}))
        assert await task == {"id": "wa-1"}

    asyncio.run(scenario())


def test_a_rep_without_a_connected_bridge_never_falls_back_to_the_house_account():
    with pytest.raises(wa_engine.WaEngineError, match="isn't connected"):
        asyncio.run(wa_engine.wa_request("POST", "/send", {"to": "+1", "message": "x"}, user_id=REP))


# --------------------------------------------------------------------------
# owner's per-rep switches
# --------------------------------------------------------------------------







def test_command_reps_shows_every_user_with_controls_and_bridges(api):
    rows = api.client.get("/api/v1/command/reps").json()
    rep = next(row for row in rows if row["user_id"] == REP)
    assert rep["bridges"]["wa"] == {**rep["bridges"]["wa"], "connected": False, "linked": None}
    assert rep["online"] is False


def test_removed_bulk_campaign_routes_absent():
    from forge_backend.main import app
    from routeutil import api_v1_routes
    paths = {route.path for route in api_v1_routes(app)}
    assert not any('/blasts/pause' in path or '/blasts/resume' in path for path in paths)
    assert '/api/v1/sms/campaigns/{campaign_id}/state' in paths


# --------------------------------------------------------------------------
# WhatsApp blasts
# --------------------------------------------------------------------------

def wa_campaign_rows(owner=owner):
    users = [User(id=owner, username="owner", email="owner@example.com", display_name="owner", role="owner" if owner != REP else "rep", active=True)]
    if owner != REP:
        users.append(User(id=REP, username="rep", email="rep@example.com", display_name="Rep", role="rep", active=True))
    return [
        *users,
        Lead(id="lead-1", external_id="E-1", company_name="Acme", owner_user_id=owner, status="attempted"),
        SmsTemplate(id="tpl", name="T", body="Hello", active=True),
        SmsCampaign(id="camp", name="Camp", owner_user_id=owner, template_id="tpl", state="running", channel="whatsapp",
                    timezone="UTC", min_delay_seconds=1, max_delay_seconds=1,
                    routing_mode="least_used"),
        SmsCampaignRecipient(id="r1", campaign_id="camp", lead_id="lead-1", phone_number="+12125550100", rendered_message="Hello"),
    ]


def drive_wa(database, monkeypatch, *, connected=True, exists=True):
    calls = []

    async def fake_wa(method, path, payload=None, query=None, authenticated=True, **routing):
        calls.append({"path": path, **routing})
        if path == "/health":
            return {"ok": True, "connected": connected}
        if path.startswith("/check/"):
            return {"exists": exists}
        return {"id": "wa-blast-1", "status": "sent"}

    monkeypatch.setattr(wa_engine, "wa_request", fake_wa)

    async def work(session):
        campaign = await session.get(SmsCampaign, "camp")
        result = await campaign_engine.enqueue_next_recipient(session, campaign, MOMENT)
        await session.commit()
        return result
    return database.run(work), calls


def test_a_whatsapp_blast_goes_out_from_the_owners_own_whatsapp(monkeypatch):
    with temporary_database() as database:
        seed_campaign_rows(database, *wa_campaign_rows(owner=REP))
        result, calls = drive_wa(database, monkeypatch)
        # Retained Rule 13: WhatsApp provider acceptance is recorded as accepted (not confirmed sent).
        assert result["accepted"] is True and result["sent"] is False and result["channel"] == "whatsapp"
        send = next(call for call in calls if call["path"] == "/send")
        assert send["user_id"] == REP
        recipient = database.run(lambda s: s.get(SmsCampaignRecipient, "r1"))
        assert recipient.status == "accepted"
        stored = database.run(lambda s: s.scalar(select(PhoneMessage).where(PhoneMessage.device_id == "whatsapp")))
        assert stored.direction == "outbound" and stored.body == "Hello"


def test_a_whatsapp_blast_waits_while_the_owners_whatsapp_is_offline(monkeypatch):
    with temporary_database() as database:
        seed_campaign_rows(database, *wa_campaign_rows(owner=REP))
        result, calls = drive_wa(database, monkeypatch, connected=False)
        assert result == {"sent": False, "reason": "whatsapp_not_connected"}
        assert not any(call["path"] == "/send" for call in calls)
        assert database.run(lambda s: s.get(SmsCampaignRecipient, "r1")).status == "pending"


def test_a_number_not_on_whatsapp_is_skipped_not_retried(monkeypatch):
    with temporary_database() as database:
        seed_campaign_rows(database, *wa_campaign_rows())
        result, _calls = drive_wa(database, monkeypatch, exists=False)
        assert result["reason"] == "not_on_whatsapp"
        assert database.run(lambda s: s.get(SmsCampaignRecipient, "r1")).failure_reason == "Not on WhatsApp"


def test_campaigns_accept_the_whatsapp_channel(api):
    api.db.seed(SmsTemplate(id="tpl", name="T", body="Hello", active=True))
    response = api.client.post("/api/v1/sms/campaigns", json={"name": "WA blast", "owner_user_id": REP, "template_id": "tpl", "channel": "whatsapp"})
    assert response.status_code == 200
    assert api.scalar(select(SmsCampaign)).channel == "whatsapp"
    listed = api.client.get("/api/v1/command/sms-campaigns").json()
    assert listed[0]["channel"] == "whatsapp"

@pytest.mark.parametrize("api", ["rep", "owner"], indirect=True)
def test_retired_manual_bridge_assignment_is_not_available(api):
    response = api.client.post(f"/api/v1/command/reps/{REP}/bridges", json={"kind": "wa", "token": "a" * 48})
    assert response.status_code in {404, 405}


def test_owner_sends_from_a_reps_own_whatsapp(api, monkeypatch):
    from forge_backend.api import router as api_router

    lead_with_phone(api)
    routed = []

    async def fake_wa(method, path, payload=None, query=None, authenticated=True, **routing):
        routed.append(routing)
        return {"id": "wa-from-rep", "status": "sent"}

    monkeypatch.setattr(api_router, "wa_request", fake_wa)
    # Retained Rule 15: each operator uses their own linked WhatsApp account (cross-user from_user_id refused with 403).
    denied = api.client.post("/api/v1/communications/whatsapp", headers={"Idempotency-Key": "fixture-test_rep_bridges_and_controls-0002-deny"}, json={
        "lead_id": "L-1", "phone_number": "+12125550100", "body": "Hi", "from_user_id": REP})
    assert denied.status_code == 403
    response = api.client.post("/api/v1/communications/whatsapp", headers={"Idempotency-Key": "fixture-test_rep_bridges_and_controls-0002"}, json={
        "lead_id": "L-1", "phone_number": "+12125550100", "body": "Hi", "from_user_id": owner})
    assert response.status_code == 200 and response.json()["from_user_id"] == owner
    assert routed == [{"user_id": owner, "connection_id": None}]


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_a_rep_cannot_send_from_someone_elses_whatsapp(api):
    response = api.client.post("/api/v1/communications/whatsapp", headers={"Idempotency-Key": "fixture-test_rep_bridges_and_controls-0003"}, json={
        "phone_number": "+12125550100", "body": "Hi", "from_user_id": owner})
    assert response.status_code == 403











def test_individual_paused_campaign_keeps_recipient_pending(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    provider = AsyncMock(side_effect=AssertionError("paused campaign must not send"))
    monkeypatch.setattr(wa_engine, "wa_request", provider)
    result = asyncio.run(campaign_engine.enqueue_next_recipient(None, SimpleNamespace(state="paused"), MOMENT))
    assert result == {"sent": False, "reason": "campaign_not_running"}
    provider.assert_not_awaited()


def test_optout_added_after_queueing_blocks_whatsapp_dispatch(monkeypatch):
    with temporary_database() as database:
        seed_campaign_rows(database, *wa_campaign_rows(owner=REP), SmsOptOut(phone_number="+12125550100", source="inbound_reply"))
        result, calls = drive_wa(database, monkeypatch)
        assert result["sent"] is False
        assert not any(call["path"] == "/send" for call in calls)
        assert database.run(lambda s: s.get(SmsCampaignRecipient, "r1")).status == "skipped"


@pytest.mark.parametrize("revocation", ["inactive_membership"])
def test_queued_campaign_rechecks_owner_and_recipient_before_provider(monkeypatch, revocation):
    from dbfixtures import TEST_ORGANIZATION
    from forge_backend.models import OrganizationMembership

    with temporary_database() as database:
        seed_campaign_rows(database, *wa_campaign_rows(owner=REP))

        async def revoke(session):
            member = await session.get(OrganizationMembership, (TEST_ORGANIZATION, REP))
            member.active = False
            await session.commit()

        database.run(revoke)
        result, calls = drive_wa(database, monkeypatch)
        assert result["sent"] is False and result["reason"] == "permission_denied"
        assert calls == []
        recipient = database.run(lambda session: session.get(SmsCampaignRecipient, "r1"))
        assert recipient.status == "pending" and recipient.attempt_count == 0


def test_phone_relay_refuses_legacy_house_token(monkeypatch):
    from unittest.mock import AsyncMock
    from forge_backend.services import bridge_registry
    from forge_backend.services.phone_relay import PhoneRelayManager
    socket = AsyncMock()
    socket.headers = {"x-phone-engine-token": "fixture"}
    asyncio.run(bridge_registry.serve_relay(socket, "phone"))
    socket.close.assert_awaited_once_with(code=4401)
    socket.accept.assert_not_awaited()
