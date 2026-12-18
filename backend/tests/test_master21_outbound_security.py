"""Regression tests for organization pause and recipient-level dispatch protection."""
from unittest.mock import Mock

import pytest

from forge_backend.api import router as api_router
from forge_backend.models import EmailOptOut, SmsOptOut
from test_routes_against_database import REP, owner, api  # noqa: F401
from test_routes_communications import mailbox
from test_routes_leads_and_campaigns import lead_with_phone


@pytest.mark.parametrize("api", ["owner", "rep"], indirect=True)
def test_removed_global_pause_cannot_block_manual_jobs(api, monkeypatch):
    address = mailbox(api)
    lead_with_phone(api)
    send = Mock(return_value="<synthetic@example.test>")
    monkeypatch.setattr(api_router, "send_email", send)
    url = "/api/v1/command/sending-policy"
    assert api.client.get(url).status_code == 404
    assert api.client.put(url, json={"outbound_paused": True}).status_code == 404
    payload = {"device_id": "dev-1", "phone_number": "+12125550100", "body": "Test"}
    result = api.client.post("/api/v1/communications/sms", json=payload, headers={"Idempotency-Key":"policy-removed-sms-001"})
    assert result.status_code == 200 and result.json()["accepted_by_phone"] is True
    result = api.client.post("/api/v1/communications/email/send", json={"from_mailbox":address,"to":"l-1@example.com","body":"Test"},
                             headers={"Idempotency-Key":"policy-removed-email-001"})
    assert result.status_code == 200 and result.json()["accepted"] is True
    send.assert_called_once()


@pytest.mark.parametrize("multipart", [False, True])
@pytest.mark.parametrize("field", ["to", "cc", "bcc"])
def test_email_blocks_optout_in_any_envelope_field(api, monkeypatch, multipart, field):
    address = mailbox(api)
    api.db.seed(EmailOptOut(email_address="blocked@example.test", source="inbound"))
    send = Mock(return_value="<synthetic@example.test>")
    monkeypatch.setattr(api_router, "send_email", send)
    payload = {"from_mailbox": address, "to": "allowed@example.test", "body": "Test"}
    payload[field] = "Allowed <second@example.test>, Opted Out <BLOCKED@example.test>"
    if multipart:
        response = api.client.post("/api/v1/communications/email/send-multipart", headers={"Idempotency-Key": "fixture-test_master21_outbound_security-0003"}, files={key: (None, value) for key, value in payload.items()})
    else:
        response = api.client.post("/api/v1/communications/email/send", headers={"Idempotency-Key": "fixture-test_master21_outbound_security-0004"}, json=payload)
    assert response.status_code == 422, response.text
    assert "unsubscribed" in response.json()["detail"]
    send.assert_not_called()


def test_whatsapp_honors_recorded_phone_optout(api):
    api.db.seed(SmsOptOut(phone_number="+12125550100", source="inbound_reply"))
    response = api.client.post("/api/v1/communications/whatsapp", headers={"Idempotency-Key": "fixture-test_master21_outbound_security-0005"}, json={"phone_number": "212-555-0100", "body": "Test"})
    assert response.status_code == 422
    assert not any(call["path"] == "/send" for call in api.wa_calls)


@pytest.mark.parametrize("api", ["rep"], indirect=True)
@pytest.mark.parametrize("channel", ["call", "sms", "whatsapp"])
@pytest.mark.parametrize("supply_own_lead", [False, True])
def test_phone_destination_cannot_bypass_explicit_owner_lead_privacy(api, channel, supply_own_lead):
    from forge_backend.models import Organization
    from dbfixtures import TEST_ORGANIZATION
    async def protect_owner_leads(db):
        org = await db.get(Organization, TEST_ORGANIZATION)
        org.owner_leads_private = True
        await db.commit()
    api.db.run(protect_owner_leads)
    lead_with_phone(api, "L-1", "+12125550100", owner=owner)
    lead_with_phone(api, "L-2", "+12125550101", owner=REP)
    payload = {"phone_number": "212-555-0100"}
    if supply_own_lead:
        payload["lead_id"] = "L-2"
    if channel in {"call", "sms"}:
        payload["device_id"] = "dev-1"
    if channel != "call":
        payload["body"] = "Test"
    path = "/communications/calls/start" if channel == "call" else "/communications/" + channel
    response = api.client.post("/api/v1" + path, json=payload)
    assert response.status_code == 404
    assert not any(call["path"] in {"/call", "/send-sms"} for call in api.engine_calls)
    assert not any(call["path"] == "/send" for call in api.wa_calls)
