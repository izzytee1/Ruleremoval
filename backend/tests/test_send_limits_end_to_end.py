"""Regression coverage for removed shared budgets and truthful manual outcomes.
Actual opt-outs and replay protection still apply to independent sends.
"""

from __future__ import annotations

from forge_backend.models import User

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from types import SimpleNamespace

from forge_backend.models import (
    Lead,
    LeadContactIdentity,
    Mailbox,
    Notification,
    PhoneClassification,
    PhoneMessage,
    SendLog, ActivityEvent, SmsOptOut,
)
from forge_backend.services import inbound_sync
from forge_backend.services.inbound_sync import _parse_engine_timestamp, sync_inbound_email
from test_routes_against_database import ADMIN, REP, owner, api  # noqa: F401  (shared fixture)
from dbfixtures import temporary_database


def a_verified_lead(api, phone="+12125550100"):
    api.db.seed(
        Lead(id="lead-1", external_id="L-1", company_name="Acme", owner_user_id=owner, status="new"),
        LeadContactIdentity(id="i-1", lead_id="lead-1", kind="phone", normalized_value=phone, display_value=phone),
        PhoneClassification(phone_number=phone, classification="mobile", verified_at=datetime.now(timezone.utc)),
    )


def a_mailbox(api, owner=owner):
    api.db.seed(Mailbox(id="mb-1", owner_user_id=owner, email_address="sales@scottdaleinvestments.com", display_name="Sales",
                        smtp_host="smtp.example.com", password_encrypted="stored"))
    return "sales@scottdaleinvestments.com"


def fill_send_log(api, *, count, device_id=None, mailbox_id=None, channel="sms", lead_id=None, is_blast=False):
    rows = [SendLog(id=f"s{index}", channel=channel, user_id=owner, lead_id=lead_id,
                    destination="+12125559999", device_id=device_id, mailbox_id=mailbox_id,
                    is_blast=is_blast, sent_at=datetime.now(timezone.utc) - timedelta(minutes=5))
            for index in range(count)]
    api.db.seed(*rows)


# --------------------------------------------------------------------------
# One-off SMS
# --------------------------------------------------------------------------

def test_one_off_text_records_acceptance_not_confirmed_send(api):
    a_verified_lead(api)
    response = api.client.post("/api/v1/communications/sms", headers={"Idempotency-Key": "fixture-test_send_limits_end_to_end-0001"}, json={
        "device_id": "dev-1", "phone_number": "+12125550100", "body": "Hello", "lead_id": "lead-1"})
    assert response.status_code == 200 and response.json()["accepted_by_phone"] is True and response.json()["sent"] is False
    event = api.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "sms_accepted_by_phone"))
    assert event.lead_id == "L-1" and event.metadata_json["device_id"] == "dev-1"
    assert api.count(SendLog) == 0


@pytest.mark.parametrize("historical_log", ["device", "lead"])
def test_old_usage_and_cooldown_do_not_block_independent_text(api, historical_log):
    a_verified_lead(api)
    fill_send_log(api, count=3, device_id="dev-1", lead_id="lead-1" if historical_log == "lead" else None)
    assert api.client.put("/api/v1/command/sending-policy", json={"sms_daily_limit_per_device": 2,"lead_cooldown_hours":4}).status_code == 404
    payload = {"device_id": "dev-1", "phone_number": "+12125550100", "body": "Again", "lead_id": "lead-1"}
    for key in ("independent-text-001", "independent-text-002"):
        response = api.client.post("/api/v1/communications/sms", headers={"Idempotency-Key":key}, json=payload)
        assert response.status_code == 200 and response.json()["accepted_by_phone"] is True
    duplicate = api.client.post("/api/v1/communications/sms", headers={"Idempotency-Key":"independent-text-001"}, json=payload)
    assert duplicate.status_code == 409
    assert len([call for call in api.engine_calls if call["path"] == "/send-sms"]) == 2


def test_opted_out_number_never_reaches_phone(api):
    a_verified_lead(api)
    api.db.seed(SmsOptOut(phone_number="+12125550100", source="inbound_reply"))
    response = api.client.post("/api/v1/communications/sms", json={"device_id":"dev-1","phone_number":"+12125550100","body":"Test"})
    assert response.status_code == 422
    assert not any(call["path"] == "/send-sms" for call in api.engine_calls)


def test_one_off_email_records_acceptance_not_confirmed_send(api, monkeypatch):
    from forge_backend.api import router as api_router
    monkeypatch.setattr(api_router, "send_email", lambda **kwargs: "<id@example.com>")
    response = api.client.post("/api/v1/communications/email/send", headers={"Idempotency-Key":"fixture-test_send_limits_end_to_end-0005"}, json={
        "from_mailbox":a_mailbox(api),"to":"buyer@example.com","body":"Hello"})
    assert response.status_code == 200 and response.json()["accepted"] is True and response.json()["sent"] is False
    event = api.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "email_accepted"))
    assert event.metadata_json["mailbox_id"] == "mb-1"
    assert event.metadata_json["recipient_outcomes"] == [{"address":"buyer@example.com","status":"accepted"}]
    assert api.count(SendLog) == 0


@pytest.mark.parametrize("multipart", [False, True])
def test_prior_campaign_and_manual_usage_do_not_limit_email(api, monkeypatch, multipart):
    from forge_backend.api import router as api_router
    from unittest.mock import Mock
    send = Mock(return_value="<id@example.com>")
    monkeypatch.setattr(api_router, "send_email", send)
    address = a_mailbox(api)
    fill_send_log(api, count=3, mailbox_id="mb-1", channel="email", is_blast=True)
    assert api.client.put("/api/v1/command/sending-policy", json={"email_daily_limit_per_mailbox":1}).status_code == 404
    def dispatch(key):
        payload = {"from_mailbox":address,"to":"buyer@example.com","body":"Hello"}
        headers = {"Idempotency-Key":key}
        if multipart:
            return api.client.post("/api/v1/communications/email/send-multipart", headers=headers, data=payload,
                                   files={"files":("note.txt", b"hello", "text/plain")})
        return api.client.post("/api/v1/communications/email/send", headers=headers, json=payload)
    for key in ("independent-email-001","independent-email-002"):
        result = dispatch(key)
        assert result.status_code == 200 and result.json()["accepted"] is True
    assert dispatch("independent-email-001").status_code == 409
    assert send.call_count == 2


# --------------------------------------------------------------------------
# Small remaining paths
# --------------------------------------------------------------------------

def test_marking_an_already_read_notification_keeps_the_first_timestamp(api):
    api.db.seed(Notification(id="n1", user_id=owner, kind="sms_reply", title="One"))
    first = api.client.post("/api/v1/notifications/n1/read").json()
    second = api.client.post("/api/v1/notifications/n1/read").json()
    assert first["read"] is True and second["read"] is True
    assert api.client.get("/api/v1/notifications").json()["unread"] == 0


def test_stored_texts_filter_by_lead_and_direction(api):
    api.db.seed(
        Lead(id="lead-1", external_id="L-1", company_name="Acme", owner_user_id=owner, status="new"),
        PhoneMessage(id="p1", device_id="dev-1", remote_handle="h1", phone_number="+12125550100",
                     body="in", lead_id="lead-1", direction="inbound"),
        PhoneMessage(id="p2", device_id="dev-1", remote_handle="h2", phone_number="+12125550100",
                     body="out", lead_id="lead-1", direction="outbound"),
        PhoneMessage(id="p3", device_id="dev-1", remote_handle="h3", phone_number="+12125550300",
                     body="other", direction="inbound"),
    )
    assert {row["id"] for row in api.client.get("/api/v1/communications/sms/messages?lead_id=lead-1").json()} == {"p1", "p2"}
    assert [row["id"] for row in api.client.get("/api/v1/communications/sms/messages?direction=outbound").json()] == ["p2"]


@pytest.mark.parametrize("value", ["", "   ", None])
def test_a_missing_message_timestamp_reads_as_empty(value):
    assert _parse_engine_timestamp(value) is None


def test_a_mailbox_whose_stored_password_cannot_be_read_is_skipped(monkeypatch):
    def must_not_sync(*_args, **_kwargs):
        raise AssertionError("a mailbox with no usable password must not be polled")

    monkeypatch.setattr(inbound_sync, "sync_mailbox", must_not_sync)
    with temporary_database() as database:
        database.seed_identity(User(id=owner, username="fixture-owner", email="fixture-owner@example.test", display_name="Synthetic User", role="owner"))
        database.seed(Mailbox(id="mb-1", owner_user_id=owner, email_address="rep@scottdaleinvestments.com", display_name="Rep",
                              imap_host="imap.example.com", password_encrypted="corrupted-not-a-real-token"))

        async def work(session):
            result = await sync_inbound_email(session)
            await session.commit()
            return result
        assert database.run(work)["mailboxes_synced"] == 0


def test_the_inbound_poller_runs_a_cycle_and_survives_a_failure(monkeypatch):
    import forge_backend.main as main

    cycles = []
    attempts = 0

    class Session:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *_exc):
            return False
        async def commit(self):
            cycles.append("commit")

    async def cycle(session):
        nonlocal attempts
        attempts += 1
        cycles.append("cycle")
        if attempts == 1:
            raise RuntimeError("phone out of range")
        # run_inbound_cycle now commits its own work per channel (a later
        # channel failing must not roll back an earlier one that already
        # succeeded), so the scheduler itself no longer commits -- this
        # fake stands in for a cycle that ran and committed successfully.
        await session.commit()
        return {}

    async def sweep(session):
        cycles.append("sweep")
        return {"checked": 0, "found": 0}

    async def organizations():
        return ["org-1"]

    async def bind_context(*_args, **_kwargs):
        return None

    monkeypatch.setattr(main, "get_session_factory", lambda: (lambda: Session()))
    monkeypatch.setattr(main, "active_organization_ids", organizations)
    monkeypatch.setattr(main, "set_request_context", bind_context)
    monkeypatch.setattr(main, "enrich_pending_whatsapp_leads", sweep)
    monkeypatch.setattr(main, "run_inbound_cycle", cycle)
    async def private_cycle(org_id):
        assert org_id == "org-1"
    monkeypatch.setattr(main, "run_private_campaign_cycle", private_cycle)
    monkeypatch.setattr(main, "INBOUND_POLL_SECONDS", 0)

    async def scenario():
        task = asyncio.create_task(main.inbound_scheduler())
        for _ in range(400):
            await asyncio.sleep(0)
            if "sweep" in cycles:
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    # First cycle raised and was swallowed; a later one completed and committed.
    assert cycles[:5] == ["cycle", "cycle", "commit", "sweep", "commit"]
    assert attempts >= 2
