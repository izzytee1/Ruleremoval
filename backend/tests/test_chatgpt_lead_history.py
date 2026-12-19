"""Selected-handset bridge history reads for an authorized CRM lead (rules 12, 30)."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

from dbfixtures import TEST_ORGANIZATION, temporary_database
from forge_backend.core.tenant_context import current_organization_id
from forge_backend.models import Lead, LeadContactIdentity, User
from forge_backend.services import aurora_lead_history, campaign_engine


def _user():
    user = User(id="rep-a", username="rep-a", email="rep-a@example.invalid",
                display_name="rep-a", role="rep", active=True)
    user._forge_organization_id = TEST_ORGANIZATION
    return user


def test_lead_history_reads_name_the_selected_handset(monkeypatch):
    with temporary_database() as database:
        database.seed_identity(_user())
        database.seed(
            Lead(id="shared", external_id="S", owner_user_id="rep-a"),
            LeadContactIdentity(lead_id="shared", kind="phone",
                                normalized_value="+12125550102", display_value="+12125550102"),
        )
        request = AsyncMock()
        monkeypatch.setattr(aurora_lead_history, "phone_request", request)
        monkeypatch.setattr(campaign_engine, "get_phone_devices", AsyncMock(return_value=[
            {"id": "handset", "connected": True, "owner_user_id": "rep-a",
             "bridge_connection_id": "pc-1"},
            {"id": "other", "connected": True, "owner_user_id": "rep-a",
             "bridge_connection_id": "pc-1"},
        ]))

        async def scenario(db):
            user = await db.get(User, "rep-a")
            user._forge_organization_id = TEST_ORGANIZATION
            lead = await db.get(Lead, "shared")
            token = current_organization_id.set(TEST_ORGANIZATION)
            try:
                request.return_value = {
                    "ok": True, "deviceId": "handset", "messages": [
                        {"deviceId": "handset", "folder": "Inbox", "handle": "h1",
                         "from": "+12125550102", "body": "selected", "date": "2026-12-18T15:00:00Z"},
                        {"deviceId": "other", "folder": "Inbox", "handle": "h2",
                         "from": "+12125550102", "body": "wrong handset", "date": "2026-12-18T16:00:00Z"},
                    ],
                }
                messages = await aurora_lead_history.cached_selected_lead_history(
                    db, user, lead, "handset", "messages", [])
                assert [row["body"] for row in messages] == ["selected"]
                assert request.await_args.args[:2] == ("GET", "/messages")
                assert request.await_args.kwargs["query"] == {"device": "device:handset", "limit": 500}
                assert request.await_args.kwargs["connection_id"] == "pc-1"

                request.return_value = {
                    "ok": True, "deviceId": "handset", "calls": [
                        {"deviceId": "handset", "type": "Incoming", "phone": "+12125550102",
                         "timestamp": "2026-12-18T15:00:00Z"},
                        {"deviceId": "other", "type": "Incoming", "phone": "+12125550102",
                         "timestamp": "2026-12-18T16:00:00Z"},
                    ],
                }
                calls = await aurora_lead_history.cached_selected_lead_history(
                    db, user, lead, "handset", "calls", [])
                assert [row["direction"] for row in calls] == ["inbound"]
                assert request.await_args.args[:2] == ("GET", "/calls")
                assert request.await_args.kwargs["query"] == {"device": "device:handset"}

                request.return_value = {
                    "ok": True, "deviceId": "other", "messages": [
                        {"deviceId": "other", "folder": "Inbox", "handle": "h3",
                         "from": "+12125550102", "body": "other phone cache",
                         "date": "2026-12-18T17:00:00Z"},
                    ],
                }
                mismatched = await aurora_lead_history.cached_selected_lead_history(
                    db, user, lead, "handset", "messages", [])
                assert mismatched == []

                request.reset_mock()
                empty = await aurora_lead_history.cached_selected_lead_history(
                    db, user, lead, None, "messages", [])
                assert empty == []
                request.assert_not_awaited()

                foreign = await aurora_lead_history.cached_selected_lead_history(
                    db, user, lead, "missing", "messages", [])
                assert foreign == []
                request.assert_not_awaited()
            finally:
                current_organization_id.reset(token)

        database.run(scenario)


def test_lead_history_ignores_unselected_or_foreign_handsets(monkeypatch):
    request = AsyncMock(side_effect=AssertionError("history read must not run"))
    monkeypatch.setattr(aurora_lead_history, "phone_request", request)
    user = SimpleNamespace(id="rep-a", role="rep")
    lead = SimpleNamespace(id="shared", external_id="S")
    import asyncio
    assert asyncio.run(aurora_lead_history.cached_selected_lead_history(
        None, user, lead, "", "messages", [])) == []
    request.assert_not_awaited()
