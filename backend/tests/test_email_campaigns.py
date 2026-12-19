"""Focused Email campaign route and guarded delivery checks on real local SQL."""
import pytest
from sqlalchemy import select
from forge_backend.models import EmailCampaign, EmailCampaignRecipient, EmailOptOut, Lead, LeadContactIdentity, Mailbox, MessageTemplate
from test_routes_against_database import owner, REP, api  # noqa: F401

BASE = "/api/v1/email/campaigns"


def setup(api):
    api.db.seed(
        Mailbox(id="mb1", owner_user_id=owner, email_address="sender@scottdaleinvestments.com", display_name="Sender",
                enabled=True, smtp_host="smtp.example.com", smtp_port=587, smtp_use_tls=True,
                login_username="sender@scottdaleinvestments.com", password_encrypted="encrypted"),
        MessageTemplate(id="et1", channel="email", name="Intro", subject="Hello {{name}}",
                        body="Welcome {{company}}", published=True, archived=False, created_by_user_id=owner),
        Lead(id="lead1", external_id="L-1", owner_user_id=owner, company_name="Acme", contact_name="Jane Doe"),
        LeadContactIdentity(id="ei1", lead_id="lead1", kind="email", normalized_value="jane@example.com",
                            display_value="Jane@example.com"),
    )


def create(api):
    response = api.client.post(BASE, json={"name": "Email launch", "owner_user_id": owner,
        "sender_user_id": owner, "mailbox_id": "mb1", "template_id": "et1"})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def add(api, campaign_id, address="JANE@EXAMPLE.COM"):
    return api.client.post(f"{BASE}/{campaign_id}/recipients/bulk",
        json={"recipients": [{"lead_id": "lead1", "email_address": address}]})


def test_email_campaign_crud_and_personalization(api):
    setup(api)
    campaign_id = create(api)
    assert api.client.patch(f"{BASE}/{campaign_id}", json={"name": "Edited", "campaign_limit": 2}).status_code == 200
    assert add(api, campaign_id).json()["accepted"] == 1
    recipient = api.scalar(select(EmailCampaignRecipient).where(EmailCampaignRecipient.campaign_id == campaign_id))
    assert recipient.email_address == "jane@example.com"
    assert recipient.rendered_subject == "Hello Jane"
    assert recipient.rendered_body == "Welcome Acme"
    assert add(api, campaign_id).json()["accepted"] == 1
    copy = api.client.post(f"{BASE}/{campaign_id}/duplicate")
    assert copy.status_code == 200, copy.text
    assert copy.json()["recipients_copied"] == 2
    assert api.client.delete(f"{BASE}/{campaign_id}").status_code == 204
    assert api.scalar(select(EmailCampaign).where(EmailCampaign.id == campaign_id)) is None


def test_email_campaign_invalid_and_suppressed_recipients(api):
    setup(api)
    campaign_id = create(api)
    assert add(api, campaign_id, "bad-email").status_code == 422
    assert add(api, campaign_id, "bad@@example.com").status_code == 422
    assert add(api, campaign_id, "unknown@example.com").json()["accepted"] == 0
    api.db.seed(EmailOptOut(email_address="jane@example.com", source="test"))
    response = add(api, campaign_id)
    assert response.status_code == 200
    assert response.json()["accepted"] == 0
    assert "unsubscribed" in response.json()["rejected"][0]["reason"]


def test_email_campaign_rejects_unsafe_personalized_subject(api):
    setup(api)
    campaign_id = create(api)

    async def unsafe_name(session):
        lead = await session.get(Lead, "lead1")
        lead.contact_name = "Jane\r\nBcc: victim@example.com"
        await session.commit()

    api.db.run(unsafe_name)
    response = add(api, campaign_id)
    assert response.status_code == 200
    assert response.json()["accepted"] == 0
    assert api.scalar(select(EmailCampaignRecipient).where(EmailCampaignRecipient.campaign_id == campaign_id)) is None


def test_email_campaign_allows_shared_sender_but_requires_valid_template_and_mailbox(api):
    setup(api)
    response = api.client.post(BASE, json={"name": "Shared sender", "owner_user_id": owner,
        "sender_user_id": REP, "mailbox_id": "mb1", "template_id": "et1"})
    assert response.status_code == 200, response.text
    response = api.client.post(BASE, json={"name": "Bad template", "owner_user_id": owner,
        "sender_user_id": owner, "mailbox_id": "mb1", "template_id": "missing"})
    assert response.status_code == 422


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_rep_can_create_shared_email_campaign_without_legacy_grant(api):
    setup(api)
    response = api.client.post(BASE, json={"name": "Shared campaign", "owner_user_id": REP,
        "sender_user_id": REP, "mailbox_id": "mb1", "template_id": "et1"})
    assert response.status_code == 200, response.text
    response = api.client.post(BASE, json={"name": "Invalid mailbox", "owner_user_id": REP,
        "sender_user_id": REP, "mailbox_id": "missing", "template_id": "et1"})
    assert response.status_code == 422


def test_email_campaign_records_acceptance_once_with_reserved_dispatch(api, monkeypatch):
    from forge_backend.models import SendLog
    from forge_backend.services import email_campaign_engine as engine
    setup(api)
    campaign_id = create(api)
    assert add(api, campaign_id).json()["accepted"] == 1
    calls = []

    async def reserved(*args, **kwargs):
        return {key for key, _ in kwargs["jobs"]}

    async def recorded(*args, **kwargs):
        return None

    def fake_send(**kwargs):
        calls.append(kwargs)
        return "<test-message@example.com>"

    monkeypatch.setattr(engine, "reserve_outbound_group", reserved)
    monkeypatch.setattr(engine, "record_outbound_send", recorded)
    monkeypatch.setattr(engine, "decrypt_secret", lambda _value: "test-password")
    monkeypatch.setattr(engine, "send_email", fake_send)
    assert api.client.post(f"{BASE}/{campaign_id}/state", json={"action": "start", "reviewed_recipient_ids": [row["id"] for row in api.client.get(f"{BASE}/{campaign_id}/audience-review").json()]}).status_code == 200
    # The scheduling window is normally business hours; choose a fixed in-window instant.
    api.db.run(lambda session: update_window(session, campaign_id))
    first = api.client.post(f"{BASE}/{campaign_id}/enqueue-next")
    assert first.status_code == 200, first.text
    assert first.json()["accepted"] is True
    assert first.json()["sent"] is False
    second = api.client.post(f"{BASE}/{campaign_id}/enqueue-next")
    assert second.status_code == 200, second.text
    assert second.json()["sent"] is False
    assert len(calls) == 1
    assert calls[0]["to"] == "jane@example.com"
    recipient = api.scalar(select(EmailCampaignRecipient))
    assert recipient.status == "accepted" and recipient.accepted_at is not None and recipient.sent_at is None
    assert api.scalar(select(SendLog.id).where(SendLog.channel == "email").limit(1)) is None


def test_email_campaign_groups_only_same_lead_eligible_addresses(api, monkeypatch):
    from forge_backend.services import email_campaign_engine as engine

    setup(api)
    campaign_id = create(api)
    api.db.seed(
        LeadContactIdentity(id="ei2", lead_id="lead1", kind="email", normalized_value="second@example.com",
                            display_value="Second@example.com"),
        LeadContactIdentity(id="ei3", lead_id="lead1", kind="email", normalized_value="blocked@example.com",
                            display_value="Blocked@example.com"),
        Lead(id="lead2", external_id="L-2", owner_user_id=owner, company_name="Acme", contact_name="Jane Doe"),
        LeadContactIdentity(id="ei4", lead_id="lead2", kind="email", normalized_value="other@example.com", display_value="Other@example.com"),
    )
    api.db.run(lambda session: set_primary_email(session))
    added = api.client.post(f"{BASE}/{campaign_id}/recipients/bulk", json={"recipients": [
        {"lead_id": "lead1", "email_address": "second@example.com"},
        {"lead_id": "lead1", "email_address": "jane@example.com"},
        {"lead_id": "lead1", "email_address": "blocked@example.com"},
        {"lead_id": "lead2", "email_address": "other@example.com"},
    ]})
    assert added.json()["accepted"] == 4
    api.db.seed(EmailOptOut(email_address="blocked@example.com", source="late-unsubscribe"))
    calls = []

    async def reserved(*args, **kwargs):
        return {key for key, _ in kwargs["jobs"]}

    async def recorded(*args, **kwargs):
        return None

    def fake_send(**kwargs):
        calls.append(kwargs)
        return "<primary-to-test@example.com>"

    monkeypatch.setattr(engine, "reserve_outbound_group", reserved)
    monkeypatch.setattr(engine, "record_outbound_send", recorded)
    monkeypatch.setattr(engine, "decrypt_secret", lambda _value: "test-password")
    monkeypatch.setattr(engine, "send_email", fake_send)
    review = api.client.get(f"{BASE}/{campaign_id}/audience-review").json()
    assert api.client.post(f"{BASE}/{campaign_id}/state", json={"action": "start",
        "reviewed_recipient_ids": [row["id"] for row in review]}).status_code == 200
    api.db.run(lambda session: update_window(session, campaign_id))
    results = []
    for _ in range(3):
        api.db.run(lambda session: make_recipients_due(session, campaign_id))
        results.append(api.client.post(f"{BASE}/{campaign_id}/enqueue-next"))
    assert all(result.status_code == 200 for result in results)
    assert sum(result.json().get("accepted", False) for result in results) == 2
    assert not any(result.json().get("sent", False) for result in results)
    assert {call["to"]: call["bcc"] for call in calls} == {"jane@example.com": "second@example.com", "other@example.com": None}


async def make_recipients_due(session, campaign_id):
    from sqlalchemy import update
    await session.execute(update(EmailCampaignRecipient).where(EmailCampaignRecipient.campaign_id == campaign_id, EmailCampaignRecipient.status == "pending").values(scheduled_for=None))
    await session.commit()


async def set_primary_email(session):
    identity = await session.get(LeadContactIdentity, "ei1")
    identity.is_primary = True
    await session.commit()


async def update_window(session, campaign_id):
    row = await session.get(EmailCampaign, campaign_id)
    row.timezone = "UTC"
    row.allowed_weekdays = list(range(7))
    row.window_start = "00:00"
    row.window_end = "23:59"
    await session.commit()


def test_email_campaign_rechecks_unsubscribe_before_dispatch(api):
    setup(api)
    campaign_id = create(api)
    assert add(api, campaign_id).json()["accepted"] == 1
    assert api.client.post(f"{BASE}/{campaign_id}/state", json={"action": "start", "reviewed_recipient_ids": [row["id"] for row in api.client.get(f"{BASE}/{campaign_id}/audience-review").json()]}).status_code == 200
    api.db.run(lambda session: update_window(session, campaign_id))
    api.db.seed(EmailOptOut(email_address="jane@example.com", source="late-unsubscribe"))
    result = api.client.post(f"{BASE}/{campaign_id}/enqueue-next")
    assert result.status_code == 200, result.text
    assert result.json()["reason"] == "recipient_suppressed"
    assert api.scalar(select(EmailCampaignRecipient)).status == "skipped"


def test_email_campaign_ambiguous_transport_failure_never_retries(api, monkeypatch):
    from forge_backend.services import email_campaign_engine as engine
    from forge_backend.services.email_transport import EmailTransportError
    setup(api)
    campaign_id = create(api)
    assert add(api, campaign_id).json()["accepted"] == 1
    assert api.client.post(f"{BASE}/{campaign_id}/state", json={"action": "start", "reviewed_recipient_ids": [row["id"] for row in api.client.get(f"{BASE}/{campaign_id}/audience-review").json()]}).status_code == 200
    api.db.run(lambda session: update_window(session, campaign_id))
    calls = []

    async def reserved(*args, **kwargs):
        return {key for key, _ in kwargs["jobs"]}

    def fail_send(**kwargs):
        calls.append(kwargs)
        raise EmailTransportError("Unknown delivery outcome")

    monkeypatch.setattr(engine, "reserve_outbound_group", reserved)
    monkeypatch.setattr(engine, "decrypt_secret", lambda _value: "test-password")
    monkeypatch.setattr(engine, "send_email", fail_send)
    first = api.client.post(f"{BASE}/{campaign_id}/enqueue-next")
    assert first.status_code == 200, first.text
    assert first.json()["reason"] == "send_outcome_uncertain"
    second = api.client.post(f"{BASE}/{campaign_id}/enqueue-next")
    assert second.status_code == 200, second.text
    assert second.json()["reason"] == "no_pending_recipient"
    assert len(calls) == 1
    assert api.scalar(select(EmailCampaignRecipient)).status == "uncertain"


def test_intentional_repeat_without_overriding_unsubscribe(api):
    setup(api)
    campaign_id = create(api)
    assert add(api, campaign_id).json()["accepted"] == 1
    assert add(api, campaign_id).json()["accepted"] == 1
    api.db.seed(EmailOptOut(email_address="jane@example.com", source="late-unsubscribe"))
    assert add(api, campaign_id).json()["accepted"] == 0
    assert api.client.post(f"{BASE}/{campaign_id}/state", json={"action": "start"}).status_code == 200
    assert api.client.post(f"{BASE}/{campaign_id}/enqueue-next").json()["reason"] == "recipient_suppressed"
    assert api.client.post(f"{BASE}/{campaign_id}/enqueue-next").json()["reason"] == "recipient_suppressed"


def test_email_campaign_reconciliation_resolves_only_matching_reservation(api):
    from dbfixtures import TEST_ORGANIZATION
    from forge_backend.models import OutboundReservation
    from forge_backend.services.outbound_reservations import operation_key
    setup(api)
    campaign_id = create(api)
    assert add(api, campaign_id).json()["accepted"] == 1
    recipient = api.scalar(select(EmailCampaignRecipient).where(EmailCampaignRecipient.campaign_id == campaign_id))
    key = operation_key("campaign", recipient.id, "email")

    async def park(session):
        campaign = await session.get(EmailCampaign, campaign_id)
        row = await session.get(EmailCampaignRecipient, recipient.id)
        campaign.state = "paused"
        row.status = "uncertain"
        session.add(OutboundReservation(organization_id=TEST_ORGANIZATION, operation_key=key,
            scope="campaign", parent_id=campaign_id, item_id=recipient.id, channel="email", state="reserved"))
        await session.commit()

    api.db.run(park)
    response = api.client.post(f"{BASE}/{campaign_id}/recipients/{recipient.id}/reconcile",
        json={"confirmed_status": "failed"})
    assert response.status_code == 200, response.text
    assert api.scalar(select(OutboundReservation).where(OutboundReservation.operation_key == key)).state == "recorded"
    assert api.scalar(select(EmailCampaignRecipient).where(EmailCampaignRecipient.id == recipient.id)).status == "failed"
    assert api.client.post(f"{BASE}/{campaign_id}/state", json={"action": "resume", "reviewed_recipient_ids": [row["id"] for row in api.client.get(f"{BASE}/{campaign_id}/audience-review").json()]}).status_code == 200


@pytest.mark.parametrize("code,detail,invalid", [
    (450, b"4.2.1 Mailbox temporarily unavailable", False),
    (550, b"5.7.1 Rejected by policy", False),
    (550, b"5.1.1 User unknown", True),
    (550, "Mailbox not found", True),
    (451, b"user unknown", False),
])
def test_smtp_refusal_classification(code, detail, invalid):
    from forge_backend.services.email_transport import EmailRecipientsRefused
    exc = EmailRecipientsRefused({"jane@example.test": (code, detail)})
    assert exc.invalid_addresses() == (["jane@example.test"] if invalid else [])


@pytest.mark.parametrize("code,detail,invalid", [(450, b"4.2.1 Temporary", False),
    (550, b"5.7.1 Policy", False), (550, b"5.1.1 User unknown", True)])
def test_campaign_refusal_does_not_invalidate_working_addresses(api, monkeypatch, code, detail, invalid):
    from forge_backend.services import email_campaign_engine as engine
    from forge_backend.services.email_transport import EmailRecipientsRefused
    setup(api)
    campaign_id = create(api)
    assert add(api, campaign_id).json()["accepted"] == 1
    assert api.client.post(f"{BASE}/{campaign_id}/state", json={"action": "start", "reviewed_recipient_ids": [row["id"] for row in api.client.get(f"{BASE}/{campaign_id}/audience-review").json()]}).status_code == 200
    api.db.run(lambda session: update_window(session, campaign_id))

    async def reserve(*args, **kwargs):
        return {key for key, _ in kwargs["jobs"]}

    async def record(*args, **kwargs):
        return None

    def refuse(**kwargs):
        raise EmailRecipientsRefused({kwargs["to"]: (code, detail)})

    monkeypatch.setattr(engine, "reserve_outbound_group", reserve)
    monkeypatch.setattr(engine, "record_outbound_send", record)
    monkeypatch.setattr(engine, "decrypt_secret", lambda _: "test-password")
    monkeypatch.setattr(engine, "send_email", refuse)
    result = api.client.post(f"{BASE}/{campaign_id}/enqueue-next")
    assert result.json()["reason"] == "recipient_refused"
    assert api.scalar(select(EmailCampaignRecipient)).status == "failed"
    assert api.scalar(select(LeadContactIdentity)).invalid is invalid


@pytest.mark.parametrize("model_name", ["SmsCampaignRecipient", "EmailCampaignRecipient"])
def test_campaign_pacing_applies_to_all_unfinished_recipients(model_name):
    import asyncio
    from datetime import datetime, timezone, timedelta
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    from forge_backend import models
    from forge_backend.services.campaign_engine import schedule_next_pending
    model = getattr(models, model_name)
    now = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    db = Mock()
    first = SimpleNamespace(scheduled_for=None)
    db.scalar = AsyncMock(return_value=first)
    db.execute = AsyncMock()
    campaign = SimpleNamespace(id="fixture-campaign", min_delay_seconds=30, max_delay_seconds=30)
    assert asyncio.run(schedule_next_pending(db, campaign, now, recipient_model=model)) == 30
    assert first.scheduled_for == now + timedelta(seconds=30)
    update = db.execute.call_args.args[0]
    assert update.table.name == model.__tablename__
    compiled = update.compile()
    assert "scheduled_for IS NULL" in str(compiled)
    assert "scheduled_for <" in str(compiled)
    assert ["pending"] in compiled.params.values()
    assert now + timedelta(seconds=30) in compiled.params.values()


def test_email_campaign_stop_cancels_pending_recipient(api):
    setup(api)
    campaign_id = create(api)
    assert add(api, campaign_id).json()["accepted"] == 1
    async def park(session):
        row = await session.scalar(select(EmailCampaignRecipient).where(EmailCampaignRecipient.campaign_id == campaign_id))
        row.status = "pending"
        await session.commit()
    api.db.run(park)
    assert api.client.post(f"{BASE}/{campaign_id}/state", json={"action": "stop"}).status_code == 200
    assert api.scalar(select(EmailCampaignRecipient)).status == "cancelled"


def test_email_campaign_schedule_contract_retains_start_time_and_interval():
    from forge_backend.api.email_campaign_router import EmailCampaignIn, EmailCampaignEdit
    from datetime import datetime, timezone
    values = dict(name="Example", owner_user_id="owner", sender_user_id="owner", mailbox_id="mail", template_id="template")
    defaults = EmailCampaignIn(**values)
    assert (defaults.timezone, defaults.min_delay_seconds, defaults.max_delay_seconds) == ("America/New_York", 0, 0)
    start = datetime(2026, 11, 30, 23, tzinfo=timezone.utc)
    custom = EmailCampaignIn(**values, timezone="UTC", start_at=start, min_delay_seconds=5, max_delay_seconds=10)
    assert custom.start_at == start and custom.min_delay_seconds == 5 and custom.max_delay_seconds == 10
    assert EmailCampaignEdit(timezone="UTC", start_at=start).model_dump(exclude_unset=True) == {"timezone": "UTC", "start_at": start}
    assert not {'allowed_weekdays', 'window_start', 'window_end'} & EmailCampaignIn.model_fields.keys()


@pytest.mark.parametrize("invalid", [{"timezone":"Unknown/Zone"},{"min_delay_seconds":-1},{"max_delay_seconds":-1},{"start_at":"invalid-date"}])
def test_email_campaign_schedule_rejects_invalid_values(invalid):
    from forge_backend.api.email_campaign_router import EmailCampaignIn, EmailCampaignEdit
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        EmailCampaignEdit(**invalid)
    with pytest.raises(ValidationError):
        EmailCampaignIn(name="Example", owner_user_id="owner", sender_user_id="owner", mailbox_id="mail", template_id="template", **invalid)


def test_sender_pool_requires_configuration_before_start_and_dispatch(api, monkeypatch):
    from forge_backend.services import email_campaign_engine as engine
    from forge_backend.core.crypto import encrypt_secret
    from forge_backend.models.outbound_entities import OutboundReservation
    setup(api)
    api.db.seed(Mailbox(id="mb2", owner_user_id=REP, email_address="second@scottdaleinvestments.com",
                        display_name="Second", enabled=True))
    response = api.client.post(BASE, json={"name": "Rotation", "owner_user_id": owner,
        "sender_user_id": owner, "mailbox_id": "mb1", "template_id": "et1", "sender_pool": [
            {"sender_user_id": owner, "mailbox_id": "mb1"},
            {"sender_user_id": REP, "mailbox_id": "mb2"}]})
    assert response.status_code == 200, response.text
    campaign_id = response.json()["id"]
    assert add(api, campaign_id).json()["accepted"] == 1
    assert api.client.post(f"{BASE}/{campaign_id}/state", json={"action": "start"}).status_code == 503

    async def configure(session):
        mailbox = await session.get(Mailbox, "mb2")
        mailbox.smtp_host = "smtp.example.com"
        mailbox.password_encrypted = encrypt_secret("synthetic-password")
        await session.commit()
    api.db.run(configure)
    assert api.client.post(f"{BASE}/{campaign_id}/state", json={"action": "start"}).status_code == 200

    async def disconnect(session):
        mailbox = await session.get(Mailbox, "mb2")
        mailbox.smtp_host = ""
        campaign = await session.get(EmailCampaign, campaign_id)
        campaign.routing_index = 1
        await session.commit()
    api.db.run(disconnect)
    def unexpected_send(**kwargs):
        pytest.fail("Unconfigured sender must never invoke the provider")
    monkeypatch.setattr(engine, "send_email", unexpected_send)
    result = api.client.post(f"{BASE}/{campaign_id}/enqueue-next")
    assert result.status_code == 200, result.text
    assert result.json()["reason"] == "mailbox_not_configured"
    assert api.scalar(select(EmailCampaign).where(EmailCampaign.id == campaign_id)).state == "paused"
    assert api.scalar(select(EmailCampaign).where(EmailCampaign.id == campaign_id)).routing_index == 1
    assert api.scalar(select(EmailCampaignRecipient)).status == "pending"
    assert api.scalar(select(OutboundReservation).where(OutboundReservation.parent_id == campaign_id)) is None
    api.db.run(configure)
    assert api.client.post(f"{BASE}/{campaign_id}/state", json={"action": "resume"}).status_code == 200
    calls = []
    def accepted_send(**kwargs):
        calls.append(kwargs)
        return kwargs["message_id"]
    monkeypatch.setattr(engine, "send_email", accepted_send)
    result = api.client.post(f"{BASE}/{campaign_id}/enqueue-next")
    assert result.status_code == 200, result.text
    assert result.json()["accepted"] is True
    assert result.json()["sent"] is False
    assert calls[0]["sender_address"] == "second@scottdaleinvestments.com"
    reservation = api.scalar(select(OutboundReservation).where(OutboundReservation.parent_id == campaign_id))
    assert reservation.state == "recorded" and reservation.sender_mailbox_id == "mb2"
    assert reservation.sender_user_id == REP
    api.client.post(f"{BASE}/{campaign_id}/enqueue-next")
    assert len(calls) == 1


def test_refused_group_switches_sender_without_resending_or_crossing_leads(api, monkeypatch):
    from forge_backend.core.crypto import encrypt_secret
    from forge_backend.models import OutboundReservation
    from forge_backend.services import email_campaign_engine as engine
    from forge_backend.services.email_transport import EmailRejected

    setup(api)
    api.db.seed(
        Mailbox(id="mb2", owner_user_id=REP, email_address="second@scottdaleinvestments.com", display_name="Second",
                enabled=True, smtp_host="smtp.example.com", smtp_port=587, smtp_use_tls=True,
                login_username="second@scottdaleinvestments.com", password_encrypted=encrypt_secret("synthetic-password")),
        Mailbox(id="personal", owner_user_id=owner, email_address="person@example.test", display_name="Personal",
                enabled=True, smtp_host="smtp.example.com", password_encrypted=encrypt_secret("synthetic-password")),
        LeadContactIdentity(id="ei2", lead_id="lead1", kind="email", normalized_value="second@example.com", display_value="Second@example.com"),
        LeadContactIdentity(id="ei3", lead_id="lead1", kind="email", normalized_value="blocked@example.com", display_value="Blocked@example.com"),
        Lead(id="lead2", external_id="L-2", owner_user_id=owner, company_name="Other Co", contact_name="Other Person"),
        LeadContactIdentity(id="ei4", lead_id="lead2", kind="email", normalized_value="other@example.com", display_value="Other@example.com"),
    )
    api.db.run(lambda session: set_primary_email(session))
    private = api.client.post(BASE, json={"name": "Private sender", "owner_user_id": owner,
        "sender_user_id": owner, "mailbox_id": "personal", "template_id": "et1"})
    assert private.status_code == 422
    response = api.client.post(BASE, json={"name": "Rotation", "owner_user_id": owner,
        "sender_user_id": owner, "mailbox_id": "mb1", "template_id": "et1", "sender_pool": [
            {"sender_user_id": owner, "mailbox_id": "mb1"},
            {"sender_user_id": REP, "mailbox_id": "mb2"}]})
    assert response.status_code == 200, response.text
    campaign_id = response.json()["id"]
    added = api.client.post(f"{BASE}/{campaign_id}/recipients/bulk", json={"recipients": [
        {"lead_id": "lead1", "email_address": "second@example.com"},
        {"lead_id": "lead1", "email_address": "jane@example.com"},
        {"lead_id": "lead1", "email_address": "blocked@example.com"},
        {"lead_id": "lead2", "email_address": "other@example.com"},
    ]})
    assert added.json()["accepted"] == 4
    api.db.seed(EmailOptOut(email_address="blocked@example.com", source="late-unsubscribe"))

    async def due_same_lead_first(session):
        from datetime import datetime, timedelta, timezone
        later = datetime.now(timezone.utc) + timedelta(days=1)
        rows = (await session.scalars(select(EmailCampaignRecipient).where(
            EmailCampaignRecipient.campaign_id == campaign_id))).all()
        for row in rows:
            row.scheduled_for = None if row.lead_id == "lead1" else later
        await session.commit()

    api.db.run(due_same_lead_first)
    review = api.client.get(f"{BASE}/{campaign_id}/audience-review").json()
    assert api.client.post(f"{BASE}/{campaign_id}/state", json={"action": "start",
        "reviewed_recipient_ids": [row["id"] for row in review]}).status_code == 200
    api.db.run(lambda session: update_window(session, campaign_id))
    calls = []

    def send(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise EmailRejected("Mail server rejected the message")
        return kwargs["message_id"]

    monkeypatch.setattr(engine, "decrypt_secret", lambda _value: "synthetic-password")
    monkeypatch.setattr(engine, "send_email", send)
    first = api.client.post(f"{BASE}/{campaign_id}/enqueue-next")
    assert first.status_code == 200, first.text
    assert first.json()["reason"] == "smtp_rejected"
    assert calls[0]["sender_address"] == "sender@scottdaleinvestments.com"
    assert calls[0]["to"] == "jane@example.com" and calls[0]["bcc"] == "second@example.com"
    assert "blocked@example.com" not in (calls[0]["bcc"] or "")
    assert "other@example.com" not in (calls[0]["bcc"] or "")
    api.db.run(lambda session: make_recipients_due(session, campaign_id))
    second = api.client.post(f"{BASE}/{campaign_id}/enqueue-next")
    assert second.status_code == 200, second.text
    assert second.json()["accepted"] is True
    assert calls[1]["sender_address"] == "second@scottdaleinvestments.com"
    assert calls[1]["to"] == "other@example.com" and calls[1]["bcc"] is None
    reservations = api.all(select(OutboundReservation).where(OutboundReservation.parent_id == campaign_id))
    assert len(reservations) == 3
    assert all(row.state == "recorded" for row in reservations)
    third = api.client.post(f"{BASE}/{campaign_id}/enqueue-next")
    assert third.json().get("accepted") is not True
    assert len(calls) == 2
    assert len(api.all(select(OutboundReservation).where(OutboundReservation.parent_id == campaign_id))) == 3
    rows = api.all(select(EmailCampaignRecipient).where(EmailCampaignRecipient.campaign_id == campaign_id))
    assert {row.email_address: row.status for row in rows} == {
        "jane@example.com": "failed", "second@example.com": "failed",
        "blocked@example.com": "skipped", "other@example.com": "accepted",
    }
    campaign = api.scalar(select(EmailCampaign).where(EmailCampaign.id == campaign_id))
    assert campaign.routing_index == 2 and campaign.state == "completed"


def test_pre_transmission_timeout_retries_the_unsent_recipient_once(api, monkeypatch):
    from unittest.mock import MagicMock
    from forge_backend.services import email_campaign_engine as engine
    from forge_backend.services import email_transport

    setup(api)
    campaign_id = create(api)
    assert add(api, campaign_id).json()["accepted"] == 1
    review = api.client.get(f"{BASE}/{campaign_id}/audience-review").json()
    assert api.client.post(f"{BASE}/{campaign_id}/state", json={"action": "start",
        "reviewed_recipient_ids": [row["id"] for row in review]}).status_code == 200
    api.db.run(lambda session: update_window(session, campaign_id))
    attempts = {"count": 0}

    def smtp(*_args, **_kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise TimeoutError("timed out")
        connection = MagicMock()
        connection.__enter__.return_value.send_message.return_value = {}
        return connection

    monkeypatch.setattr(email_transport.smtplib, "SMTP", smtp)
    monkeypatch.setattr(engine, "decrypt_secret", lambda _value: "synthetic-password")
    first = api.client.post(f"{BASE}/{campaign_id}/enqueue-next")
    assert first.status_code == 200, first.text
    assert first.json()["sent"] is False and first.json()["reason"] == "not_transmitted"
    assert attempts["count"] == 1
    parked = api.scalar(select(EmailCampaignRecipient))
    assert parked.status == "pending" and parked.sent_at is None and parked.message_id is None
    api.db.run(lambda session: make_recipients_due(session, campaign_id))
    second = api.client.post(f"{BASE}/{campaign_id}/enqueue-next")
    assert second.json()["accepted"] is True and second.json()["sent"] is False
    third = api.client.post(f"{BASE}/{campaign_id}/enqueue-next")
    assert third.json().get("accepted") is not True
    assert attempts["count"] == 2
    delivered = api.scalar(select(EmailCampaignRecipient))
    assert delivered.status == "accepted" and delivered.sent_at is None


def test_disconnect_during_message_stays_uncertain_and_is_not_retried(api, monkeypatch):
    import smtplib
    from unittest.mock import MagicMock
    from forge_backend.services import email_campaign_engine as engine
    from forge_backend.services import email_transport

    setup(api)
    campaign_id = create(api)
    assert add(api, campaign_id).json()["accepted"] == 1
    review = api.client.get(f"{BASE}/{campaign_id}/audience-review").json()
    assert api.client.post(f"{BASE}/{campaign_id}/state", json={"action": "start",
        "reviewed_recipient_ids": [row["id"] for row in review]}).status_code == 200
    api.db.run(lambda session: update_window(session, campaign_id))
    attempts = {"count": 0}

    def smtp(*_args, **_kwargs):
        attempts["count"] += 1
        connection = MagicMock()
        connection.__enter__.return_value.send_message.side_effect = smtplib.SMTPServerDisconnected("lost")
        return connection

    monkeypatch.setattr(email_transport.smtplib, "SMTP", smtp)
    monkeypatch.setattr(engine, "decrypt_secret", lambda _value: "synthetic-password")
    first = api.client.post(f"{BASE}/{campaign_id}/enqueue-next")
    assert first.json()["reason"] == "send_outcome_uncertain" and first.json()["sent"] is False
    api.db.run(lambda session: make_recipients_due(session, campaign_id))
    second = api.client.post(f"{BASE}/{campaign_id}/enqueue-next")
    assert second.json().get("accepted") is not True
    assert attempts["count"] == 1
    row = api.scalar(select(EmailCampaignRecipient))
    assert row.status == "uncertain" and row.sent_at is None


def test_pause_stops_dispatch_and_resume_sends_only_the_remaining_recipient(api, monkeypatch):
    from forge_backend.services import email_campaign_engine as engine

    setup(api)
    api.db.seed(
        Lead(id="lead2", external_id="L-2", owner_user_id=owner, company_name="Other Co", contact_name="Other Person"),
        LeadContactIdentity(id="ei4", lead_id="lead2", kind="email", normalized_value="other@example.com", display_value="Other@example.com"),
    )
    campaign_id = create(api)
    assert api.client.post(f"{BASE}/{campaign_id}/recipients/bulk", json={"recipients": [
        {"lead_id": "lead1", "email_address": "jane@example.com"},
        {"lead_id": "lead2", "email_address": "other@example.com"},
    ]}).json()["accepted"] == 2

    async def lead1_first(session):
        from datetime import datetime, timedelta, timezone
        later = datetime.now(timezone.utc) + timedelta(days=1)
        rows = (await session.scalars(select(EmailCampaignRecipient).where(
            EmailCampaignRecipient.campaign_id == campaign_id))).all()
        for row in rows:
            row.scheduled_for = None if row.lead_id == "lead1" else later
        await session.commit()

    api.db.run(lead1_first)
    review = api.client.get(f"{BASE}/{campaign_id}/audience-review").json()
    assert api.client.post(f"{BASE}/{campaign_id}/state", json={"action": "start",
        "reviewed_recipient_ids": [row["id"] for row in review]}).status_code == 200
    api.db.run(lambda session: update_window(session, campaign_id))
    calls = []

    def send(**kwargs):
        calls.append(kwargs)
        return kwargs["message_id"]

    monkeypatch.setattr(engine, "decrypt_secret", lambda _value: "synthetic-password")
    monkeypatch.setattr(engine, "send_email", send)
    assert api.client.post(f"{BASE}/{campaign_id}/enqueue-next").json()["accepted"] is True
    assert api.client.post(f"{BASE}/{campaign_id}/state", json={"action": "pause"}).status_code == 200
    paused = api.client.post(f"{BASE}/{campaign_id}/enqueue-next")
    assert paused.json()["reason"] == "campaign_not_running"
    assert len(calls) == 1
    api.db.run(lambda session: make_recipients_due(session, campaign_id))
    assert api.client.post(f"{BASE}/{campaign_id}/state", json={"action": "resume"}).status_code == 200
    resumed = api.client.post(f"{BASE}/{campaign_id}/enqueue-next")
    assert resumed.json()["accepted"] is True and resumed.json()["sent"] is False
    assert calls[1]["to"] == "other@example.com"
    assert api.client.post(f"{BASE}/{campaign_id}/enqueue-next").json().get("accepted") is not True
    assert len(calls) == 2
    rows = {row.email_address: row for row in api.all(select(EmailCampaignRecipient).where(EmailCampaignRecipient.campaign_id == campaign_id))}
    assert rows["jane@example.com"].status == "accepted" and rows["jane@example.com"].sent_at is None
    assert rows["other@example.com"].status == "accepted" and rows["other@example.com"].sent_at is None


def test_smtp_acceptance_is_not_sent_until_the_provider_sent_folder_matches(api, monkeypatch):
    from datetime import datetime, timezone
    from forge_backend.models import MailFolder, MailMessage
    from forge_backend.services import email_campaign_engine as engine

    setup(api)
    campaign_id = create(api)
    assert add(api, campaign_id).json()["accepted"] == 1
    review = api.client.get(f"{BASE}/{campaign_id}/audience-review").json()
    assert api.client.post(f"{BASE}/{campaign_id}/state", json={"action": "start",
        "reviewed_recipient_ids": [row["id"] for row in review]}).status_code == 200
    api.db.run(lambda session: update_window(session, campaign_id))

    def send(**kwargs):
        return kwargs["message_id"]

    monkeypatch.setattr(engine, "decrypt_secret", lambda _value: "synthetic-password")
    monkeypatch.setattr(engine, "send_email", send)
    result = api.client.post(f"{BASE}/{campaign_id}/enqueue-next")
    assert result.json()["accepted"] is True and result.json()["sent"] is False
    recipient = api.scalar(select(EmailCampaignRecipient).where(EmailCampaignRecipient.campaign_id == campaign_id))
    denied = api.client.post(f"{BASE}/{campaign_id}/recipients/{recipient.id}/reconcile", json={"confirmed_status": "sent"})
    assert denied.status_code == 409
    assert api.scalar(select(EmailCampaignRecipient).where(EmailCampaignRecipient.id == recipient.id)).status == "accepted"
    assert api.scalar(select(EmailCampaignRecipient).where(EmailCampaignRecipient.id == recipient.id)).sent_at is None

    async def wrong_copy(session):
        session.add(MailFolder(id="sentbox", mailbox_id="mb1", remote_name="Sent", display_name="Sent", special_use="\\Sent"))
        await session.flush()
        session.add(MailMessage(id="sent-copy", mailbox_id="mb1", folder_id="sentbox", remote_uid="100:1",
            message_id=recipient.message_id, sender_json={"address": "sender@scottdaleinvestments.com"},
            recipients_json={"to": [{"address": "someone-else@example.com"}]}, sent_at=datetime.now(timezone.utc)))
        await session.commit()

    api.db.run(wrong_copy)
    still_denied = api.client.post(f"{BASE}/{campaign_id}/recipients/{recipient.id}/reconcile", json={"confirmed_status": "sent"})
    assert still_denied.status_code == 409
    assert api.scalar(select(EmailCampaignRecipient).where(EmailCampaignRecipient.id == recipient.id)).sent_at is None

    async def matching_copy(session):
        message = await session.get(MailMessage, "sent-copy")
        message.recipients_json = {"to": [{"address": "jane@example.com"}]}
        await session.commit()

    api.db.run(matching_copy)
    confirmed = api.client.post(f"{BASE}/{campaign_id}/recipients/{recipient.id}/reconcile", json={"confirmed_status": "sent"})
    assert confirmed.status_code == 200, confirmed.text
    confirmed_row = api.scalar(select(EmailCampaignRecipient).where(EmailCampaignRecipient.id == recipient.id))
    assert confirmed_row.status == "sent" and confirmed_row.sent_at is not None


def test_bcc_recipient_reconciles_from_envelope_evidence_without_a_header(api, monkeypatch):
    from datetime import datetime, timezone
    from forge_backend.models import MailFolder, MailMessage
    from forge_backend.services import email_campaign_engine as engine

    setup(api)
    api.db.seed(LeadContactIdentity(id="ei2", lead_id="lead1", kind="email", normalized_value="second@example.com",
                                    display_value="Second@example.com"))
    api.db.run(lambda session: set_primary_email(session))
    campaign_id = create(api)
    added = api.client.post(f"{BASE}/{campaign_id}/recipients/bulk", json={"recipients": [
        {"lead_id": "lead1", "email_address": "jane@example.com"},
        {"lead_id": "lead1", "email_address": "second@example.com"},
    ]})
    assert added.json()["accepted"] == 2
    review = api.client.get(f"{BASE}/{campaign_id}/audience-review").json()
    assert api.client.post(f"{BASE}/{campaign_id}/state", json={"action": "start",
        "reviewed_recipient_ids": [row["id"] for row in review]}).status_code == 200
    api.db.run(lambda session: update_window(session, campaign_id))
    calls = []

    def send(**kwargs):
        calls.append(kwargs)
        return kwargs["message_id"]

    monkeypatch.setattr(engine, "decrypt_secret", lambda _value: "synthetic-password")
    monkeypatch.setattr(engine, "send_email", send)
    result = api.client.post(f"{BASE}/{campaign_id}/enqueue-next")
    assert result.json()["accepted"] is True and result.json()["sent"] is False
    assert calls[0]["to"] == "jane@example.com" and calls[0]["bcc"] == "second@example.com"
    assert "Bcc" not in calls[0]
    rows = {row.email_address: row for row in api.all(select(EmailCampaignRecipient).where(EmailCampaignRecipient.campaign_id == campaign_id))}
    assert rows["jane@example.com"].message_id == rows["second@example.com"].message_id

    async def sent_copy(session):
        session.add(MailFolder(id="sentbox", mailbox_id="mb1", remote_name="Sent", display_name="Sent", special_use="\\Sent"))
        await session.flush()
        session.add(MailMessage(mailbox_id="mb1", folder_id="sentbox", remote_uid="100:9",
            message_id=rows["jane@example.com"].message_id,
            sender_json={"address": "sender@scottdaleinvestments.com"},
            recipients_json={"to": [{"address": "jane@example.com"}]},
            sent_at=datetime.now(timezone.utc)))
        await session.commit()

    api.db.run(sent_copy)
    primary = api.client.post(f"{BASE}/{campaign_id}/recipients/{rows['jane@example.com'].id}/reconcile", json={"confirmed_status": "sent"})
    hidden = api.client.post(f"{BASE}/{campaign_id}/recipients/{rows['second@example.com'].id}/reconcile", json={"confirmed_status": "sent"})
    assert primary.status_code == 200, primary.text
    assert hidden.status_code == 200, hidden.text
    confirmed = {row.email_address: row.status for row in api.all(select(EmailCampaignRecipient).where(EmailCampaignRecipient.campaign_id == campaign_id))}
    assert confirmed == {"jane@example.com": "sent", "second@example.com": "sent"}


