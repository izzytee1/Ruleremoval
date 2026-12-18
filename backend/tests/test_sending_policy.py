"""Current outbound contract: record actual sends, no legacy global policy."""
from datetime import datetime, timezone
import asyncio
from unittest.mock import Mock
from sqlalchemy import select
from dbfixtures import temporary_database
from forge_backend.models import Lead, SendLog, User
from forge_backend.services import sending_policy
from forge_backend.services.sending_policy import record_send
from forge_backend.main import app
from routeutil import api_v1_routes
from test_routes_against_database import owner

MOMENT = datetime(2026, 9, 15, 12, tzinfo=timezone.utc)

def a_lead(lead_id="lead-1", owner=owner):
    return Lead(id=lead_id, external_id=f"E-{lead_id}", company_name="Acme", owner_user_id=owner, status="new")

def run_against(database, work):
    return database.run(work)

def test_obsolete_global_policy_and_approval_routes_absent():
    paths = {route.path for route in api_v1_routes(app)}
    assert not any('/sending-policy' in path or '/blast-approvals' in path for path in paths)
    assert not any(hasattr(sending_policy, name) for name in ('get_policy', 'check_send_allowed', 'acquire_dispatch_slot'))

def test_send_log_records_actual_attempt_without_creating_global_policy():
    db = Mock()
    row = asyncio.run(record_send(db, channel="sms", user_id=owner, destination="+12125550100", lead=a_lead(), device_id="phone-a", is_blast=True, moment=MOMENT))
    db.add.assert_called_once_with(row)
    assert (row.channel, row.user_id, row.lead_id, row.device_id, row.sent_at) == ("sms", owner, "lead-1", "phone-a", MOMENT)

def test_a_recorded_send_stores_what_the_limits_need():
    with temporary_database() as database:
        database.seed_identity(User(id=owner, username="fixture-owner", email="fixture-owner@example.test", display_name="Synthetic User", role="owner"))
        database.seed(a_lead())

        async def work(session):
            lead = await session.get(Lead, "lead-1")
            await record_send(session, channel="sms", user_id=owner, destination="+12125550100",
                              lead=lead, device_id="phone-a", is_blast=True, moment=MOMENT)
            await session.commit()
            return await session.scalar(select(SendLog))
        row = run_against(database, work)
        assert row.channel == "sms" and row.lead_id == "lead-1" and row.device_id == "phone-a"
        assert row.is_blast is True and row.user_id == owner



def test_whatsapp_acceptance_is_not_confirmed_send(monkeypatch):
    from unittest.mock import AsyncMock
    from forge_backend.services import inbound_sync, lead_identity
    from forge_backend.services.sending_policy import record_whatsapp_acceptance
    db = Mock()
    store = AsyncMock()
    attempt = AsyncMock()
    monkeypatch.setattr(inbound_sync, "store_whatsapp_message", store)
    monkeypatch.setattr(lead_identity, "mark_outbound_attempt", attempt)
    lead = a_lead()
    asyncio.run(record_whatsapp_acceptance(db, engine={"id": "fixture-wa", "status": "accepted"},
        user_id=owner, destination="+12125550100", body="fixture", lead=lead,
        campaign_recipient_id="job", connection_id="connection", moment=MOMENT, bridge_user_id="other-sender"))
    store.assert_awaited_once()
    attempt.assert_awaited_once_with(db, lead, owner, "whatsapp")
    event = db.add.call_args.args[0]
    assert event.event_type == "whatsapp_accepted"
    assert event.actor_user_id == owner and event.metadata_json["bridge_user_id"] == "other-sender"
    assert event.metadata_json["wa_message_id"] == "fixture-wa"
    assert event.metadata_json["campaign_recipient_id"] == "job"
    assert not isinstance(event, SendLog)
