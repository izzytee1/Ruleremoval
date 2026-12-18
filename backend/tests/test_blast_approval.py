"""Campaign dispatch contract after removal of the legacy approval queue."""
from datetime import datetime, timezone
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import pytest
from fastapi import HTTPException
from sqlalchemy import select
from dbfixtures import temporary_database, seed_campaign_rows
from forge_backend.models import ActivityEvent, Lead, SendLog, SmsCampaign, SmsCampaignRecipient, SmsTemplate, User
from forge_backend.services import campaign_engine
from forge_backend.main import app
from routeutil import api_v1_routes
from test_routes_against_database import owner

MOMENT = datetime(2026, 9, 15, 15, tzinfo=timezone.utc)

def campaign_rows(recipient_status="pending"):
    return [
        User(id=owner, username="owner", email="owner@example.com", display_name="owner", role="owner", active=True),
        Lead(id="lead-1", external_id="E-1", company_name="Acme", owner_user_id=owner, status="attempted"),
        SmsTemplate(id="tpl", name="T", body="Hello", active=True),
        SmsCampaign(id="camp", name="Camp", owner_user_id=owner, template_id="tpl", state="running",
                    timezone="UTC", min_delay_seconds=1, max_delay_seconds=1,
                    routing_mode="least_used"),
        SmsCampaignRecipient(id="r1", campaign_id="camp", lead_id="lead-1", phone_number="+12125550100",
                             rendered_message="Hello", status=recipient_status),
    ]


def stub_engine(monkeypatch, sent):
    async def devices(refresh=False):
        return [{"id": "phone-a", "owner_user_id": owner, "name": "Phone A", "connected": True, "selected": True, "send_count": 0}]

    async def send(method, path, payload=None, query=None, authenticated=True, **_routing):
        sent.append(payload)
        return {"ok": True, "deviceId": "phone-a", "acceptedByPhone": True}

    monkeypatch.setattr(campaign_engine, "get_phone_devices", devices)
    monkeypatch.setattr(campaign_engine, "phone_request", send)


def drive(database, monkeypatch, sent):
    stub_engine(monkeypatch, sent)

    async def work(session):
        campaign = await session.get(SmsCampaign, "camp")
        result = await campaign_engine.enqueue_next_recipient(session, campaign, MOMENT)
        await session.commit()
        return result
    return database.run(work)


def test_a_first_blast_to_a_lead_goes_out_and_is_logged(monkeypatch):
    sent = []
    with temporary_database() as database:
        seed_campaign_rows(database, *campaign_rows())
        result = drive(database, monkeypatch, sent)
        assert result["accepted_by_phone"] is True and result["sent"] is False
        assert sent == [{"phone": "+12125550100", "message": "Hello", "deviceMode": "device:phone-a"}]

        log = database.run(lambda session: session.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "sms_accepted_by_phone")))
        assert log.actor_user_id == owner and log.metadata_json["device_id"] == "phone-a"
        assert log.metadata_json["campaign_recipient_id"] == "r1"
        assert database.run(lambda session: session.scalar(select(SendLog))) is None

        recipient = database.run(lambda session: session.get(SmsCampaignRecipient, "r1"))
        assert recipient.status == "accepted" and recipient.sent_at is None


def test_obsolete_campaign_approval_columns_and_routes_absent():
    assert 'audience_reviewed' not in SmsCampaign.__table__.columns
    assert 'blast_approved' not in SmsCampaignRecipient.__table__.columns
    assert not any('/blast-approvals' in route.path for route in api_v1_routes(app))

@pytest.mark.parametrize("visible", [True, False])
def test_delegated_campaign_checks_lead_access_as_campaign_owner(monkeypatch, visible):
    owner = SimpleNamespace(id="owner", role="owner")
    sender = SimpleNamespace(id="sender", role="rep")
    recipient = SimpleNamespace(lead_id="lead", phone_number="+12125550100")
    campaign = SimpleNamespace(owner_user_id=owner.id, sender_user_id=sender.id)
    async def member(_db, user_id):
        return owner if user_id == owner.id else sender
    monkeypatch.setattr(campaign_engine, "refresh_member_authorization", member)
    access = AsyncMock(return_value=SimpleNamespace(id="lead") if visible else None)
    monkeypatch.setattr(campaign_engine, "require_phone_recipient_access", access)
    if visible:
        assert asyncio.run(campaign_engine.authorize_campaign_recipient(Mock(), campaign, recipient, "sms")) == (owner, sender)
    else:
        with pytest.raises(HTTPException) as exc:
            asyncio.run(campaign_engine.authorize_campaign_recipient(Mock(), campaign, recipient, "sms"))
        assert exc.value.status_code == 404
    assert access.call_args.args[1] is owner

