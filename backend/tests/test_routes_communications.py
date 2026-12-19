"""Communication, mail, tracking, and command routes against a real database."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from dbfixtures import utcnow
from forge_backend.api.router import _mail_folder_kind
from forge_backend.models import (
    ActivityEvent,
    CallRecording,
    CallSession,
    CallTranscript,
    EmailOptOut,
    EmailTracking,
    Lead,
    LeadContactIdentity,
    MailFolder,
    MailMessage,
    Mailbox,
    PhoneClassification,
    SmsCampaign,
    SmsCampaignRecipient,
    SmsOptOut,
    SmsTemplate,
)
from test_routes_against_database import ADMIN, REP, owner, api  # noqa: F401  (fixture import)
from test_routes_leads_and_campaigns import lead_with_phone, verified_mobile


def test_custom_mail_folder_is_not_treated_as_archive():
    folder = MailFolder(mailbox_id="mb-1", remote_name="Projects", display_name="Projects")
    assert _mail_folder_kind(folder) == "other"


# --------------------------------------------------------------------------
# Devices
# --------------------------------------------------------------------------

def test_communication_devices_returns_only_connected_phones(api):
    rows = api.client.get("/api/v1/communications/devices").json()
    assert [row["id"] for row in rows] == ["dev-1"]
    assert rows[0]["name"] == "Phone One" and rows[0]["selected"] is True
    assert api.engine_calls[-1]["path"] == "/refresh-devices"


def test_command_devices_returns_every_known_phone(api):
    rows = api.client.get("/api/v1/command/devices").json()
    assert {row["id"] for row in rows} == {"dev-1", "dev-2"}
    assert [row["connected"] for row in rows] == [True, False]


def test_an_unreachable_engine_makes_the_device_routes_unavailable(api, monkeypatch):
    from forge_backend.api import router as api_router
    from forge_backend.services import campaign_engine, phone_engine

    async def down(*_args, **_kwargs):
        raise phone_engine.PhoneEngineError("Phone engine is unavailable")

    monkeypatch.setattr(api_router, "phone_request", down)
    monkeypatch.setattr(campaign_engine, "phone_request", down)

    assert api.client.get("/api/v1/communications/devices").status_code == 503
    assert api.client.get("/api/v1/command/devices").status_code == 503


# --------------------------------------------------------------------------
# Calls
# --------------------------------------------------------------------------

def test_starting_a_call_records_the_session_and_the_attempt(api):
    lead_with_phone(api)
    response = api.client.post("/api/v1/communications/calls/start", json={
        "device_id": "dev-1", "lead_id": "L-1", "phone_number": "+12125550100"})
    assert response.status_code == 200
    body = response.json()
    assert body["state"] == "requested" and body["device_id"] == "dev-1"
    assert body["lead"]["status"] == "attempted"

    call = api.scalar(select(CallSession))
    assert call.device_id == "dev-1" and call.lead_id == "L-1" and call.user_id == owner
    dialled = next(entry for entry in api.engine_calls if entry["path"] == "/call")
    assert dialled["payload"] == {"phone": "+12125550100", "deviceMode": "device:dev-1"}
    assert {row.event_type for row in api.all(select(ActivityEvent))} >= {"call_requested", "call_attempted"}


def test_a_call_to_an_ignored_lead_is_still_dialled(api):
    # User rule (2026-09-21): lead status never blocks a call.
    lead_with_phone(api, status="ignore")
    response = api.client.post("/api/v1/communications/calls/start", json={
        "device_id": "dev-1", "lead_id": "L-1", "phone_number": "+12125550100"})
    assert response.status_code == 200
    assert api.count(CallSession) == 1
    assert any(entry["path"] == "/call" for entry in api.engine_calls)


def test_an_engine_refusal_becomes_a_bad_gateway(api):
    lead_with_phone(api)
    api.engine_result["value"] = {"ok": False, "error": "No connected mobile phone device available."}
    response = api.client.post("/api/v1/communications/calls/start", json={
        "device_id": "dev-1", "lead_id": "L-1", "phone_number": "+12125550100"})
    assert response.status_code == 502
    assert response.json()["detail"] == "No connected mobile phone device available."
    assert api.count(CallSession) == 0


def test_ending_a_call_names_the_device_and_records_the_duration(api):
    started = utcnow() - timedelta(seconds=95)
    api.db.seed(CallSession(id="call-1", user_id=owner, device_id="dev-1", remote_number="+12125550100",
                            state="active", started_at=started, connected_at=started))

    response = api.client.post("/api/v1/communications/calls/call-1/end")
    assert response.status_code == 200 and response.json()["state"] == "ended"

    hangup = next(entry for entry in api.engine_calls if entry["path"] == "/hangup")
    assert hangup["payload"] == {"deviceId": "dev-1"}

    call = api.scalar(select(CallSession))
    assert call.state == "ended" and call.ended_at is not None
    assert 90 <= call.connected_duration_seconds <= 110


def test_ending_an_unknown_call_is_a_not_found(api):
    assert api.client.post("/api/v1/communications/calls/nope/end").status_code == 404


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_a_rep_cannot_end_another_operators_call(api):
    api.db.seed(CallSession(id="call-1", user_id=ADMIN, device_id="dev-1", remote_number="+12125550100", state="active"))
    assert api.client.post("/api/v1/communications/calls/call-1/end").status_code == 404


def test_a_hangup_the_engine_refuses_becomes_a_bad_gateway(api):
    api.db.seed(CallSession(id="call-1", user_id=owner, device_id="dev-1", remote_number="+1", state="active"))
    api.engine_result["value"] = {"ok": False, "error": "The requested phone does not hold the active HFP call."}
    response = api.client.post("/api/v1/communications/calls/call-1/end")
    assert response.status_code == 502
    assert api.scalar(select(CallSession)).state == "active"


def test_ending_an_answered_incoming_call_correlates_the_native_call_without_a_dial_attempt(api):
    api.db.seed(CallSession(id="call-1", user_id=owner, device_id="dev-1", remote_number="+12125550100",
                            state="active", native_call_id="4", native_dial_attempt_id=None))
    api.engine_result["value"] = {"ok": True, "deviceId": "dev-1", "observedCallId": "4", "number": "+12125550100"}

    response = api.client.post("/api/v1/communications/calls/call-1/end")
    assert response.status_code == 200 and response.json()["state"] == "ended"

    hangup = next(entry for entry in api.engine_calls if entry["path"] == "/hangup")
    assert hangup["payload"] == {"deviceId": "dev-1", "expectedNumber": "+12125550100", "observedCallId": "4"}
    assert "dialAttemptId" not in hangup["payload"]


def test_ending_an_outbound_call_keeps_the_dial_attempt_correlation(api):
    api.db.seed(CallSession(id="call-1", user_id=owner, device_id="dev-1", remote_number="+12125550100",
                            state="active", native_call_id="2", native_dial_attempt_id="attempt-1"))
    api.engine_result["value"] = {"ok": True, "deviceId": "dev-1", "dialAttemptId": "attempt-1",
                                  "observedCallId": "2", "number": "+12125550100"}

    response = api.client.post("/api/v1/communications/calls/call-1/end")
    assert response.status_code == 200

    hangup = next(entry for entry in api.engine_calls if entry["path"] == "/hangup")
    assert hangup["payload"] == {"deviceId": "dev-1", "expectedNumber": "+12125550100",
                                 "observedCallId": "2", "dialAttemptId": "attempt-1"}


def test_ending_an_incoming_call_refuses_a_mismatched_native_call(api):
    api.db.seed(CallSession(id="call-1", user_id=owner, device_id="dev-1", remote_number="+12125550100",
                            state="active", native_call_id="4"))
    api.engine_result["value"] = {"ok": True, "deviceId": "dev-1", "observedCallId": "9", "number": "+12125550100"}

    response = api.client.post("/api/v1/communications/calls/call-1/end")
    assert response.status_code == 502
    assert api.scalar(select(CallSession)).state == "active"


# --------------------------------------------------------------------------
# Hold
# --------------------------------------------------------------------------

def test_holding_a_call_names_the_device_and_reports_the_new_state(api):
    api.db.seed(CallSession(id="call-1", user_id=owner, device_id="dev-1", remote_number="+1", state="active"))
    api.engine_result["value"] = {"ok": True, "held": True, "status": "On Hold", "deviceId": "dev-1"}

    response = api.client.post("/api/v1/communications/calls/call-1/hold")
    assert response.status_code == 200
    assert response.json() == {"call_id": "call-1", "held": True, "engine": {"ok": True, "held": True, "status": "On Hold", "deviceId": "dev-1"}}

    hold = next(entry for entry in api.engine_calls if entry["path"] == "/hold")
    assert hold["payload"] == {"deviceId": "dev-1"}


def test_holding_an_unknown_call_is_a_not_found(api):
    assert api.client.post("/api/v1/communications/calls/nope/hold").status_code == 404


def test_holding_a_call_that_already_ended_is_refused(api):
    api.db.seed(CallSession(id="call-1", user_id=owner, device_id="dev-1", remote_number="+1", state="ended"))
    assert api.client.post("/api/v1/communications/calls/call-1/hold").status_code == 422
    assert not any(entry["path"] == "/hold" for entry in api.engine_calls)


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_a_rep_cannot_hold_another_operators_call(api):
    api.db.seed(CallSession(id="call-1", user_id=ADMIN, device_id="dev-1", remote_number="+1", state="active"))
    assert api.client.post("/api/v1/communications/calls/call-1/hold").status_code == 404


def test_a_hold_the_engine_refuses_becomes_a_bad_gateway(api):
    api.db.seed(CallSession(id="call-1", user_id=owner, device_id="dev-1", remote_number="+1", state="active"))
    api.engine_result["value"] = {"ok": False, "error": "The requested phone does not hold the active HFP call."}
    response = api.client.post("/api/v1/communications/calls/call-1/hold")
    assert response.status_code == 502
    assert api.scalar(select(CallSession)).state == "active"


def test_holding_an_answered_incoming_call_correlates_the_native_call(api):
    api.db.seed(CallSession(id="call-1", user_id=owner, device_id="dev-1", remote_number="+12125550100",
                            state="active", native_call_id="4"))
    api.engine_result["value"] = {"ok": True, "held": True, "status": "On Hold", "deviceId": "dev-1",
                                  "observedCallId": "4", "number": "+12125550100"}

    response = api.client.post("/api/v1/communications/calls/call-1/hold")
    assert response.status_code == 200 and response.json()["held"] is True

    hold = next(entry for entry in api.engine_calls if entry["path"] == "/hold")
    assert hold["payload"] == {"deviceId": "dev-1", "expectedNumber": "+12125550100", "observedCallId": "4"}


def test_holding_an_incoming_call_refuses_a_mismatched_native_call(api):
    api.db.seed(CallSession(id="call-1", user_id=owner, device_id="dev-1", remote_number="+12125550100",
                            state="active", native_call_id="4"))
    api.engine_result["value"] = {"ok": True, "held": True, "deviceId": "dev-1", "observedCallId": "9"}

    response = api.client.post("/api/v1/communications/calls/call-1/hold")
    assert response.status_code == 502


# --------------------------------------------------------------------------
# DTMF
# --------------------------------------------------------------------------

@pytest.mark.parametrize("digit", ["0", "7", "*", "#"])
def test_sending_a_dtmf_digit_names_the_device_and_forwards_the_digit(api, digit):
    api.db.seed(CallSession(id="call-1", user_id=owner, device_id="dev-1", remote_number="+1", state="active"))
    api.engine_result["value"] = {"ok": True, "status": "Dtmf", "deviceId": "dev-1"}

    response = api.client.post("/api/v1/communications/calls/call-1/dtmf", json={"digit": digit})
    assert response.status_code == 200
    assert response.json() == {"ok": True}

    dtmf = next(entry for entry in api.engine_calls if entry["path"] == "/dtmf")
    assert dtmf["payload"] == {"deviceId": "dev-1", "digit": digit}


@pytest.mark.parametrize("body", [{"digit": "A"}, {"digit": "12"}, {"digit": ""}, {"digit": " "}, {"digit": 5}, {}])
def test_a_bad_dtmf_digit_is_rejected_before_the_engine_is_called(api, body):
    api.db.seed(CallSession(id="call-1", user_id=owner, device_id="dev-1", remote_number="+1", state="active"))
    assert api.client.post("/api/v1/communications/calls/call-1/dtmf", json=body).status_code == 422
    assert not any(entry["path"] == "/dtmf" for entry in api.engine_calls)


def test_a_dtmf_for_an_unknown_call_is_a_not_found(api):
    assert api.client.post("/api/v1/communications/calls/nope/dtmf", json={"digit": "1"}).status_code == 404


def test_a_dtmf_for_a_call_that_already_ended_is_refused(api):
    api.db.seed(CallSession(id="call-1", user_id=owner, device_id="dev-1", remote_number="+1", state="ended"))
    assert api.client.post("/api/v1/communications/calls/call-1/dtmf", json={"digit": "1"}).status_code == 422
    assert not any(entry["path"] == "/dtmf" for entry in api.engine_calls)


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_a_rep_cannot_send_dtmf_on_another_operators_call(api):
    api.db.seed(CallSession(id="call-1", user_id=ADMIN, device_id="dev-1", remote_number="+1", state="active"))
    assert api.client.post("/api/v1/communications/calls/call-1/dtmf", json={"digit": "1"}).status_code == 404
    assert not any(entry["path"] == "/dtmf" for entry in api.engine_calls)


def test_a_dtmf_the_engine_refuses_becomes_a_bad_gateway(api):
    api.db.seed(CallSession(id="call-1", user_id=owner, device_id="dev-1", remote_number="+1", state="active"))
    api.engine_result["value"] = {"ok": False, "error": "No active call"}
    response = api.client.post("/api/v1/communications/calls/call-1/dtmf", json={"digit": "1"})
    assert response.status_code == 502
    assert response.json()["detail"] == "No active call"


def test_dtmf_on_an_answered_incoming_call_correlates_the_native_call(api):
    api.db.seed(CallSession(id="call-1", user_id=owner, device_id="dev-1", remote_number="+12125550100",
                            state="active", native_call_id="4"))
    api.engine_result["value"] = {"ok": True, "status": "DTMF Accepted", "deviceId": "dev-1",
                                  "observedCallId": "4", "number": "+12125550100"}

    response = api.client.post("/api/v1/communications/calls/call-1/dtmf", json={"digit": "5"})
    assert response.status_code == 200

    dtmf = next(entry for entry in api.engine_calls if entry["path"] == "/dtmf")
    assert dtmf["payload"] == {"deviceId": "dev-1", "digit": "5", "expectedNumber": "+12125550100", "observedCallId": "4"}


def test_dtmf_on_an_incoming_call_refuses_a_mismatched_native_call(api):
    api.db.seed(CallSession(id="call-1", user_id=owner, device_id="dev-1", remote_number="+12125550100",
                            state="active", native_call_id="4"))
    api.engine_result["value"] = {"ok": True, "deviceId": "dev-1", "observedCallId": "9"}

    response = api.client.post("/api/v1/communications/calls/call-1/dtmf", json={"digit": "5"})
    assert response.status_code == 502


def test_an_answered_disposition_moves_the_lead_to_engaging(api):
    lead_with_phone(api)
    api.db.seed(CallSession(id="call-1", user_id=owner, device_id="dev-1", lead_id="L-1",
                            remote_number="+12125550100", state="ended", ended_at=utcnow()))
    response = api.client.post("/api/v1/communications/calls/call-1/disposition", json={"disposition": "answered"})
    assert response.status_code == 200
    assert response.json()["lead_status"] == "engaging"

    call = api.scalar(select(CallSession))
    assert call.state == "completed" and call.disposition == "answered" and call.ended_at is not None


def test_a_do_not_engage_disposition_suppresses_the_lead_and_its_campaigns(api):
    lead_id = lead_with_phone(api)
    api.db.seed(
        CallSession(id="call-1", user_id=owner, device_id="dev-1", lead_id="L-1", remote_number="+12125550100", state="ended", ended_at=utcnow()),
        SmsTemplate(id="tpl", name="T", body="Hi", active=True),
        SmsCampaign(id="camp", name="C", owner_user_id=owner, template_id="tpl", state="running"),
        SmsCampaignRecipient(id="r1", campaign_id="camp", lead_id=lead_id, phone_number="+12125550100",
                             rendered_message="Hi", status="pending"),
    )
    body = api.client.post("/api/v1/communications/calls/call-1/disposition", json={"disposition": "do_not_engage"}).json()
    assert body["lead_status"] == "ignore" and body["do_not_engage"] is True
    assert api.scalar(select(SmsCampaignRecipient)).status == "skipped"


def test_a_disposition_never_reopens_a_closed_lead(api):
    lead_with_phone(api, status="closed")
    api.db.seed(CallSession(id="call-1", user_id=owner, device_id="dev-1", lead_id="L-1",
                            remote_number="+12125550100", state="ended", ended_at=utcnow()))
    body = api.client.post("/api/v1/communications/calls/call-1/disposition", json={"disposition": "answered"}).json()
    assert body["lead_status"] == "closed"


def test_an_unknown_disposition_is_rejected(api):
    api.db.seed(CallSession(id="call-1", user_id=owner, device_id="dev-1", remote_number="+1", state="active"))
    assert api.client.post("/api/v1/communications/calls/call-1/disposition", json={"disposition": "shrug"}).status_code == 422


def test_command_calls_joins_the_operator_and_the_device_name(api):
    api.db.seed(CallSession(id="call-1", user_id=REP, device_id="dev-1", remote_number="+12125550100",
                            state="completed", disposition="answered", connected_duration_seconds=42))
    row = api.client.get("/api/v1/command/calls").json()[0]
    assert row["rep"] == "Rep One" and row["device"] == "Phone One"
    assert row["connected_duration_seconds"] == 42


# --------------------------------------------------------------------------
# Call transcripts
# --------------------------------------------------------------------------

def test_a_call_with_no_recording_reports_that_plainly(api):
    api.db.seed(CallSession(id="call-1", user_id=owner, device_id="dev-1", remote_number="+1", state="completed"))
    assert api.client.get("/api/v1/calls/call-1/transcript").json() == {
        "state": "not_available", "reason": "No recording has been uploaded"}


def test_a_recording_without_a_transcript_reports_its_processing_state(api):
    api.db.seed(
        CallSession(id="call-1", user_id=owner, device_id="dev-1", remote_number="+1", state="completed"),
        CallRecording(id="rec-1", call_session_id="call-1", storage_path="/x", checksum_sha256="a" * 64, transcript_state="processing"),
    )
    assert api.client.get("/api/v1/calls/call-1/transcript").json() == {"state": "processing"}


def test_a_completed_transcript_is_returned_in_full(api):
    api.db.seed(
        CallSession(id="call-1", user_id=owner, device_id="dev-1", remote_number="+1", state="completed"),
        CallRecording(id="rec-1", call_session_id="call-1", storage_path="/x", checksum_sha256="a" * 64, transcript_state="completed"),
        CallTranscript(id="tr-1", recording_id="rec-1", text="hello", summary="greeting",
                       segments_json=[{"t": 0}], action_items_json=["follow up"], confidence=92, completed_at=utcnow()),
    )
    body = api.client.get("/api/v1/calls/call-1/transcript").json()
    assert body["state"] == "completed" and body["text"] == "hello"
    assert body["action_items"] == ["follow up"] and body["confidence"] == 92


def test_an_unknown_call_transcript_is_a_not_found(api):
    assert api.client.get("/api/v1/calls/missing/transcript").status_code == 404


# --------------------------------------------------------------------------
# SMS
# --------------------------------------------------------------------------

def test_sending_an_sms_to_a_verified_mobile_records_the_attempt(api):
    lead_with_phone(api)
    api.db.seed(verified_mobile())
    response = api.client.post("/api/v1/communications/sms", headers={"Idempotency-Key": "fixture-test_routes_communications-0001"}, json={
        "device_id": "dev-1", "lead_id": "L-1", "phone_number": "212-555-0100", "body": "Hello"})
    assert response.status_code == 200
    assert response.json()["sent"] is False and response.json()["accepted_by_phone"] is True

    sent = next(entry for entry in api.engine_calls if entry["path"] == "/send-sms")
    assert sent["payload"] == {"phone": "+12125550100", "message": "Hello", "deviceMode": "device:dev-1"}
    assert api.scalar(select(Lead)).status == "attempted"
    assert api.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "sms_accepted_by_phone")) is not None


def test_a_one_to_one_text_needs_no_verified_mobile_lookup(api):
    # The user removed that requirement: an unlooked-up number is sent to.
    lead_with_phone(api)
    sent = api.client.post("/api/v1/communications/sms", headers={"Idempotency-Key": "fixture-test_routes_communications-0002"}, json={
        "device_id": "dev-1", "lead_id": "L-1", "phone_number": "(212) 555-0100", "body": "Yes it is"})
    assert sent.status_code == 200 and sent.json()["sent"] is False and sent.json()["accepted_by_phone"] is True
    assert any(entry["path"] == "/send-sms" for entry in api.engine_calls)


@pytest.mark.parametrize("flag", ["disconnected", "do_not_sms", "do_not_engage"])
def test_sms_to_a_flagged_mobile_is_still_sent(api, flag):
    # User rule (2026-09-21): phone classification flags never block a text.
    lead_with_phone(api)
    classification = verified_mobile()
    setattr(classification, flag, True)
    api.db.seed(classification)

    response = api.client.post("/api/v1/communications/sms", headers={"Idempotency-Key": "fixture-test_routes_communications-0003"}, json={
        "device_id": "dev-1", "lead_id": "L-1", "phone_number": "+12125550100", "body": "Hi"})
    assert response.status_code == 200 and response.json()["sent"] is False and response.json()["accepted_by_phone"] is True
    assert any(entry["path"] == "/send-sms" for entry in api.engine_calls)


def test_sms_to_an_opted_out_number_is_blocked(api):
    # Master 21 restores explicit recipient opt-out protection.
    lead_with_phone(api)
    api.db.seed(verified_mobile(), SmsOptOut(phone_number="+12125550100", source="inbound_reply"))
    response = api.client.post("/api/v1/communications/sms", headers={"Idempotency-Key": "fixture-test_routes_communications-0004"}, json={
        "device_id": "dev-1", "lead_id": "L-1", "phone_number": "+12125550100", "body": "Hi"})
    assert response.status_code == 422 and "opted out" in response.json()["detail"]
    assert not any(entry["path"] == "/send-sms" for entry in api.engine_calls)


def test_an_sms_body_beyond_the_length_limit_is_rejected(api):
    assert api.client.post("/api/v1/communications/sms", headers={"Idempotency-Key": "fixture-test_routes_communications-0005"}, json={
        "device_id": "dev-1", "phone_number": "+12125550100", "body": "x" * 1601}).status_code == 422


def test_an_sms_the_engine_rejects_becomes_a_bad_gateway(api):
    lead_with_phone(api)
    api.db.seed(verified_mobile())
    api.engine_result["value"] = {"ok": False, "error": "MAP push refused"}
    response = api.client.post("/api/v1/communications/sms", headers={"Idempotency-Key": "fixture-test_routes_communications-0006"}, json={
        "device_id": "dev-1", "lead_id": "L-1", "phone_number": "+12125550100", "body": "Hi"})
    assert response.status_code == 502 and response.json()["detail"] == "MAP push refused"
    assert api.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "sms_sent")) is None


# --------------------------------------------------------------------------
# Inbound
# --------------------------------------------------------------------------

def test_an_inbound_reply_matches_the_lead_by_phone_and_moves_it_to_engaging(api):
    lead_with_phone(api)
    body = api.client.post("/api/v1/communications/inbound", json={
        "channel": "sms", "contact": "(212) 555-0100", "body": "sounds good"}).json()
    assert body["matched"] is True and body["status"] == "engaging"
    assert api.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "sms_reply_received")) is not None


def test_an_inbound_stop_opts_the_number_out_and_suppresses_the_lead(api):
    lead_id = lead_with_phone(api)
    api.db.seed(
        SmsTemplate(id="tpl", name="T", body="Hi", active=True),
        SmsCampaign(id="camp", name="C", owner_user_id=owner, template_id="tpl", state="running"),
        SmsCampaignRecipient(id="r1", campaign_id="camp", lead_id=lead_id, phone_number="+12125550100",
                             rendered_message="Hi", status="pending"),
    )
    body = api.client.post("/api/v1/communications/inbound", json={
        "channel": "sms", "contact": "+12125550100", "body": "STOP"}).json()
    assert body["status"] == "ignore" and body["unsubscribed"] is True

    assert api.scalar(select(SmsOptOut)).phone_number == "+12125550100"
    assert api.scalar(select(SmsCampaignRecipient)).status == "skipped"


def test_an_inbound_email_unsubscribe_records_an_email_opt_out(api):
    lead_with_phone(api)
    body = api.client.post("/api/v1/communications/inbound", json={
        "channel": "email", "contact": "L-1@example.com", "body": "please unsubscribe"}).json()
    assert body["status"] == "ignore"
    assert api.scalar(select(EmailOptOut)).email_address == "l-1@example.com"


def test_an_inbound_message_from_an_unknown_contact_reports_no_match(api):
    assert api.client.post("/api/v1/communications/inbound", json={
        "channel": "sms", "contact": "+15555550000", "body": "hi"}).json() == {"matched": False, "status": None}


def test_an_unknown_inbound_channel_is_rejected(api):
    assert api.client.post("/api/v1/communications/inbound", json={
        "channel": "fax", "contact": "x", "body": "y"}).status_code == 422


# --------------------------------------------------------------------------
# Email
# --------------------------------------------------------------------------

def mailbox(api, owner=owner):
    api.db.seed(Mailbox(id="mb-1", owner_user_id=owner, email_address="sales@scottdaleinvestments.com",
                        display_name="Sales", enabled=True))
    return "sales@scottdaleinvestments.com"


def test_sending_email_without_smtp_configured_reports_it_is_unavailable(api):
    address = mailbox(api)
    lead_with_phone(api)
    response = api.client.post("/api/v1/communications/email/send", headers={"Idempotency-Key": "fixture-test_routes_communications-0007"}, json={
        "from_mailbox": address, "to": "l-1@example.com", "body": "Hello", "lead_id": "L-1"})
    assert response.status_code == 422
    assert "not configured" in response.json()["detail"]


def test_sending_email_delivers_through_smtp_and_records_the_attempt(api, monkeypatch):
    from forge_backend.api import router as api_router

    captured = {}

    def fake_send(**kwargs):
        captured.update(kwargs)
        return "<message-id@example.com>"

    monkeypatch.setattr(api_router, "send_email", fake_send)
    address = mailbox(api)
    lead_with_phone(api)

    response = api.client.post("/api/v1/communications/email/send", headers={"Idempotency-Key": "fixture-test_routes_communications-0008"}, json={
        "from_mailbox": address, "to": "l-1@example.com", "cc": "cc@example.com",
        "subject": "Quote", "body": "Hello", "lead_id": "L-1"})
    assert response.status_code == 200
    assert response.json()["message_id"] == "<message-id@example.com>"
    assert captured["sender_address"] == "sales@scottdaleinvestments.com" and captured["cc"] == "cc@example.com"
    assert captured["html"] is None                       # no public base url configured
    assert api.scalar(select(Lead)).status == "attempted"


def test_email_tracking_injects_a_pixel_when_a_public_url_is_configured(api, monkeypatch):
    from forge_backend.api import router as api_router
    from forge_backend.core.config import settings

    captured = {}
    monkeypatch.setattr(api_router, "send_email", lambda **kwargs: captured.update(kwargs) or "<id@example.com>")
    monkeypatch.setattr(settings, "public_base_url", "https://track.example.com")
    address = mailbox(api)
    lead_with_phone(api)

    api.client.post("/api/v1/communications/email/send", headers={"Idempotency-Key": "fixture-test_routes_communications-0009"}, json={
        "from_mailbox": address, "to": "l-1@example.com", "body": "Hello", "lead_id": "L-1"})

    tracking = api.scalar(select(EmailTracking))
    assert tracking is not None and tracking.message_id == "<id@example.com>"
    import re
    from forge_backend.services.email_tracking import parse_tracking_token
    pixel = re.search(r'/api/v1/email/tracking/([^"<>]+)\.gif', captured["html"])
    assert pixel is not None
    assert parse_tracking_token(pixel.group(1)) == (tracking.token, "test-organization")


def test_the_email_body_is_html_escaped_in_the_tracked_copy(api, monkeypatch):
    from forge_backend.api import router as api_router
    from forge_backend.core.config import settings

    captured = {}
    monkeypatch.setattr(api_router, "send_email", lambda **kwargs: captured.update(kwargs) or "<id@example.com>")
    monkeypatch.setattr(settings, "public_base_url", "https://track.example.com")
    address = mailbox(api)
    lead_with_phone(api)

    api.client.post("/api/v1/communications/email/send", headers={"Idempotency-Key": "fixture-test_routes_communications-0010"}, json={
        "from_mailbox": address, "to": "l-1@example.com", "body": "<script>alert(1)</script>", "lead_id": "L-1"})

    assert "<script>" not in captured["html"]
    assert "&lt;script&gt;" in captured["html"]


def test_sending_from_an_unknown_mailbox_is_unavailable(api):
    response = api.client.post("/api/v1/communications/email/send", headers={"Idempotency-Key": "fixture-test_routes_communications-0011"}, json={
        "from_mailbox": "nobody@example.com", "to": "a@b.com", "body": "Hi"})
    assert response.status_code == 503


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_a_rep_can_send_from_another_members_work_mailbox_but_not_private(api, monkeypatch):
    from unittest.mock import Mock
    from forge_backend.api import router as api_router
    send = Mock(return_value="<synthetic@example.test>")
    monkeypatch.setattr(api_router, "send_email", send)
    address = mailbox(api, owner=owner)
    response = api.client.post("/api/v1/communications/email/send", headers={"Idempotency-Key": "fixture-test_routes_communications-0012"}, json={
        "from_mailbox": address, "to": "a@b.com", "body": "Hi"})
    assert response.status_code == 200 and response.json()["accepted"] is True
    send.assert_called_once()
    api.db.seed(Mailbox(id="private", owner_user_id=owner, email_address="private@example.test", display_name="Private"))
    denied = api.client.post("/api/v1/communications/email/send", json={"from_mailbox":"private@example.test","to":"a@b.com","body":"Hi"})
    assert denied.status_code == 503
    send.assert_called_once()


def test_email_to_an_opted_out_address_is_refused(api):
    address = mailbox(api)
    lead_with_phone(api)
    api.db.seed(EmailOptOut(email_address="l-1@example.com", source="inbound"))
    response = api.client.post("/api/v1/communications/email/send", headers={"Idempotency-Key": "fixture-test_routes_communications-0013"}, json={
        "from_mailbox": address, "to": "l-1@example.com", "body": "Hi", "lead_id": "L-1"})
    assert response.status_code == 422 and "unsubscribed" in response.json()["detail"]


def test_a_multipart_email_carries_its_attachments(api, monkeypatch):
    from forge_backend.api import router as api_router

    captured = {}
    monkeypatch.setattr(api_router, "send_email", lambda **kwargs: captured.update(kwargs) or "<id@example.com>")
    address = mailbox(api)
    lead_with_phone(api)

    response = api.client.post(
        "/api/v1/communications/email/send-multipart", headers={"Idempotency-Key": "fixture-test_routes_communications-0014"},
        data={"from_mailbox": address, "to": "l-1@example.com", "subject": "Docs", "body": "See attached", "lead_id": "L-1"},
        files={"files": ("terms.pdf", b"%PDF-1.4", "application/pdf")})
    assert response.status_code == 200
    assert captured["attachments"][0][0] == "terms.pdf"
    assert captured["attachments"][0][2] == b"%PDF-1.4"


def test_a_multipart_email_beyond_the_upload_limit_is_refused(api, monkeypatch):
    from forge_backend.core.config import settings

    monkeypatch.setattr(settings, "max_upload_bytes", 8)
    address = mailbox(api)
    response = api.client.post(
        "/api/v1/communications/email/send-multipart", headers={"Idempotency-Key": "fixture-test_routes_communications-0015"},
        data={"from_mailbox": address, "to": "a@b.com", "body": "x"},
        files={"files": ("big.bin", b"0123456789", "application/octet-stream")})
    assert response.status_code == 413


# --------------------------------------------------------------------------
# Email tracking
# --------------------------------------------------------------------------

def test_a_tracking_token_can_only_be_created_for_an_attached_address(api):
    lead_with_phone(api)
    good = api.client.post("/api/v1/email/tracking", json={"lead_id": "L-1", "recipient_email": "L-1@Example.com"})
    assert good.status_code == 200 and good.json()["pixel_path"].endswith(".gif")

    bad = api.client.post("/api/v1/email/tracking", json={"lead_id": "L-1", "recipient_email": "someone@else.com"})
    assert bad.status_code == 422


def test_opening_the_pixel_records_the_open_and_returns_a_gif(api):
    lead_with_phone(api)
    token = api.client.post("/api/v1/email/tracking", json={
        "lead_id": "L-1", "recipient_email": "l-1@example.com"}).json()["token"]

    first = api.client.get(f"/api/v1/email/tracking/{token}.gif")
    assert first.status_code == 200
    assert first.headers["content-type"] == "image/gif"
    assert first.headers["Cache-Control"].startswith("no-store")
    assert first.content.startswith(b"GIF89a")

    api.client.get(f"/api/v1/email/tracking/{token}.gif")

    tracking = api.scalar(select(EmailTracking))
    assert tracking.open_count == 2
    assert tracking.first_opened_at is not None and tracking.last_opened_at is not None
    lead = api.scalar(select(Lead))
    assert lead.email_opened is True and lead.status == "attempted"


def test_an_unknown_tracking_token_still_returns_a_pixel(api):
    response = api.client.get("/api/v1/email/tracking/not-a-real-token.gif")
    assert response.status_code == 200 and response.content.startswith(b"GIF89a")
    assert api.count(EmailTracking) == 0


def test_tracking_creation_for_an_unknown_lead_is_a_not_found(api):
    assert api.client.post("/api/v1/email/tracking", json={
        "lead_id": "missing", "recipient_email": "a@b.com"}).status_code == 404


# --------------------------------------------------------------------------
# Mailboxes and mail import
# --------------------------------------------------------------------------

def test_a_mailbox_is_created_once_and_listed_for_its_owner(api):
    response = api.client.post("/api/v1/mailboxes", json={
        "owner_user_id": owner, "email_address": " Sales@ScottdaleInvestments.com ", "display_name": " Sales "})
    assert response.status_code == 200 and response.json()["sync_state"] == "not_configured"

    stored = api.scalar(select(Mailbox))
    assert stored.email_address == "sales@scottdaleinvestments.com" and stored.display_name == "Sales"
    assert not hasattr(stored, "initial_sync_days")

    duplicate = api.client.post("/api/v1/mailboxes", json={
        "owner_user_id": owner, "email_address": "SALES@scottdaleinvestments.com", "display_name": "Again"})
    assert duplicate.status_code == 409

    assert len(api.client.get("/api/v1/command/mailboxes").json()) == 1
    assert len(api.client.get("/api/v1/mailboxes").json()) == 1


def test_a_mailbox_for_an_unknown_owner_is_refused(api):
    assert api.client.post("/api/v1/mailboxes", json={
        "owner_user_id": "ghost", "email_address": "a@scottdaleinvestments.com", "display_name": "A"}).status_code == 403


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_a_rep_sees_shared_work_mailboxes_but_not_private(api):
    api.db.seed(Mailbox(id="mine", owner_user_id=REP, email_address="mine@scottdaleinvestments.com", display_name="Mine"),
                Mailbox(id="theirs", owner_user_id=owner, email_address="theirs@scottdaleinvestments.com", display_name="Theirs"),
                Mailbox(id="private", owner_user_id=owner, email_address="private@example.test", display_name="Private"))
    assert {row["id"] for row in api.client.get("/api/v1/mailboxes").json()} == {"mine", "theirs"}
    assert api.client.get("/api/v1/mailboxes/private/folders").status_code == 404


def test_a_disabled_mailbox_is_hidden_from_the_operator_listing(api):
    api.db.seed(Mailbox(id="off", owner_user_id=owner, email_address="off@scottdaleinvestments.com", display_name="Off", enabled=False))
    assert api.client.get("/api/v1/mailboxes").json() == []
    assert len(api.client.get("/api/v1/command/mailboxes").json()) == 1


def test_importing_a_folder_derives_its_display_name_and_is_idempotent(api):
    api.db.seed(Mailbox(id="mb-1", owner_user_id=owner, email_address="a@scottdaleinvestments.com", display_name="A"))
    first = api.client.post("/api/v1/mailboxes/mb-1/folders/import", json={
        "remote_name": "INBOX/Clients", "uid_validity": "10", "special_use": "\\Inbox"})
    assert first.status_code == 200 and first.json()["display_name"] == "Clients"

    api.client.post("/api/v1/mailboxes/mb-1/folders/import", json={"remote_name": "INBOX/Clients", "uid_validity": "11"})
    rows = api.all(select(MailFolder))
    assert len(rows) == 1 and rows[0].uid_validity == "11"

    assert [row["name"] for row in api.client.get("/api/v1/mailboxes/mb-1/folders").json()] == ["Clients"]


def test_importing_a_message_sanitizes_html_and_blocks_remote_pixels(api):
    api.db.seed(Mailbox(id="mb-1", owner_user_id=owner, email_address="a@scottdaleinvestments.com", display_name="A"))
    folder_id = api.client.post("/api/v1/mailboxes/mb-1/folders/import", json={"remote_name": "INBOX"}).json()["id"]

    payload = {
        "remote_uid": "101", "message_id": "<m1@example.com>", "subject": "Hello",
        "sender": {"email": "them@example.com"}, "recipients": {"to": ["a@b.com"]},
        "body_text": "plain", "flags": ["\\Seen"],
        "body_html": '<div onclick="x()"><script>bad()</script><img src="https://tracker.invalid/p.gif">Safe</div>',
        "received_at": "Mon, 14 Sep 2026 10:15:00 +0000",
    }
    created = api.client.post(f"/api/v1/mailboxes/mb-1/folders/{folder_id}/messages/import", json=payload)
    assert created.status_code == 200 and created.json()["created"] is True

    stored = api.scalar(select(MailMessage))
    assert stored.tracking_pixels_blocked == 1
    assert "<script>" not in stored.body_html and "onclick" not in stored.body_html
    assert "Remote image blocked" in stored.body_html
    assert stored.received_at is not None

    again = api.client.post(f"/api/v1/mailboxes/mb-1/folders/{folder_id}/messages/import",
                            json={**payload, "subject": "Changed"})
    assert again.json()["created"] is False
    assert api.scalar(select(MailMessage)).subject == "Changed"
    assert api.count(MailMessage) == 1


def test_importing_into_a_folder_from_another_mailbox_is_a_not_found(api):
    api.db.seed(Mailbox(id="mb-1", owner_user_id=owner, email_address="a@scottdaleinvestments.com", display_name="A"),
                Mailbox(id="mb-2", owner_user_id=owner, email_address="c@scottdaleinvestments.com", display_name="C"),
                MailFolder(id="f-1", mailbox_id="mb-1", remote_name="INBOX", display_name="INBOX"))
    response = api.client.post("/api/v1/mailboxes/mb-2/folders/f-1/messages/import", json={"remote_uid": "1"})
    assert response.status_code == 404


def test_listing_mail_messages_filters_by_folder(api):
    api.db.seed(Mailbox(id="mb-1", owner_user_id=owner, email_address="a@scottdaleinvestments.com", display_name="A"),
                MailFolder(id="f-1", mailbox_id="mb-1", remote_name="INBOX", display_name="INBOX"),
                MailFolder(id="f-2", mailbox_id="mb-1", remote_name="Sent", display_name="Sent"),
                MailMessage(id="m-1", mailbox_id="mb-1", folder_id="f-1", remote_uid="1", subject="In"),
                MailMessage(id="m-2", mailbox_id="mb-1", folder_id="f-2", remote_uid="2", subject="Out"))

    assert len(api.client.get("/api/v1/mailboxes/mb-1/messages").json()) == 2
    filtered = api.client.get("/api/v1/mailboxes/mb-1/messages?folder_id=f-2").json()
    assert [row["subject"] for row in filtered] == ["Out"]
    # Neither message carries a received_at, so their relative order is not significant.
    assert {row["subject"] for row in api.client.get("/api/v1/command/email-activity").json()} == {"In", "Out"}


def test_listing_messages_for_an_unknown_mailbox_is_a_not_found(api):
    assert api.client.get("/api/v1/mailboxes/ghost/messages").status_code == 404


# --------------------------------------------------------------------------
# Command dashboards
# --------------------------------------------------------------------------

def test_notifications_return_shared_events_and_honour_the_cursor(api):
    older = utcnow() - timedelta(hours=2)
    api.db.seed(
        ActivityEvent(id="e1", actor_user_id=owner, event_type="sms_sent", summary="old", occurred_at=older),
        ActivityEvent(id="e2", actor_user_id=owner, event_type="sms_sent", summary="new", occurred_at=utcnow()),
        ActivityEvent(id="e3", actor_user_id=REP, event_type="sms_sent", summary="theirs", occurred_at=utcnow()),
    )
    rows = api.client.get("/api/v1/notifications/recent").json()
    assert {row["summary"] for row in rows} == {"theirs", "new", "old"}

    cutoff = (utcnow() - timedelta(hours=1)).isoformat()
    filtered = api.client.get("/api/v1/notifications/recent", params={"after": cutoff})
    assert {row["summary"] for row in filtered.json()} == {"new", "theirs"}
    assert api.client.get("/api/v1/notifications/recent", params={"limit": 1}).json()[0]["summary"] in {"new", "theirs"}


def test_command_activity_and_lead_activity_report_stored_events(api):
    lead_with_phone(api)
    api.db.seed(
        ActivityEvent(id="e1", actor_user_id=REP, event_type="lead_status_changed", summary="changed", lead_id="L-1"),
        ActivityEvent(id="e2", actor_user_id=owner, event_type="user_created", summary="created"),
    )
    activity_rows = api.client.get("/api/v1/command/activity").json()
    assert len(activity_rows) == 2
    # owner needs to know *who* did what, not just what happened.
    by_id = {row["id"]: row for row in activity_rows}
    assert by_id["e1"]["actor_user_id"] == REP and by_id["e1"]["actor_name"] == "Rep One"
    assert by_id["e2"]["actor_name"] == "owner"
    lead_rows = api.client.get("/api/v1/command/lead-activity").json()
    assert [row["lead_id"] for row in lead_rows] == ["L-1"]


def test_command_security_reports_only_security_events(api):
    api.db.seed(
        ActivityEvent(id="e1", actor_user_id=owner, event_type="permission_denied", summary="denied"),
        ActivityEvent(id="e2", actor_user_id=owner, event_type="sms_sent", summary="not security"),
    )
    body = api.client.get("/api/v1/command/security").json()
    assert body["operator_mode"] == "token-login"
    assert [event["type"] for event in body["events"]] == ["permission_denied"]


def test_system_health_counts_users_campaigns_and_connected_devices(api):
    api.db.seed(SmsTemplate(id="tpl", name="T", body="Hi", active=True),
                SmsCampaign(id="camp", name="C", owner_user_id=owner, template_id="tpl", state="running"))
    body = api.client.get("/api/v1/command/system-health").json()
    assert body["database"] == "reachable" and body["phone_engine"] == "reachable"
    assert body["active_users"] == 3 and body["running_campaigns"] == 1 and body["connected_devices"] == 1


def test_system_health_reports_an_unreachable_engine(api, monkeypatch):
    from forge_backend.api import router as api_router
    from forge_backend.services import campaign_engine, phone_engine

    async def down(*_args, **_kwargs):
        raise phone_engine.PhoneEngineError("Phone engine is unavailable")

    monkeypatch.setattr(api_router, "phone_request", down)
    monkeypatch.setattr(campaign_engine, "phone_request", down)

    body = api.client.get("/api/v1/command/system-health").json()
    assert body["phone_engine"] == "unreachable" and body["connected_devices"] == 0


def test_command_overview_counts_every_tracked_entity(api):
    api.db.seed(SmsTemplate(id="tpl", name="T", body="Hi", active=True),
                SmsCampaign(id="camp", name="C", owner_user_id=owner, template_id="tpl", state="running"),
                Mailbox(id="mb", owner_user_id=owner, email_address="a@scottdaleinvestments.com", display_name="A"),
                CallSession(id="c1", user_id=owner, device_id="dev-1", remote_number="+1", state="ended"),
                ActivityEvent(id="e1", actor_user_id=owner, event_type="security_event", summary="s"))
    body = api.client.get("/api/v1/command/overview").json()
    assert body["users"] == 3 and body["campaigns"] == 1 and body["mailboxes"] == 1
    assert body["calls"] == 1 and body["running_campaigns"] == 1
    assert body["connected_devices"] == 1 and body["security_events"] == 1


def test_integration_readiness_reflects_configuration_and_devices(api):
    api.db.seed(Mailbox(id="mb", owner_user_id=owner, email_address="a@scottdaleinvestments.com", display_name="A"),
                verified_mobile(),
                CallSession(id="c1", user_id=owner, device_id="dev-1", remote_number="+1", state="ended"),
                CallRecording(id="rec", call_session_id="c1", storage_path="/x", checksum_sha256="a" * 64, transcript_state="pending"))
    body = api.client.get("/api/v1/command/integration-readiness").json()
    assert body["mailboxes_configured"] == 1 and body["verified_mobile_numbers"] == 1
    assert body["pending_transcriptions"] == 1 and body["connected_devices"] == 1
    assert body["email_transport_configured"] is False and body["email_operational"] is False
    assert body["phone_engine_operational"] is True


def test_productivity_aggregates_events_and_call_time_per_operator(api):
    """Retained Rule 13: productivity counts only confirmed SMS (SendLog + sms_confirmed_sent),
    not provisional sms_sent events."""
    from forge_backend.models import Mailbox, SendLog
    api.db.seed(
        Mailbox(id="mb-1", owner_user_id=REP, email_address="rep@scottdaleinvestments.com", display_name="Rep"),
        ActivityEvent(id="e1", actor_user_id=REP, event_type="email_sent", summary="x", metadata_json={"mailbox_id": "mb-1"}),
        ActivityEvent(id="e2-prov", actor_user_id=REP, event_type="sms_sent", summary="provisional"),
        SendLog(id="e2", user_id=REP, channel="sms", destination="+12125550100", is_blast=False),
        ActivityEvent(id="e2", actor_user_id=REP, event_type="sms_confirmed_sent", summary="confirmed"),
        ActivityEvent(id="e3", actor_user_id=REP, event_type="lead_status_changed", summary="x"),
        CallSession(id="c1", user_id=REP, device_id="dev-1", remote_number="+1", state="ended",
                    connected_duration_seconds=90),
    )
    rows = {row["user_id"]: row for row in api.client.get("/api/v1/command/productivity").json()}
    assert rows[REP]["emails_sent"] == 1 and rows[REP]["sms_sent"] == 1
    assert rows[REP]["lead_status_changes"] == 1
    assert rows[REP]["calls_placed"] == 1 and rows[REP]["connected_minutes"] == 1.5
    assert rows[owner]["emails_sent"] == 0 and rows[owner]["sms_sent"] == 0


def test_productivity_can_be_narrowed_to_one_operator(api):
    api.db.seed(ActivityEvent(id="e1", actor_user_id=REP, event_type="sms_sent", summary="x"))
    rows = api.client.get(f"/api/v1/command/productivity?user_id={REP}").json()
    assert [row["user_id"] for row in rows] == [REP]


@pytest.mark.parametrize("path", [
    "/api/v1/command/productivity", "/api/v1/command/activity",
    "/api/v1/command/devices", "/api/v1/command/calls", "/api/v1/command/security",
    "/api/v1/command/system-health", "/api/v1/command/overview", "/api/v1/command/sms-activity",
    "/api/v1/command/email-activity", "/api/v1/command/lead-activity",
    "/api/v1/command/mailboxes", "/api/v1/command/phone-classifications",
    "/api/v1/command/integration-readiness",
])
@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_shared_command_dashboards_are_accessible_to_rep(api, path):
    assert api.client.get(path).status_code == 200


@pytest.mark.parametrize("path", [
    "/api/v1/phone/devices", "/api/v1/phone/messages", "/api/v1/phone/contacts",
    "/api/v1/phone/calls",
])
@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_authenticated_rep_can_read_phone_feeds(api, path):
    assert api.client.get(path).status_code == 200


# --------------------------------------------------------------------------
# Pure analysis routes
# --------------------------------------------------------------------------

def test_the_quality_audit_flags_missing_fields_and_duplicates(api):
    body = api.client.post("/api/v1/leads/quality/audit", json={"leads": [
        {"company": "Acme", "phones": ["2125550100"], "emails": ["a@x.com"], "approval": "$5,000",
         "revenue": "$90,000", "statements": "ok"},
        {"company": "Acme", "phones": ["212-555-0100"], "emails": ["b@x.com"], "approval": "$1", "revenue": "$2", "statements": "ok"},
        {"company": "", "phones": [], "emails": [], "approval": "", "revenue": "", "statements": ""},
    ]}).json()

    assert body["results"][0]["clear"] is False        # duplicate of row 1
    assert "possible_duplicate" in body["results"][0]["issues"]
    assert set(body["results"][2]["issues"]) >= {"missing_company", "missing_mobile", "missing_email"}
    assert body["issue_count"] >= 6


def test_smart_paste_extracts_the_fields_it_recognizes(api):
    body = api.client.post("/api/v1/leads/smart-paste", json={"text":
        "Company: Blue Sky LLC\nOwner: Jane Doe\n(917) 555-0199 jane@example.com\n"
        "EIN 12-3456789 Approval: $150,000 Revenue: $900,000\n123 Main Street, New York"}).json()

    assert body["company"] == "Blue Sky LLC" and body["name"] == "Jane Doe"
    assert body["phones"] == ["9175550199"] and body["emails"] == ["jane@example.com"]
    assert body["ein"] == "12-3456789" and body["approval"] == "150,000"
    assert body["address"] == "123 Main Street, New York"


def test_smart_paste_rejects_an_empty_or_oversized_payload(api):
    assert api.client.post("/api/v1/leads/smart-paste", json={"text": ""}).status_code == 422
    assert api.client.post("/api/v1/leads/smart-paste", json={"text": "x" * 50001}).status_code == 422


# --------------------------------------------------------------------------
# WhatsApp
# --------------------------------------------------------------------------

def test_sending_a_whatsapp_message_records_the_attempt(api):
    lead_with_phone(api)
    response = api.client.post("/api/v1/communications/whatsapp", headers={"Idempotency-Key": "fixture-test_routes_communications-0016"}, json={
        "lead_id": "L-1", "phone_number": "212-555-0100", "body": "Hello"})
    assert response.status_code == 200
    assert response.json()["sent"] is False and response.json()["accepted"] is True
    assert response.json()["wa_message_id"] == "wa-test-1"

    sent = next(entry for entry in api.wa_calls if entry["path"] == "/send")
    assert sent["payload"] == {"to": "+12125550100", "message": "Hello"}
    assert api.scalar(select(Lead)).attempted is True
    assert api.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "whatsapp_accepted")) is not None


def test_whatsapp_to_an_ignored_lead_is_still_sent(api):
    # User rule (2026-09-21): lead status / do-not-engage never blocks WhatsApp.
    lead_id = lead_with_phone(api, status="ignore")
    api.db.run(lambda session: session.get(Lead, lead_id))
    lead = api.scalar(select(Lead))
    lead.do_not_engage = True
    response = api.client.post("/api/v1/communications/whatsapp", headers={"Idempotency-Key": "fixture-test_routes_communications-0017"}, json={
        "lead_id": "L-1", "phone_number": "+12125550100", "body": "Hi"})
    assert response.status_code == 200
    assert any(entry["path"] == "/send" for entry in api.wa_calls)


def test_a_whatsapp_send_the_engine_rejects_becomes_unavailable(api, monkeypatch):
    from forge_backend.api import router as api_router
    from forge_backend.services import wa_engine

    lead_with_phone(api)

    async def down(method, path, payload=None, query=None, authenticated=True, **_routing):
        raise wa_engine.WaEngineError("WA engine is unavailable")

    monkeypatch.setattr(api_router, "wa_request", down)
    response = api.client.post("/api/v1/communications/whatsapp", headers={"Idempotency-Key": "fixture-test_routes_communications-0018"}, json={
        "lead_id": "L-1", "phone_number": "+12125550100", "body": "Hi"})
    assert response.status_code == 503
    assert api.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "whatsapp_sent")) is None


def test_inbound_whatsapp_matches_the_lead_by_phone(api):
    lead_with_phone(api)
    response = api.client.post("/api/v1/communications/inbound", json={
        "channel": "whatsapp", "contact": "+12125550100", "body": "Sounds good, let's talk"})
    assert response.status_code == 200
    body = response.json()
    assert body["matched"] is True
    assert body["status"] == "engaging"


def test_wa_health_and_qr_are_proxied(api):
    health = api.client.get("/api/v1/wa/health").json()
    assert health == {"ok": True, "connected": True, "hasQr": False}
    qr = api.client.get("/api/v1/wa/qr").json()
    assert qr == {"linked": True}


def test_wa_logout_is_proxied(api):
    response = api.client.post("/api/v1/wa/logout")
    assert response.status_code == 200
    assert any(entry["path"] == "/logout" and entry["method"] == "POST" for entry in api.wa_calls)


def test_wa_profile_check_uses_normalized_number_and_never_sends(api):
    response = api.client.post("/api/v1/wa/profile-check", json={"phone_number": "(212) 555-0100"})
    assert response.status_code == 200
    assert any(entry["path"] == "/profile/12125550100" for entry in api.wa_calls)
    assert not any(entry["path"] == "/send" for entry in api.wa_calls)


def test_wa_profile_check_rejects_invalid_number(api):
    response = api.client.post("/api/v1/wa/profile-check", json={"phone_number": "12345"})
    assert response.status_code == 422


def test_wa_refresh_inbound_files_messages_against_matching_leads(api):
    lead_with_phone(api)
    api.wa_result["messages"] = [
        {"id": "synthetic-first-wa", "waId": "12125550100@s.whatsapp.net", "from": "12125550100", "text": "Hi there", "timestamp": 1_700_000_000_000},
        {"id": "synthetic-second-wa", "waId": "19995550000@s.whatsapp.net", "from": "19995550000", "text": "Wrong number", "timestamp": 1_700_000_001_000},
    ]
    response = api.client.post("/api/v1/wa/refresh-inbound")
    assert response.status_code == 200
    body = response.json()
    assert body["received"] == 2
    assert body["matched"] == 1  # only the number that belongs to a lead
    assert api.scalar(select(Lead)).status == "engaging"

def test_whatsapp_sends_and_replies_land_in_the_message_list_as_whatsapp(api):
    lead_with_phone(api)
    sent = api.client.post("/api/v1/communications/whatsapp", headers={"Idempotency-Key": "fixture-test_routes_communications-0019"}, json={
        "lead_id": "L-1", "phone_number": "212-555-0100", "body": "Hello"})
    assert sent.status_code == 200
    api.wa_result["messages"] = [
        {"id": "in-1", "from": "12125550100", "text": "Hi back", "timestamp": 1_700_000_000_000},
    ]
    assert api.client.post("/api/v1/wa/refresh-inbound").status_code == 200
    # A second pull of the same message must not duplicate it.
    assert api.client.post("/api/v1/wa/refresh-inbound").status_code == 200

    rows = api.client.get("/api/v1/communications/sms/messages").json()
    wa_rows = [row for row in rows if row["device_id"] == "whatsapp"]
    assert sorted((row["direction"], row["body"]) for row in wa_rows) == [("inbound", "Hi back"), ("outbound", "Hello")]
    assert all(row["phone_number"] == "+12125550100" and row["lead_id"] for row in wa_rows)


def test_wa_refresh_inbound_retains_valid_account_on_partial_failure(api, monkeypatch):
    from types import SimpleNamespace
    from forge_backend.services import inbound_sync
    from forge_backend.services.bridge_registry import wa_bridges
    from forge_backend.services.wa_engine import WaEngineError
    from forge_backend.models import PhoneMessage
    lead_with_phone(api)
    relays = [SimpleNamespace(owner_user_id=owner, connection_id="good"),
              SimpleNamespace(owner_user_id=owner, connection_id="offline")]
    monkeypatch.setattr(wa_bridges, "connected_relays", lambda *args, **kwargs: relays)
    async def request(method, path, **routing):
        if routing["connection_id"] == "offline":
            raise WaEngineError("Synthetic connection unavailable")
        if path == "/provider-identity":
            return {"account": "synthetic-account"}
        return {"messages": [{"id": "valid-wa-id", "from": "12125550100",
                             "text": "Reply", "timestamp": 1_700_000_000_000}]}
    monkeypatch.setattr(inbound_sync, "wa_request", request)
    response = api.client.post("/api/v1/wa/refresh-inbound")
    assert response.status_code == 503
    assert api.scalar(select(PhoneMessage).where(PhoneMessage.remote_handle == "valid-wa-id")) is not None
    assert api.scalar(select(Lead)).status == "engaging"
