"""Incoming texts and email replies reaching the right lead.

The point of this file is the chain that did not exist before: a message
arrives, it is matched to the lead it came from, that lead's status moves on
its own, and the rep who owns the lead is told. Both channels are driven
end to end against a real database, with only the phone engine and the IMAP
server stubbed, since those are out-of-process.
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
import asyncio

import pytest
from sqlalchemy import select

from dbfixtures import temporary_database
from forge_backend.core.database import as_utc
from forge_backend.models import (
    ActivityEvent,
    Lead,
    LeadContactIdentity,
    Mailbox,
    MailFolder,
    MailMessage,
    Notification,
    Organization,
    PhoneCallLog,
    PhoneMessage,
    SmsOptOut,
    User,
)
from forge_backend.services import inbound_sync
from forge_backend.services.bridge_registry import phone_bridges
from forge_backend.services.inbound_sync import (
    process_mail_messages,
    process_phone_calls,
    process_phone_messages,
    store_phone_calls,
    store_phone_messages,
    sync_inbound_calls,
    sync_inbound_email,
    sync_inbound_sms,
    sync_inbound_whatsapp,
)
from forge_backend.services.notifications import notify
from forge_backend.services.phone_engine import PhoneEngineError
from forge_backend.services.wa_engine import WaEngineError
from test_routes_against_database import ADMIN, REP, owner, api  # noqa: F401  (shared fixture)


def people():
    return [
        User(id=owner, username="owner", email="owner@example.com", display_name="owner", role="owner", active=True),
        User(id=REP, username="rep", email="rep@example.com", display_name="Rep One", role="rep", active=True),
    ]


def a_lead(lead_id="lead-1", owner=REP, phone="+12125550100", email="buyer@example.com"):
    rows = [Lead(id=lead_id, external_id=f"E-{lead_id}", company_name="Acme", owner_user_id=owner, status="new")]
    if phone:
        rows.append(LeadContactIdentity(id=f"{lead_id}-p", lead_id=lead_id, kind="phone", normalized_value=phone, display_value=phone))
    if email:
        rows.append(LeadContactIdentity(id=f"{lead_id}-e", lead_id=lead_id, kind="email", normalized_value=email, display_value=email))
    return rows


@pytest.fixture
def connected_phone_bridge(monkeypatch):
    # Simulate the authenticated tenant's bridge, not a global fallback.
    relay = SimpleNamespace(owner_user_id=REP, connection_id="fixture-bridge")
    monkeypatch.setattr(phone_bridges, "connected_relays", lambda *args, **kwargs: [relay])
    return relay


def simulated_inventory():
    return {"ok": True, "devices": [{"id": "phone-a", "bluetoothConnectionStatus": "Connected"}]}


def engine_message(**overrides):
    base = {
        "handle": "h1", "deviceId": "phone-a", "folder": "Inbox",
        "from": "+1 (212) 555-0100", "to": "+12125559999",
        "body": "Yes please call me", "date": "2026-09-15T12:00:00Z",
    }
    base.update(overrides)
    return base


# --------------------------------------------------------------------------
# Storing what the phone handed over
# --------------------------------------------------------------------------

def test_an_inbound_text_is_stored_with_its_number_normalised():
    with temporary_database() as database:
        async def work(session):
            stored = await store_phone_messages(session, [engine_message()])
            await session.commit()
            return stored
        stored = database.run(work)
        assert len(stored) == 1
        row = database.run(lambda session: session.scalar(select(PhoneMessage)))
        assert row.phone_number == "+12125550100"       # normalised from "+1 (212) 555-0100"
        assert row.direction == "inbound" and row.body == "Yes please call me"
        assert as_utc(row.occurred_at) == datetime(2026, 9, 15, 12, tzinfo=timezone.utc)


def test_storing_thesame_text_twice_keeps_one_copy():
    with temporary_database() as database:
        async def work(session):
            await store_phone_messages(session, [engine_message()])
            await session.commit()
            second = await store_phone_messages(session, [engine_message()])
            await session.commit()
            return second
        assert database.run(work) == []
        assert len(database.run(lambda session: _all(session, PhoneMessage))) == 1


async def _all(session, model):
    return list((await session.scalars(select(model))).all())


def test_a_sent_text_is_stored_as_outbound_against_the_number_it_went_to():
    with temporary_database() as database:
        async def work(session):
            await store_phone_messages(session, [engine_message(folder="Sent", to="+1 212 555 0100")])
            await session.commit()
            return await session.scalar(select(PhoneMessage))
        row = database.run(work)
        assert row.direction == "outbound" and row.phone_number == "+12125550100"


@pytest.mark.parametrize("message", [
    {"handle": "", "deviceId": "phone-a", "from": "+12125550100"},
    {"handle": "h1", "deviceId": "", "from": "+12125550100"},
    {"handle": "h1", "deviceId": "phone-a", "from": ""},
])
def test_a_message_missing_its_key_fields_is_skipped(message):
    with temporary_database() as database:
        async def work(session):
            stored = await store_phone_messages(session, [message])
            await session.commit()
            return stored
        assert database.run(work) == []


def test_the_engine_may_use_capitalised_field_names():
    with temporary_database() as database:
        async def work(session):
            await store_phone_messages(session, [{
                "Handle": "h9", "DeviceId": "phone-b", "Folder": "Inbox",
                "From": "+12125550100", "Body": "Hi", "Date": "20260915T120000Z"}])
            await session.commit()
            return await session.scalar(select(PhoneMessage))
        row = database.run(work)
        assert row.remote_handle == "h9" and row.device_id == "phone-b"
        assert as_utc(row.occurred_at) == datetime(2026, 9, 15, 12, tzinfo=timezone.utc)


def test_an_unreadable_date_leaves_the_timestamp_empty_rather_than_failing():
    with temporary_database() as database:
        async def work(session):
            await store_phone_messages(session, [engine_message(date="not a date")])
            await session.commit()
            return await session.scalar(select(PhoneMessage))
        assert database.run(work).occurred_at is None


# --------------------------------------------------------------------------
# Matching a text to a lead and moving its status
# --------------------------------------------------------------------------

def test_an_inbound_text_moves_its_lead_to_engaging_and_tells_the_owner():
    with temporary_database() as database:
        database.seed(*people(), *a_lead())

        async def work(session):
            await store_phone_messages(session, [engine_message()])
            result = await process_phone_messages(session)
            await session.commit()
            return result
        result = database.run(work)
        assert result == {"processed": 1, "matched": 1}

        lead = database.run(lambda session: session.get(Lead, "lead-1"))
        assert lead.status == "engaging" and lead.attempted is True

        message = database.run(lambda session: session.scalar(select(PhoneMessage)))
        assert message.lead_id == "lead-1" and message.inbound_processed_at is not None

        note = database.run(lambda session: session.scalar(select(Notification)))
        assert note.user_id == REP and note.kind == "sms_reply" and note.lead_id == "lead-1"
        assert "Yes please call me" in note.body

        event = database.run(lambda session: session.scalar(
            select(ActivityEvent).where(ActivityEvent.event_type == "sms_reply_received")))
        assert event is not None


def test_a_stop_reply_moves_the_lead_to_ignore_and_adds_the_opt_out():
    with temporary_database() as database:
        database.seed(*people(), *a_lead())

        async def work(session):
            await store_phone_messages(session, [engine_message(body="STOP")])
            await process_phone_messages(session)
            await session.commit()
        database.run(work)

        lead = database.run(lambda session: session.get(Lead, "lead-1"))
        assert lead.status == "ignore" and lead.unsubscribed is True
        assert database.run(lambda session: session.get(SmsOptOut, "+12125550100")) is not None


def test_a_text_from_an_unknown_number_is_marked_processed_without_a_lead():
    with temporary_database() as database:
        database.seed(*people(), *a_lead())

        async def work(session):
            await store_phone_messages(session, [engine_message(from_="x", **{"from": "+15555550199"})])
            result = await process_phone_messages(session)
            await session.commit()
            return result
        assert database.run(work) == {"processed": 1, "matched": 0}
        row = database.run(lambda session: session.scalar(select(PhoneMessage)))
        assert row.lead_id is None and row.inbound_processed_at is not None
        assert database.run(lambda session: _all(session, Notification)) == []


def test_processing_runs_again_without_re_filing_thesame_reply():
    with temporary_database() as database:
        database.seed(*people(), *a_lead())

        async def work(session):
            await store_phone_messages(session, [engine_message()])
            first = await process_phone_messages(session)
            await session.commit()
            second = await process_phone_messages(session)
            await session.commit()
            return first, second
        first, second = database.run(work)
        assert first["matched"] == 1 and second == {"processed": 0, "matched": 0}
        assert len(database.run(lambda session: _all(session, Notification))) == 1


def test_an_outbound_text_never_moves_a_lead_status():
    with temporary_database() as database:
        database.seed(*people(), *a_lead())

        async def work(session):
            await store_phone_messages(session, [engine_message(folder="Sent", to="+12125550100")])
            result = await process_phone_messages(session)
            await session.commit()
            return result
        assert database.run(work) == {"processed": 0, "matched": 0}
        assert database.run(lambda session: session.get(Lead, "lead-1")).status == "new"


# --------------------------------------------------------------------------
# The SMS pull as a whole
# --------------------------------------------------------------------------

def test_sync_pulls_from_the_phone_then_files_what_arrived(monkeypatch, connected_phone_bridge):
    calls = []

    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        calls.append((method, path))
        assert _routing == {"user_id": REP, "connection_id": "fixture-bridge"}
        if path == "/devices":
            return simulated_inventory()
        if path == "/refresh-inbox":
            assert query["device"] == "device:phone-a"
        if path == "/messages":
            return {"ok": True, "messages": [engine_message()]}
        return {"ok": True}

    monkeypatch.setattr(inbound_sync, "phone_request", fake_phone_request)
    with temporary_database() as database:
        database.seed(*people(), *a_lead())

        async def work(session):
            result = await sync_inbound_sms(session)
            await session.commit()
            return result
        result = database.run(work)
        assert result == {"ok": True, "stored": 1, "processed": 1, "matched": 1}
        assert ("POST", "/refresh-inbox") in calls and ("GET", "/messages") in calls
        assert database.run(lambda session: session.get(Lead, "lead-1")).status == "engaging"


def test_a_phone_out_of_reach_is_reported_without_raising(monkeypatch, connected_phone_bridge):
    async def unreachable(*_args, **_kwargs):
        raise PhoneEngineError("Phone engine is unavailable")

    monkeypatch.setattr(inbound_sync, "phone_request", unreachable)
    with temporary_database() as database:
        async def work(session):
            result = await sync_inbound_sms(session)
            await session.commit()
            return result
        result = database.run(work)
        assert result["ok"] is False and "unavailable" in result["error"]
        assert result["stored"] == 0 and result["matched"] == 0


# --------------------------------------------------------------------------
# WhatsApp replies pulled from wa-engine (real bug, found live: this used to
# only run when a human hit POST /wa/refresh-inbound by hand, and even then
# never told the lead's owner -- confirmed with a real inbound WhatsApp
# message that reached wa-engine but never surfaced anywhere in the CRM)
# --------------------------------------------------------------------------

@pytest.fixture
def connected_wa_bridge(monkeypatch):
    from forge_backend.services.bridge_registry import wa_bridges
    relay = SimpleNamespace(owner_user_id=REP, connection_id="wa-fixture")
    monkeypatch.setattr(wa_bridges, "connected_relays", lambda *args, **kwargs: [relay])
    return relay


def test_a_whatsapp_reply_moves_its_lead_to_engaging_and_tells_the_owner(monkeypatch, connected_wa_bridge):
    async def fake_wa_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        if path == "/provider-identity":
            return {"account": "synthetic-wa-account"}
        assert path.startswith("/messages")
        return {"messages": [{"id": "synthetic-wa-message", "waId": "12125550100@s.whatsapp.net", "from": "12125550100", "text": "Sounds good", "timestamp": 1_700_000_000_000}]}

    monkeypatch.setattr(inbound_sync, "wa_request", fake_wa_request)
    with temporary_database() as database:
        database.seed(*people(), *a_lead())

        async def work(session):
            result = await sync_inbound_whatsapp(session)
            notification = await session.scalar(select(Notification).where(Notification.kind == "whatsapp_reply"))
            lead = await session.get(Lead, "lead-1")
            await session.commit()
            return result, notification, lead.status
        result, notification, status = database.run(work)
        assert result == {"ok": True, "received": 1, "matched": 1}
        assert notification is not None and notification.user_id == REP
        assert status == "engaging"


def test_a_whatsapp_stop_reply_unsubscribes_the_lead(monkeypatch, connected_wa_bridge):
    async def fake_wa_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        if path == "/provider-identity":
            return {"account": "synthetic-wa-account"}
        return {"messages": [{"id": "synthetic-wa-message", "waId": "12125550100@s.whatsapp.net", "from": "12125550100", "text": "STOP", "timestamp": 1_700_000_000_000}]}

    monkeypatch.setattr(inbound_sync, "wa_request", fake_wa_request)
    with temporary_database() as database:
        database.seed(*people(), *a_lead())

        async def work(session):
            await sync_inbound_whatsapp(session)
            lead = await session.get(Lead, "lead-1")
            await session.commit()
            return lead.status, lead.unsubscribed
        status, unsubscribed = database.run(work)
        assert (status, unsubscribed) == ("ignore", True)


def test_whatsapp_sync_never_re_files_thesame_message_twice(monkeypatch, connected_wa_bridge):
    # A real wa-engine only returns messages after the given `since` --
    # simulate that instead of always handing back the same message, or this
    # test can't tell "asked with an advanced cursor" from "re-filed it".
    message_ms = 1_700_000_000_000
    calls = []

    async def fake_wa_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        if path == "/provider-identity":
            return {"account": "synthetic-wa-account"}
        calls.append(path)
        since_ms = int(path.split("since=")[1])
        # Real wa-engine excludes a message exactly at `since` (session.js:
        # `m.timestamp > sinceTs`), not <=.
        messages = [{"id": "synthetic-wa-message", "waId": "12125550100@s.whatsapp.net", "from": "12125550100", "text": "Hi", "timestamp": message_ms}] if since_ms < message_ms else []
        return {"messages": messages}

    monkeypatch.setattr(inbound_sync, "wa_request", fake_wa_request)
    with temporary_database() as database:
        database.seed(*people(), *a_lead())

        async def work(session):
            first = await sync_inbound_whatsapp(session)
            await session.commit()
            second = await sync_inbound_whatsapp(session)
            await session.commit()
            return first, second
        first, second = database.run(work)
        assert first["matched"] == 1
        # The overlap fetches it again, but storage-level dedup does not
        # create another reply or count it as newly received.
        assert second["received"] == 0
        assert len(calls) == 2


def test_whatsapp_sync_recovers_a_later_message_with_thesame_timestamp(monkeypatch, connected_wa_bridge):
    timestamp = 1_700_000_000_000
    batch = [{"id": "wa-first", "from": "12125550100", "text": "First", "timestamp": timestamp}]
    cursors = []

    async def fake_wa_request(_method, path, **_routing):
        if path == "/provider-identity":
            return {"account": "synthetic-wa-account"}
        since = int(path.split("since=")[1])
        cursors.append(since)
        return {"messages": [item for item in batch if item["timestamp"] > since]}

    monkeypatch.setattr(inbound_sync, "wa_request", fake_wa_request)
    with temporary_database() as database:
        database.seed(*people(), *a_lead())

        async def work(session):
            first = await sync_inbound_whatsapp(session)
            await session.commit()
            batch.append({"id": "wa-second", "from": "12125550100", "text": "Second", "timestamp": timestamp})
            second = await sync_inbound_whatsapp(session)
            await session.commit()
            return first, second

        first, second = database.run(work)
        assert first["received"] == second["received"] == 1
        assert cursors[1] < timestamp
        assert len(database.run(lambda session: _all(session, PhoneMessage))) == 2
        assert len(database.run(lambda session: _all(session, Notification))) == 2


def test_corrupt_whatsapp_batch_does_not_advance_cursor(monkeypatch, connected_wa_bridge):
    timestamp = 1_700_000_000_000
    batch = [{"from": "12125550100", "text": "First", "timestamp": timestamp}]
    cursors = []
    async def fake_wa_request(_method, path, **_routing):
        if path == "/provider-identity":
            return {"account": "synthetic-wa-account"}
        cursors.append(int(path.split("since=")[1]))
        return {"messages": batch}
    monkeypatch.setattr(inbound_sync, "wa_request", fake_wa_request)
    with temporary_database() as database:
        database.seed(*people(), *a_lead())
        async def work(session):
            first = await sync_inbound_whatsapp(session)
            await session.commit()
            assert first["ok"] is False and first["received"] == 0
            assert not (await session.scalars(select(PhoneMessage))).all()
            batch[0]["id"] = "real-provider-id"
            second = await sync_inbound_whatsapp(session)
            await session.commit()
            assert second["ok"] is True and second["received"] == 1
            assert cursors == [0, 0]
            assert len((await session.scalars(select(PhoneMessage))).all()) == 1
        database.run(work)


def test_a_wa_engine_outage_is_reported_without_raising(monkeypatch, connected_wa_bridge):
    async def unreachable(*_args, **_kwargs):
        raise WaEngineError("WA engine is unavailable")

    monkeypatch.setattr(inbound_sync, "wa_request", unreachable)
    with temporary_database() as database:
        async def work(session):
            result = await sync_inbound_whatsapp(session)
            await session.commit()
            return result
        result = database.run(work)
        assert result["ok"] is False and "unavailable" in result["error"]


# --------------------------------------------------------------------------
# Call history pulled off the phone's own PBAP call log
# --------------------------------------------------------------------------

def engine_call(**overrides):
    base = {
        "deviceId": "phone-a", "type": "Missed", "name": "",
        "phone": "+1 (212) 555-0100", "timestamp": "2026-09-15T12:00:00Z",
    }
    base.update(overrides)
    return base


def test_a_missed_call_is_stored_with_its_number_normalised():
    with temporary_database() as database:
        async def work(session):
            stored = await store_phone_calls(session, [engine_call()])
            await session.commit()
            return stored
        stored = database.run(work)
        assert len(stored) == 1
        row = database.run(lambda session: session.scalar(select(PhoneCallLog)))
        assert row.phone_number == "+12125550100"
        assert row.direction == "missed"
        assert as_utc(row.occurred_at) == datetime(2026, 9, 15, 12, tzinfo=timezone.utc)


def test_storing_thesame_call_twice_keeps_one_copy():
    with temporary_database() as database:
        async def work(session):
            await store_phone_calls(session, [engine_call()])
            await session.commit()
            second = await store_phone_calls(session, [engine_call()])
            await session.commit()
            return second
        assert database.run(work) == []
        assert len(database.run(lambda session: _all(session, PhoneCallLog))) == 1


@pytest.mark.parametrize("call", [
    {"deviceId": "", "type": "Missed", "phone": "+12125550100", "timestamp": "2026-09-15T12:00:00Z"},
    {"deviceId": "phone-a", "type": "Missed", "phone": "", "timestamp": "2026-09-15T12:00:00Z"},
    {"deviceId": "phone-a", "type": "Missed", "phone": "+12125550100", "timestamp": ""},
])
def test_a_call_missing_its_key_fields_is_skipped(call):
    with temporary_database() as database:
        async def work(session):
            stored = await store_phone_calls(session, [call])
            await session.commit()
            return stored
        assert database.run(work) == []


@pytest.mark.parametrize("call_type,expected", [("Incoming", "inbound"), ("Outgoing", "outbound"), ("Missed", "missed"), ("Unknown", "unknown")])
def test_call_type_maps_to_direction(call_type, expected):
    with temporary_database() as database:
        async def work(session):
            await store_phone_calls(session, [engine_call(type=call_type)])
            await session.commit()
            return await session.scalar(select(PhoneCallLog))
        assert database.run(work).direction == expected


def test_a_missed_call_matched_to_a_lead_notifies_the_owner():
    with temporary_database() as database:
        database.seed(*people(), *a_lead())

        async def work(session):
            await store_phone_calls(session, [engine_call()])
            result = await process_phone_calls(session)
            await session.commit()
            return result
        result = database.run(work)
        assert result == {"processed": 1, "matched": 1}

        call = database.run(lambda session: session.scalar(select(PhoneCallLog)))
        assert call.lead_id == "lead-1" and call.inbound_processed_at is not None

        note = database.run(lambda session: session.scalar(select(Notification)))
        assert note.user_id == REP and note.kind == "missed_call" and note.lead_id == "lead-1"


def test_an_answered_call_is_matched_but_does_not_notify():
    with temporary_database() as database:
        database.seed(*people(), *a_lead())

        async def work(session):
            await store_phone_calls(session, [engine_call(type="Incoming")])
            result = await process_phone_calls(session)
            await session.commit()
            return result
        result = database.run(work)
        assert result == {"processed": 1, "matched": 1}
        assert database.run(lambda session: _all(session, Notification)) == []


def test_a_call_from_an_unknown_number_is_marked_processed_without_a_lead():
    with temporary_database() as database:
        database.seed(*people(), *a_lead())

        async def work(session):
            await store_phone_calls(session, [engine_call(phone="+15555550199")])
            result = await process_phone_calls(session)
            await session.commit()
            return result
        assert database.run(work) == {"processed": 1, "matched": 0}
        row = database.run(lambda session: session.scalar(select(PhoneCallLog)))
        assert row.lead_id is None and row.inbound_processed_at is not None


def test_call_processing_runs_again_without_re_notifying():
    with temporary_database() as database:
        database.seed(*people(), *a_lead())

        async def work(session):
            await store_phone_calls(session, [engine_call()])
            first = await process_phone_calls(session)
            await session.commit()
            second = await process_phone_calls(session)
            await session.commit()
            return first, second
        first, second = database.run(work)
        assert first["matched"] == 1 and second == {"processed": 0, "matched": 0}
        assert len(database.run(lambda session: _all(session, Notification))) == 1


def test_call_sync_pulls_from_the_phone_then_files_what_arrived(monkeypatch, connected_phone_bridge):
    calls_made = []

    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        calls_made.append((method, path))
        assert _routing == {"user_id": REP, "connection_id": "fixture-bridge"}
        if path == "/devices":
            return simulated_inventory()
        if path == "/refresh-calls":
            assert query["device"] == "device:phone-a"
        if path == "/calls":
            return {"ok": True, "calls": [engine_call()]}
        return {"ok": True}

    monkeypatch.setattr(inbound_sync, "phone_request", fake_phone_request)
    with temporary_database() as database:
        database.seed(*people(), *a_lead())

        async def work(session):
            result = await sync_inbound_calls(session)
            await session.commit()
            return result
        result = database.run(work)
        assert result == {"ok": True, "stored": 1, "processed": 1, "matched": 1}
        assert ("POST", "/refresh-calls") in calls_made and ("GET", "/calls") in calls_made


def test_a_phone_out_of_reach_is_reported_without_raising_for_calls(monkeypatch, connected_phone_bridge):
    async def unreachable(*_args, **_kwargs):
        raise PhoneEngineError("Phone engine is unavailable")

    monkeypatch.setattr(inbound_sync, "phone_request", unreachable)
    with temporary_database() as database:
        async def work(session):
            result = await sync_inbound_calls(session)
            await session.commit()
            return result
        result = database.run(work)
        assert result["ok"] is False and "unavailable" in result["error"]
        assert result["stored"] == 0 and result["matched"] == 0


def test_the_call_history_route_scopes_by_owner(api):
    api.db.seed(*a_lead("lead-1", owner=owner), *a_lead("lead-2", owner=REP, phone="+12125550200", email=None))
    api.db.seed(
        PhoneCallLog(id="c1", device_id="phone-a", call_key="k1", phone_number="+12125550100",
                     direction="missed", lead_id="lead-1"),
        PhoneCallLog(id="c2", device_id="phone-b", call_key="k2", phone_number="+12125550200",
                     direction="missed", lead_id="lead-2"),
    )
    assert {row["id"] for row in api.client.get("/api/v1/communications/calls/history").json()} == {"c1", "c2"}


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_rep_calls_history_respects_owner_privacy_toggle(api):
    api.db.seed(*a_lead("lead-1", owner=owner), *a_lead("lead-2", owner=REP, phone="+12125550200", email=None))
    api.db.seed(
        PhoneCallLog(id="c1", device_id="phone-a", call_key="k1", phone_number="+12125550100",
                     direction="missed", lead_id="lead-1"),
        PhoneCallLog(id="c2", device_id="phone-b", call_key="k2", phone_number="+12125550200",
                     direction="missed", lead_id="lead-2"),
    )
    assert {row["id"] for row in api.client.get("/api/v1/communications/calls/history").json()} == {'c2', 'c1'}
    async def protect(db):
        org = await db.scalar(select(Organization))
        org.owner_leads_private = True
        await db.commit()
    api.db.run(protect)
    assert [row["id"] for row in api.client.get("/api/v1/communications/calls/history").json()] == ["c2"]


# --------------------------------------------------------------------------
# Email replies
# --------------------------------------------------------------------------

def mail_rows(sender="buyer@example.com", processed=False):
    return [
        Mailbox(id="mb-1", owner_user_id=REP, email_address="rep@scottdaleinvestments.com", display_name="Rep",
                imap_host="imap.example.com", password_encrypted="", sync_state="connected"),
        MailFolder(id="f-1", mailbox_id="mb-1", remote_name="INBOX", display_name="INBOX"),
        MailMessage(id="m-1", mailbox_id="mb-1", folder_id="f-1", remote_uid="1",
                    sender_json={"name": "Buyer", "address": sender}, subject="Re: your quote",
                    body_text="Sounds good, call me", recipients_json={"to": []},
                    inbound_processed_at=datetime.now(timezone.utc) if processed else None),
    ]


def test_an_email_reply_moves_its_lead_and_notifies_the_owner():
    with temporary_database() as database:
        database.seed(*people(), *a_lead(), *mail_rows())

        async def work(session):
            result = await process_mail_messages(session)
            await session.commit()
            return result
        assert database.run(work) == {"processed": 1, "matched": 1, "bounced": 0}

        lead = database.run(lambda session: session.get(Lead, "lead-1"))
        assert lead.status == "engaging"

        message = database.run(lambda session: session.get(MailMessage, "m-1"))
        assert message.lead_id == "lead-1" and message.inbound_processed_at is not None

        note = database.run(lambda session: session.scalar(select(Notification)))
        assert note.kind == "email_reply" and note.user_id == REP
        assert note.title == "Email reply from buyer@example.com"


def test_an_email_unsubscribe_reply_moves_the_lead_to_ignore():
    with temporary_database() as database:
        database.seed(*people(), *a_lead())
        rows = mail_rows()
        rows[2].body_text = "Please unsubscribe me"
        database.seed(*rows)

        async def work(session):
            await process_mail_messages(session)
            await session.commit()
        database.run(work)
        lead = database.run(lambda session: session.get(Lead, "lead-1"))
        assert lead.status == "ignore" and lead.unsubscribed is True


def test_an_email_from_a_stranger_is_marked_processed_with_no_lead():
    with temporary_database() as database:
        database.seed(*people(), *a_lead(), *mail_rows(sender="stranger@nowhere.test"))

        async def work(session):
            result = await process_mail_messages(session)
            await session.commit()
            return result
        assert database.run(work) == {"processed": 1, "matched": 0, "bounced": 0}
        assert database.run(lambda session: session.get(MailMessage, "m-1")).lead_id is None


def test_an_already_processed_email_is_left_alone():
    with temporary_database() as database:
        database.seed(*people(), *a_lead(), *mail_rows(processed=True))

        async def work(session):
            result = await process_mail_messages(session)
            await session.commit()
            return result
        assert database.run(work) == {"processed": 0, "matched": 0, "bounced": 0}
        assert database.run(lambda session: session.get(Lead, "lead-1")).status == "new"


def test_an_email_with_no_sender_address_is_skipped_safely():
    with temporary_database() as database:
        rows = mail_rows()
        rows[2].sender_json = {}
        database.seed(*people(), *a_lead(), *rows)

        async def work(session):
            result = await process_mail_messages(session)
            await session.commit()
            return result
        assert database.run(work) == {"processed": 1, "matched": 0, "bounced": 0}


def test_a_send_only_mailbox_is_never_polled_for_incoming_mail(monkeypatch):
    def must_not_sync(*_args, **_kwargs):
        raise AssertionError("a send-only mailbox must not be polled")

    monkeypatch.setattr(inbound_sync, "sync_mailbox", must_not_sync)
    with temporary_database() as database:
        database.seed(*people(), Mailbox(
            id="mb-send", owner_user_id=owner, email_address="blast@scottdaleinvestments.com", display_name="Blast",
            imap_host="imap.example.com", password_encrypted="not-empty", send_only=True))

        async def work(session):
            result = await sync_inbound_email(session)
            await session.commit()
            return result
        assert database.run(work)["mailboxes_synced"] == 0


def test_a_mailbox_that_refuses_the_login_is_marked_without_stopping_the_others(monkeypatch):
    from forge_backend.core.crypto import encrypt_secret
    from forge_backend.services.mail_fetch import MailFetchError

    async def refusing_sync(_db, mailbox, _password, **_kwargs):
        if mailbox.id == "mb-bad":
            raise MailFetchError("Email login was refused")
        return {"folders_synced": 1, "messages_imported": 0}

    monkeypatch.setattr(inbound_sync, "sync_mailbox", refusing_sync)
    with temporary_database() as database:
        database.seed(
            *people(),
            Mailbox(id="mb-bad", owner_user_id=REP, email_address="bad@scottdaleinvestments.com", display_name="Bad",
                    imap_host="imap.example.com", password_encrypted=encrypt_secret("pw")),
            Mailbox(id="mb-good", owner_user_id=REP, email_address="good@scottdaleinvestments.com", display_name="Good",
                    imap_host="imap.example.com", password_encrypted=encrypt_secret("pw")),
        )

        async def work(session):
            result = await sync_inbound_email(session)
            await session.commit()
            return result
        result = database.run(work)
        assert result["mailboxes_synced"] == 1 and result["mailboxes_failed"] == 1
        bad = database.run(lambda session: session.get(Mailbox, "mb-bad"))
        assert bad.sync_state == "error" and bad.last_sync_error == "Email login was refused"


# --------------------------------------------------------------------------
# Notifications, and the routes a rep reads them through
# --------------------------------------------------------------------------

def test_a_notification_records_what_the_rep_needs_to_see():
    with temporary_database() as database:
        database.seed(*people())

        async def work(session):
            await notify(session, user_id=REP, kind="sms_reply", title="Reply", body="hello",
                         channel="sms", lead_id="lead-1", metadata={"status": "engaging"})
            await session.commit()
            return await session.scalar(select(Notification))
        row = database.run(work)
        assert row.user_id == REP and row.read_at is None
        assert row.metadata_json == {"status": "engaging"}


def test_owner_sees_shared_notifications(api):
    api.db.seed(Notification(id="mine", user_id=owner, kind="sms_reply", title="Mine"),
                Notification(id="theirs", user_id=REP, kind="sms_reply", title="Theirs"))
    body = api.client.get("/api/v1/notifications").json()
    assert {row["id"] for row in body["notifications"]} == {"mine", "theirs"}
    assert body["unread"] == 2


def test_notifications_can_be_filtered_and_marked_read(api):
    api.db.seed(Mailbox(id="shared-mail", owner_user_id=owner, email_address="test@scottdaleinvestments.com", display_name="Work"))
    api.db.seed(
        Notification(id="n1", user_id=owner, kind="sms_reply", channel="sms", title="Text"),
        Notification(id="n2", user_id=owner, kind="email_reply", channel="email", title="Email", metadata_json={"mailbox_id": "shared-mail"}),
    )
    assert [row["id"] for row in api.client.get("/api/v1/notifications?kind=email_reply").json()["notifications"]] == ["n2"]
    assert [row["id"] for row in api.client.get("/api/v1/notifications?channel=sms").json()["notifications"]] == ["n1"]

    assert api.client.post("/api/v1/notifications/n1/read").json()["read"] is True
    unread = api.client.get("/api/v1/notifications?unread_only=true").json()
    assert [row["id"] for row in unread["notifications"]] == ["n2"] and unread["unread"] == 1


def test_marking_everything_read_clears_the_unread_count(api):
    api.db.seed(Notification(id="n1", user_id=owner, kind="sms_reply", title="One"),
                Notification(id="n2", user_id=REP, kind="sms_reply", title="Two"))
    assert api.client.post("/api/v1/notifications/read-all").json() == {"marked_read": 2}
    assert api.client.get("/api/v1/notifications").json()["unread"] == 0


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_rep_can_mark_shared_notification_read_but_not_hidden_owner_lead(api):
    api.db.seed(*a_lead("protected", owner=owner))
    api.db.seed(Notification(id="theirs", user_id=owner, kind="sms_reply", title="Theirs"),
                Notification(id="hidden", user_id=owner, kind="sms_reply", title="Hidden", lead_id="protected"))
    async def protect(db):
        org = await db.scalar(select(Organization))
        org.owner_leads_private = True
        await db.commit()
    api.db.run(protect)
    assert api.client.post("/api/v1/notifications/theirs/read").status_code == 200
    assert api.client.post("/api/v1/notifications/hidden/read").status_code == 404
    assert api.client.get("/api/v1/notifications").json()["unread"] == 0


def test_the_stored_texts_route_filters_and_scopes_by_owner(api):
    api.db.seed(*a_lead("lead-1", owner=owner), *a_lead("lead-2", owner=REP, phone="+12125550200", email=None))
    api.db.seed(
        PhoneMessage(id="p1", device_id="phone-a", remote_handle="h1", phone_number="+12125550100",
                     body="mine", lead_id="lead-1", direction="inbound"),
        PhoneMessage(id="p2", device_id="phone-b", remote_handle="h2", phone_number="+12125550200",
                     body="theirs", lead_id="lead-2", direction="inbound"),
        PhoneMessage(id="p3", device_id="phone-a", remote_handle="h3", phone_number="+15555550199",
                     body="unmatched", direction="inbound"),
    )
    # owner sees everything, including the text that matched no lead.
    assert {row["id"] for row in api.client.get("/api/v1/communications/sms/messages").json()} == {"p1", "p2", "p3"}
    assert [row["id"] for row in api.client.get("/api/v1/communications/sms/messages?device_id=phone-b").json()] == ["p2"]
    assert [row["id"] for row in api.client.get("/api/v1/communications/sms/messages?matched_only=true&device_id=phone-a").json()] == ["p1"]
    assert [row["id"] for row in api.client.get("/api/v1/communications/sms/messages?search=theirs").json()] == ["p2"]
    assert [row["id"] for row in api.client.get("/api/v1/communications/sms/messages?phone_number=(212) 555-0100").json()] == ["p1"]


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_rep_texts_history_respects_owner_privacy_toggle(api):
    api.db.seed(*a_lead("lead-1", owner=owner), *a_lead("lead-2", owner=REP, phone="+12125550200", email=None))
    api.db.seed(
        PhoneMessage(id="p1", device_id="phone-a", remote_handle="h1", phone_number="+12125550100",
                     body="not mine", lead_id="lead-1", direction="inbound"),
        PhoneMessage(id="p2", device_id="phone-b", remote_handle="h2", phone_number="+12125550200",
                     body="mine", lead_id="lead-2", direction="inbound"),
    )
    assert {row["id"] for row in api.client.get("/api/v1/communications/sms/messages").json()} == {'p1', 'p2'}
    async def protect(db):
        org = await db.scalar(select(Organization))
        org.owner_leads_private = True
        await db.commit()
    api.db.run(protect)
    assert [row["id"] for row in api.client.get("/api/v1/communications/sms/messages").json()] == ["p2"]


def test_the_manual_sync_route_reports_both_channels(api, monkeypatch, connected_phone_bridge):
    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        if path == "/devices":
            return simulated_inventory()
        if path == "/messages":
            return {"ok": True, "messages": []}
        if path == "/calls":
            return {"ok": True, "calls": []}
        return {"ok": True}

    monkeypatch.setattr(inbound_sync, "phone_request", fake_phone_request)
    body = api.client.post("/api/v1/communications/inbound/sync").json()
    assert body["sms"]["ok"] is True
    assert body["calls"]["ok"] is True
    assert body["email"]["mailboxes_synced"] == 0


@pytest.mark.parametrize("sync,store,item", [
    (sync_inbound_sms, store_phone_messages, engine_message),
    (sync_inbound_calls, store_phone_calls, engine_call),
])
def test_stored_phone_history_is_processed_while_disconnected(monkeypatch, sync, store, item):
    monkeypatch.setattr(phone_bridges, "connected_relays", lambda *args, **kwargs: [])
    with temporary_database() as database:
        database.seed(*people(), *a_lead())
        async def work(session):
            await store(session, [item()])
            await session.commit()
            first = await sync(session)
            await session.commit()
            second = await sync(session)
            return first, second
        first, second = database.run(work)
        assert first["ok"] is False and "No phone bridge" in first["error"]
        assert first["stored"] == 0 and first["processed"] == first["matched"] == 1
        assert second["processed"] == second["matched"] == 0


@pytest.mark.parametrize("sync,field", [(sync_inbound_sms, "messages"), (sync_inbound_calls, "calls")])
def test_phone_history_listing_error_is_not_reported_as_success(monkeypatch, connected_phone_bridge, sync, field):
    async def fake_phone_request(method, path, payload=None, query=None, **routing):
        if path == "/devices":
            return simulated_inventory()
        if path == "/" + field:
            return {"ok": False, "error": "History unavailable on handset"}
        return {"ok": True}
    monkeypatch.setattr(inbound_sync, "phone_request", fake_phone_request)
    with temporary_database() as database:
        result = database.run(sync)
        assert result["ok"] is False and result["error"] == "History unavailable on handset"
        assert result["stored"] == result["processed"] == 0


def test_partial_handset_refresh_retains_successful_history(monkeypatch, connected_phone_bridge):
    async def fake_phone_request(method, path, payload=None, query=None, **routing):
        if path == "/devices":
            result = simulated_inventory()
            result["devices"].append({"id": "phone-b", "bluetoothConnectionStatus": "Connected"})
            return result
        if path == "/refresh-inbox":
            return {"ok": query["device"] == "device:phone-a"}
        return {"ok": True, "messages": [engine_message()]}
    monkeypatch.setattr(inbound_sync, "phone_request", fake_phone_request)
    with temporary_database() as database:
        database.seed(*people(), *a_lead())
        result = database.run(sync_inbound_sms)
        assert result["ok"] is False and "Some connected phones" in result["error"]
        assert result["stored"] == result["processed"] == result["matched"] == 1


def test_sent_sms_history_associates_recipient_without_replaying_reply():
    with temporary_database() as database:
        database.seed(*people(), *a_lead())
        async def work(session):
            row, = await store_phone_messages(session, [engine_message(folder="Sent", to="+12125550100", body="STOP")])
            result = await process_phone_messages(session)
            await session.commit()
            return row.lead_id, result
        lead_id, result = database.run(work)
        assert lead_id == "lead-1" and result == {"processed": 0, "matched": 0}
        assert database.run(lambda session: session.get(Lead, "lead-1")).status == "new"
        assert database.run(lambda session: _all(session, Notification)) == []


@pytest.mark.parametrize("store,item,model", [(store_phone_messages, engine_message, PhoneMessage),
                                              (store_phone_calls, engine_call, PhoneCallLog)])
def test_concurrent_phone_history_import_retains_one_identity(store, item, model):
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from dbfixtures import TEST_ORGANIZATION
    with temporary_database() as database:
        if not database._admin_url:
            pytest.skip("Concurrent history imports require isolated PostgreSQL")
        async def scenario():
            engine = database._new_engine()
            factory = async_sessionmaker(engine, expire_on_commit=False, info={"organization_id": TEST_ORGANIZATION})
            try:
                async def importer():
                    async with factory() as session:
                        rows = await store(session, [item()])
                        await session.commit()
                        return len(rows)
                return await asyncio.gather(importer(), importer())
            finally:
                await engine.dispose()
        assert sorted(asyncio.run(scenario())) == [0, 1]
        assert len(database.run(lambda session: _all(session, model))) == 1


def test_connected_bridge_history_fetches_independently_of_failed_peer(monkeypatch):
    from types import SimpleNamespace
    from forge_backend.services import inbound_sync
    from forge_backend.services.bridge_registry import phone_bridges
    from forge_backend.services.phone_engine import PhoneEngineError

    async def scenario():
        other_started = asyncio.Event()
        seen = []
        async def fetch(route):
            seen.append(route.copy())
            if route["connection_id"] == "offline":
                # A serialized implementation times out here before the
                # healthy PC can start; these relays must run independently.
                await asyncio.wait_for(other_started.wait(), timeout=0.5)
                raise PhoneEngineError("offline relay")
            other_started.set()
            return [{"id": "one-message"}], None

        monkeypatch.setattr(phone_bridges, "connected_relays", lambda: [
            SimpleNamespace(owner_user_id="rep-a", connection_id="offline"),
            SimpleNamespace(owner_user_id="rep-b", connection_id="healthy")])
        rows, error = await inbound_sync._pull_from_phone_bridges(fetch)
        assert rows == [{"id": "one-message"}] and error == "offline relay"
        assert {r["user_id"] for r in seen} == {"rep-a", "rep-b"}

    asyncio.run(scenario())
