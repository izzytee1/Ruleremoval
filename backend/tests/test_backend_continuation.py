"""Synthetic regression tests for the continuation branch.

No real provider credentials, network calls, or production data.
"""
import asyncio
from unittest.mock import AsyncMock, MagicMock
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select
from fastapi import HTTPException

from forge_backend.services import email_transport, mail_autoconnect, phone_engine
from forge_backend.services.outbound_reservations import operation_key, reserve_outbound_send
from forge_backend.models import ActivityEvent, EmailCampaignRecipient, OutboundReservation, Mailbox, MailFolder, MailMessage, Lead, Notification
from forge_backend.api import router
from test_email_campaigns import setup, create, add, BASE
from test_routes_against_database import api, owner  # noqa: F401


def test_email_envelope_deduplicates_without_disclosing_bcc(monkeypatch):
    connection = MagicMock()
    smtp = connection.__enter__.return_value
    smtp.send_message.return_value = {}
    monkeypatch.setattr(email_transport.smtplib, "SMTP_SSL", lambda *a, **k: connection)
    email_transport.send_email(
        sender_name="Synthetic", sender_address="fixture@example.test",
        to="Primary <primary@example.test>", cc="PRIMARY@example.test, another@example.test",
        bcc="Another@example.test, hidden@example.test", subject="Synthetic", body="Synthetic",
        smtp_host="smtp.example.test", smtp_port=465, smtp_use_tls=False,
        smtp_username="fixture", smtp_password="synthetic")
    message = smtp.send_message.call_args.args[0]
    assert "Bcc" not in message
    assert smtp.send_message.call_args.kwargs["to_addrs"] == [
        "primary@example.test", "another@example.test", "hidden@example.test"
    ]
    assert "hidden@example.test" not in str(message)


def test_invalid_email_headers_are_rejected_before_provider(monkeypatch):
    monkeypatch.setattr(email_transport.smtplib, "SMTP_SSL", lambda *a, **k: pytest.fail("Provider reached"))
    with pytest.raises(email_transport.EmailRejected):
        email_transport.send_email(
            sender_name="Synthetic", sender_address="fixture@example.test", to="recipient@example.test",
            cc=None, bcc=None, subject="Bad\r\nBcc: unintended@example.test", body="Synthetic",
            smtp_host="smtp.example.test", smtp_port=465, smtp_use_tls=False,
            smtp_username="fixture", smtp_password="synthetic")
    with pytest.raises(email_transport.EmailRejected):
        email_transport.recipient_addresses("valid@example.test", bcc="not-an-address")


def test_send_only_connection_verifies_smtp_without_imap(monkeypatch):
    smtp = MagicMock(return_value=True)
    monkeypatch.setattr(mail_autoconnect, "_try_smtp_login", smtp)
    monkeypatch.setattr(mail_autoconnect, "_try_imap_login", lambda *a: pytest.fail("Send-only account used IMAP"))
    result = mail_autoconnect.autoconnect("fixture@example.test", "synthetic", "ionos", send_only=True)
    assert result.imap_host == ""
    assert result.smtp_host == "smtp.ionos.com"
    smtp.assert_called_once_with("smtp.ionos.com", 465, "fixture@example.test", "synthetic", False)


@pytest.mark.parametrize("kind,exception,code,recorded", [
    ("failed", email_transport.EmailRejected("Synthetic rejection"), 422, True),
    ("partial", email_transport.EmailPartialDelivery({"refused@example.test": (550, b"synthetic")}, "<synthetic@example.test>"), 409, True),
    ("unknown", email_transport.EmailTransportError("Synthetic lost acknowledgment"), 503, False),
])
def test_work_email_failure_records_outcome_without_claiming_delivery(monkeypatch, kind, exception, code, recorded):
    db = SimpleNamespace(rollback=AsyncMock(), commit=AsyncMock(), add=MagicMock())
    finish = AsyncMock()
    monkeypatch.setattr(router, "finish_manual_send", finish)
    error = asyncio.run(router.manual_email_failure(
        db, exception, "synthetic-key", work_context={"mailbox_id": "work-mailbox", "actor_user_id": "actor", "lead_id": None,
                                     "recipients": ["ok@example.test", "refused@example.test"]}))
    assert error.status_code == code
    assert finish.await_count == int(recorded)
    db.commit.assert_awaited_once()
    event = db.add.call_args.args[0]
    assert event.event_type == f"email_{kind}"
    assert event.metadata_json["outcome"] == kind
    assert "synthetic-key" not in str(event.metadata_json)
    outcomes = {item["address"]: item["status"] for item in event.metadata_json["recipient_outcomes"]}
    assert outcomes == ({"ok@example.test": "accepted", "refused@example.test": "failed"}
                        if kind == "partial" else {"ok@example.test": kind, "refused@example.test": kind})


def test_private_failure_does_not_create_shared_history(monkeypatch):
    db = SimpleNamespace(rollback=AsyncMock(), commit=AsyncMock(), add=MagicMock())
    finish = AsyncMock()
    monkeypatch.setattr(router, "finish_manual_send", finish)
    result = asyncio.run(router.manual_email_failure(db, email_transport.EmailRejected("Synthetic"), "opaque", private=True))
    assert result.status_code == 422
    finish.assert_awaited_once()
    db.add.assert_not_called()


@pytest.mark.parametrize("path,status", [
    ("/send-sms", {"ok": True, "acceptedByPhone": True, "deviceId": "other"}),
    ("/call", {"ok": True, "deviceId": "other"}),
    ("/answer", {"ok": True, "deviceId": "other"}),
    ("/decline", {"ok": True}),
    ("/answer", {}),
    ("/decline", {"ok": True, "deviceId": "selected", "outcomeUnknown": True}),
    ("/send-sms", {"ok": False, "outcomeUnknown": True}),
])
def test_exact_handset_requires_matching_acknowledgment(path, status):
    with pytest.raises(phone_engine.PhoneEngineError):
        phone_engine.validate_phone_response("POST", path, status, device_id="selected")
    confirmed = {"ok": True, "deviceId": "selected", "acceptedByPhone": True}
    assert phone_engine.validate_phone_response("POST", path, confirmed, device_id="selected") == confirmed


@pytest.mark.parametrize("definitive", [True, False])
def test_failed_manual_phone_operations_distinguish_no_send_from_unknown(monkeypatch, definitive):
    db = SimpleNamespace(commit=AsyncMock(), add=MagicMock())
    finish = AsyncMock()
    monkeypatch.setattr(router, "finish_manual_send", finish)
    result = asyncio.run(router.manual_phone_failure(
        db, SimpleNamespace(id="actor"), channel="sms", lead=None, device_id="phone",
        send_key="key", definitive=definitive, detail="Synthetic failure"))
    assert finish.await_count == int(definitive)
    db.commit.assert_awaited_once()
    event = db.add.call_args.args[0]
    assert event.event_type == ("sms_failed" if definitive else "sms_unknown")
    if not definitive:
        assert "Check its status before retrying" in result


def test_email_stop_preserves_uncertain_reservation(api):
    setup(api)
    campaign_id = create(api)
    assert add(api, campaign_id).json()["accepted"] == 1
    assert add(api, campaign_id).json()["accepted"] == 1
    async def reserve(db):
        recipients = (await db.scalars(select(EmailCampaignRecipient).where(
            EmailCampaignRecipient.campaign_id == campaign_id).order_by(EmailCampaignRecipient.id))).all()
        assert len(recipients) == 2
        first, second = recipients
        assert await reserve_outbound_send(db, key=operation_key("campaign", first.id, "email"),
            channel="email", scope="campaign", parent_id=campaign_id, item_id=first.id)
        return first.id, second.id
    uncertain, untouched = api.db.run(reserve)
    response = api.client.post(f"{BASE}/{campaign_id}/state", json={"action": "stop"})
    assert response.status_code == 200, response.text
    assert api.scalar(select(EmailCampaignRecipient).where(EmailCampaignRecipient.id == uncertain)).status == "uncertain"
    assert api.scalar(select(EmailCampaignRecipient).where(EmailCampaignRecipient.id == untouched)).status == "cancelled"
    assert api.scalar(select(OutboundReservation).where(
        OutboundReservation.item_id == uncertain)).state == "reserved"


def test_work_draft_and_failed_send_survive_intentional_retry(api, monkeypatch):
    if not api.db._admin_url:
        pytest.skip("Durable manual-send reservation requires isolated PostgreSQL")
    setup(api)
    url = "/api/v1/communications/email/drafts"
    draft = api.client.post(url, json={"mailbox_id": "mb1", "to": ["jane@example.com"],
                                      "subject": "Synthetic draft", "body": "Preserve this draft"})
    assert draft.status_code == 200, draft.text
    original = draft.json()
    # A send-only/no-provider-Drafts mailbox has a real local draft folder.
    stored = api.scalar(select(MailMessage).where(MailMessage.id == original["id"]))
    assert stored.inbound_processed_at is not None
    folder = api.scalar(select(MailFolder).where(MailFolder.id == stored.folder_id))
    assert folder.remote_name.startswith("local-drafts-")
    # Simulated definitive failure; same identity cannot be accidentally replayed.
    calls = []
    def rejected(**kwargs):
        calls.append(kwargs)
        raise email_transport.EmailRejected("Synthetic rejection")
    monkeypatch.setattr(router, "decrypt_secret", lambda _: "synthetic")
    monkeypatch.setattr(router, "send_email", rejected)
    payload = {"from_mailbox": "SENDER@SCOTTDALEINVESTMENTS.COM", "to": "jane@example.com",
               "subject": "Synthetic draft", "body": "Preserve this draft", "track": False, "lead_id": "lead1"}
    key = uuid4().hex
    send = "/api/v1/communications/email/send"
    response = api.client.post(send, json=payload, headers={"Idempotency-Key": key})
    assert response.status_code == 422, response.text
    assert api.client.post(send, json=payload, headers={"Idempotency-Key": key}).status_code == 409
    assert len(calls) == 1
    # Intentional fresh retry succeeds without changing the saved draft.
    def accepted(**kwargs):
        calls.append(kwargs)
        return "<synthetic-retry@example.test>"
    monkeypatch.setattr(router, "send_email", accepted)
    response = api.client.post(send, json=payload, headers={"Idempotency-Key": uuid4().hex})
    assert response.status_code == 200, response.text
    assert response.json()["accepted"] is True and response.json()["sent"] is False
    assert len(calls) == 2
    stored = api.scalar(select(MailMessage).where(MailMessage.id == original["id"]))
    assert stored.body_text == "Preserve this draft"
    edit = api.client.post(url, json={"mailbox_id": "mb1", "draft_id": original["id"], "expected_saved_at": original["saved_at"], "body": "Retry later"})
    assert edit.status_code == 200, edit.text
    assert api.count(MailMessage) == 1
    assert api.client.post(url, json={"mailbox_id": "mb1", "draft_id": original["id"], "expected_saved_at": original["saved_at"], "body": "Stale"}).status_code == 409


def test_inbound_work_email_does_not_process_sent_or_draft_as_reply(api):
    from forge_backend.services.inbound_sync import process_mail_messages
    setup(api)
    api.db.seed(
        MailFolder(id="inbox", mailbox_id="mb1", remote_name="INBOX", display_name="Inbox"),
        MailFolder(id="sent", mailbox_id="mb1", remote_name="Sent", display_name="Sent"),
        MailFolder(id="drafts", mailbox_id="mb1", remote_name="Drafts", display_name="Drafts"),
        Mailbox(id="private", owner_user_id=owner, email_address="hidden@example.test", display_name="Private"),
        MailFolder(id="private-inbox", mailbox_id="private", remote_name="INBOX", display_name="Inbox"),
    )
    api.db.seed(
        MailMessage(id="reply", mailbox_id="mb1", folder_id="inbox", remote_uid="1:1",
                    sender_json={"address": "jane@example.com"}, body_text="Please call me"),
        MailMessage(id="sent-copy", mailbox_id="mb1", folder_id="sent", remote_uid="1:2",
                    message_id="<synthetic-outgoing@example.test>", sender_json={"address": "jane@example.com"},
                    recipients_json={"to": [{"address": "jane@example.com"}]}, body_text="unsubscribe"),
        MailMessage(id="saved-draft", mailbox_id="mb1", folder_id="drafts", remote_uid="local-draft-fixture",
                    sender_json={"address": "jane@example.com"}, body_text="unsubscribe"),
        MailMessage(id="private-copy", mailbox_id="private", folder_id="private-inbox", remote_uid="1:4",
                    sender_json={"address": "jane@example.com"}, body_text="unsubscribe"),
    )
    async def process(db):
        result = await process_mail_messages(db)
        await db.commit()
        return result
    result = api.db.run(process)
    assert result == {"processed": 3, "matched": 1, "bounced": 0}
    lead = api.scalar(select(Lead).where(Lead.id == "lead1"))
    assert lead.status == "engaging" and not lead.unsubscribed
    assert api.scalar(select(MailMessage).where(MailMessage.id == "sent-copy")).lead_id == "lead1"
    assert api.scalar(select(MailMessage).where(MailMessage.id == "saved-draft")).inbound_processed_at is not None
    assert api.scalar(select(MailMessage).where(MailMessage.id == "private-copy")).inbound_processed_at is None
    assert api.count(Notification) == 1
    assert api.db.run(process) == {"processed": 0, "matched": 0, "bounced": 0}


def test_duplicate_case_variant_sender_never_dispatches(api, monkeypatch):
    setup(api)
    api.db.seed(Mailbox(id="mb2", owner_user_id=owner, email_address="Sender@scottdaleinvestments.com",
                        display_name="Ambiguous duplicate", enabled=True))
    monkeypatch.setattr(router, "send_email", lambda **kw: pytest.fail("Ambiguous mailbox reached SMTP"))
    response = api.client.post("/api/v1/communications/email/send", json={
        "from_mailbox": "sender@scottdaleinvestments.com", "to": "jane@example.com",
        "body": "Synthetic", "track": False})
    assert response.status_code == 409, response.text

    monkeypatch.setattr(router, "autoconnect", lambda *args, **kwargs: pytest.fail("Ambiguous reconnect reached provider"))
    response = api.client.post("/api/v1/mailboxes/connect", json={
        "email_address": "sender@scottdaleinvestments.com", "password": "synthetic"})
    assert response.status_code == 409, response.text


def test_phone_inventory_retains_reachable_bridge_and_reports_total_failure(monkeypatch):
    from forge_backend.services import campaign_engine
    from forge_backend.services.bridge_registry import phone_bridges
    relays = [SimpleNamespace(owner_user_id="actor", connection_id="one"),
              SimpleNamespace(owner_user_id="actor", connection_id="two")]
    monkeypatch.setattr(phone_bridges, "connected_relays", lambda **kw: relays)

    async def read(method, path, **routing):
        if routing["connection_id"] == "one":
            return {"ok": False, "error": "Synthetic disconnect"}
        return {"ok": True, "devices": [{"id": "second", "bluetoothConnectionStatus": "Connected"}]}
    monkeypatch.setattr(campaign_engine, "phone_request", read)
    assert [d["id"] for d in asyncio.run(campaign_engine.get_phone_devices())] == ["second"]

    async def broken(*args, **kwargs):
        return {"ok": True, "devices": None}
    monkeypatch.setattr(campaign_engine, "phone_request", broken)
    with pytest.raises(phone_engine.PhoneEngineError, match="inventory is unavailable"):
        asyncio.run(campaign_engine.get_phone_devices())
    relays.clear()
    assert asyncio.run(campaign_engine.get_phone_devices()) == []


def test_phone_inventory_failure_prevents_dispatch_as_definitive(monkeypatch):
    from forge_backend.services import campaign_engine
    monkeypatch.setattr(campaign_engine, "get_phone_devices",
                        AsyncMock(side_effect=phone_engine.PhoneEngineError("Synthetic outage")))
    with pytest.raises(phone_engine.PhoneRouteUnavailable, match="Synthetic outage"):
        asyncio.run(phone_engine.phone_request("POST", "/send-sms",
                    {"phone": "+12125550100", "message": "Synthetic", "deviceMode": "device:phone"},
                    user_id="actor"))


@pytest.mark.parametrize("channel", ["calls/start", "sms"])
def test_phone_explicit_lead_must_match_known_recipient(api, channel):
    from test_routes_leads_and_campaigns import lead_with_phone
    lead = lead_with_phone(api, "A", "+12125550100")
    lead_with_phone(api, "B", "+12125550101")
    payload = {"device_id": "dev-1", "phone_number": "+12125550101", "lead_id": lead}
    if channel == "sms":
        payload["body"] = "Synthetic"
    url = "/api/v1/communications/" + channel
    assert api.client.post(url, json=payload, headers={"Idempotency-Key": uuid4().hex}).status_code == 422
    payload["lead_id"] = "missing"
    assert api.client.post(url, json=payload, headers={"Idempotency-Key": uuid4().hex}).status_code == 404
    assert api.engine_calls == []
