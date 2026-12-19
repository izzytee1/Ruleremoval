"""Instant phone events: the phone engine pushes an event up its relay socket,
the backend matches it to a lead and fans it out to the right browsers.

Covered here: who is allowed to see which event (owner everything, a rep only
their own leads), that an event frame from the bridge is never mistaken for
a command reply, that a ringing call and a newly filed text become events
with the owning lead attached, that old backlog never pops up, and that the
stream and the incoming-call controls are wired to the right places.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from dbfixtures import TEST_ORGANIZATION, temporary_database
from forge_backend.api import live_router
from forge_backend.api.dependencies import current_user
from forge_backend.core.database import db_session
from forge_backend.main import app
from forge_backend.models import CallSession, Lead, LeadContactIdentity, PhoneMessage, User
from forge_backend.services import live_events
from forge_backend.services.inbound_sync import process_phone_messages, store_phone_messages
from forge_backend.services.live_events import LiveHub, handle_engine_event, live_hub, publish_text
from forge_backend.services.phone_relay import PhoneRelayManager

owner, REP, OTHER = "user-owner", "user-rep", "user-other"


def people_and_lead():
    return [
        User(id=owner, username="owner", email="owner@example.com", display_name="owner", role="owner", active=True),
        User(id=REP, username="rep", email="rep@example.com", display_name="Rep", role="rep", active=True),
        Lead(id="lead-1", external_id="E-1", company_name="Acme", contact_name="Ann Buyer", owner_user_id=REP, status="new"),
        LeadContactIdentity(id="lead-1-p", lead_id="lead-1", kind="phone", normalized_value="+12125550100", display_value="+12125550100"),
    ]


def drain(subscriber):
    items = []
    while not subscriber.queue.empty():
        items.append(subscriber.queue.get_nowait())
    return items


def run_with_factory(database, scenario):
    """Runs scenario(factory) on one loop with a session factory for the
    temporary database -- the shape handle_engine_event expects."""
    async def go():
        engine = create_async_engine(database.url, poolclass=NullPool)
        try:
            return await scenario(async_sessionmaker(engine, expire_on_commit=False))
        finally:
            await engine.dispose()
    return asyncio.run(go())


# ---- Who sees what -------------------------------------------------------

def test_shared_live_queue_fans_out_only_to_current_tenant():
    from forge_backend.core.tenant_context import current_organization_id
    async def scenario():
        hub = LiveHub()
        ben = hub.subscribe(owner, "owner", "tenant-a")
        rep = hub.subscribe(REP, "rep", "tenant-a")
        other = hub.subscribe(OTHER, "rep", "tenant-b")
        token = current_organization_id.set("tenant-a")
        try:
            for n, actor in [(1, REP), (2, None), (3, owner)]:
                hub.publish({"type": "sms.new", "n": n}, actor)
        finally:
            current_organization_id.reset(token)
        return drain(ben), drain(rep), drain(other)
    ben, rep, other = asyncio.run(scenario())
    assert [e["n"] for e in ben] == [1, 2, 3]
    assert [e["n"] for e in rep] == [1, 2, 3]
    assert other == []


def test_shared_live_queue_never_requires_owner_follow_state():
    async def scenario():
        hub = LiveHub()
        ben = hub.subscribe(owner, "owner")
        hub.publish({"type": "sms.new", "n": 1}, REP)
        hub.publish({"type": "sms.new", "n": 2}, OTHER)
        return drain(ben)
    assert [e["n"] for e in asyncio.run(scenario())] == [1, 2]


def test_a_stalled_tab_is_skipped_instead_of_growing_forever():
    async def scenario():
        hub = LiveHub()
        sub = hub.subscribe(owner, "owner")
        for i in range(live_events.QUEUE_LIMIT + 5):
            hub.publish({"n": i}, None)
        return sub.queue.qsize()
    assert asyncio.run(scenario()) == live_events.QUEUE_LIMIT


def test_unsubscribed_streams_get_nothing():
    async def scenario():
        hub = LiveHub()
        sub = hub.subscribe(owner, "owner")
        hub.unsubscribe(sub)
        return hub.publish({"n": 1}, None), sub.queue.qsize()
    assert asyncio.run(scenario()) == (0, 0)


# ---- Relay frames --------------------------------------------------------

def test_an_event_frame_from_the_bridge_is_handled_not_matched_as_a_reply(monkeypatch):
    seen = []
    monkeypatch.setattr(live_events, "schedule_engine_event", seen.append)

    async def scenario():
        relay = PhoneRelayManager()
        pending = asyncio.get_running_loop().create_future()
        relay._pending["abc"] = pending
        await relay.dispatch_incoming(json.dumps({"event": "call.incoming", "data": {"ringing": True}}))
        return pending.done()
    assert asyncio.run(scenario()) is False
    assert seen == [{"event": "call.incoming", "data": {"ringing": True}}]


def test_a_reply_frame_still_resolves_its_waiting_command(monkeypatch):
    seen = []
    monkeypatch.setattr(live_events, "schedule_engine_event", seen.append)

    async def scenario():
        relay = PhoneRelayManager()
        pending = asyncio.get_running_loop().create_future()
        relay._pending["abc"] = pending
        await relay.dispatch_incoming(json.dumps({"id": "abc", "status": 200, "body": {"ok": True}}))
        return pending.result()
    assert asyncio.run(scenario())["body"] == {"ok": True}
    assert seen == []


# ---- Events built from real rows -----------------------------------------

def test_ringing_call_is_queued_for_team_with_lead_to_check_at_stream():
    with temporary_database() as database:
        database.seed(*people_and_lead())

        async def scenario(factory):
            rep, other = live_hub.subscribe(REP, "rep"), live_hub.subscribe(OTHER, "rep")
            try:
                await handle_engine_event({"event": "call.incoming", "data": {
                    "deviceId": "phone-a", "deviceName": "George iphone", "number": "(212) 555-0100",
                    "ringing": True, "callId": "4"}}, factory)
                return drain(rep), drain(other)
            finally:
                live_hub.unsubscribe(rep); live_hub.unsubscribe(other)
        rep, other = run_with_factory(database, scenario)
    assert other == rep
    assert len(rep) == 1
    event = rep[0]
    assert event["type"] == "call.incoming" and event["ringing"] is True
    assert event["device_id"] == "phone-a" and event["device_name"] == "George iphone"
    assert event["lead"] == {"id": "E-1", "company": "Acme", "contact": "Ann Buyer"}
    assert event["native_call_id"] == "4"


def test_an_unknown_caller_is_queued_for_shared_team():
    with temporary_database() as database:
        database.seed(*people_and_lead())

        async def scenario(factory):
            ben, rep = live_hub.subscribe(owner, "owner"), live_hub.subscribe(REP, "rep")
            try:
                await handle_engine_event({"event": "call.incoming", "data": {
                    "deviceId": "phone-a", "number": "+13055550000", "ringing": True}}, factory)
                return drain(ben), drain(rep)
            finally:
                live_hub.unsubscribe(ben); live_hub.unsubscribe(rep)
        ben, rep = run_with_factory(database, scenario)
    assert [e["lead"] for e in ben] == [None]
    assert rep == ben


def test_a_new_inbound_text_is_published_once_when_it_is_filed():
    now = datetime.now(timezone.utc).isoformat()
    with temporary_database() as database:
        database.seed(*people_and_lead())

        async def scenario(factory):
            rep = live_hub.subscribe(REP, "rep")
            try:
                async with factory() as db:
                    await store_phone_messages(db, [{"handle": "h1", "deviceId": "phone-a", "folder": "Inbox",
                                                     "from": "+12125550100", "body": "Call me back", "date": now}])
                    await process_phone_messages(db)
                    await process_phone_messages(db)  # already processed: no second event
                    await db.commit()
                return drain(rep)
            finally:
                live_hub.unsubscribe(rep)
        events = run_with_factory(database, scenario)
    assert len(events) == 1
    assert events[0]["type"] == "sms.new" and events[0]["body"] == "Call me back"
    assert events[0]["lead"]["id"] == "E-1" and events[0]["device_id"] == "phone-a"


def test_old_backlog_never_pops_up():
    async def scenario():
        sub = live_hub.subscribe(owner, "owner")
        try:
            old = PhoneMessage(id="m1", device_id="d", remote_handle="h", folder="Inbox", direction="inbound",
                               phone_number="+12125550100", body="old", occurred_at=datetime.now(timezone.utc) - timedelta(days=3))
            publish_text(old, None)
            return drain(sub)
        finally:
            live_hub.unsubscribe(sub)
    assert asyncio.run(scenario()) == []


def test_sms_synced_reads_the_engine_list_without_a_second_bluetooth_refresh(monkeypatch):
    calls = []
    now = datetime.now(timezone.utc).isoformat()

    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        calls.append((method, path, dict(query or {})))
        return {"ok": True, "messages": [{"handle": "h9", "deviceId": "phone-a", "folder": "Inbox", "from": "+12125550100", "body": "hi", "date": now}]}
    monkeypatch.setattr(live_events, "phone_request", fake_phone_request)
    with temporary_database() as database:
        database.seed(*people_and_lead())

        async def scenario(factory):
            rep = live_hub.subscribe(REP, "rep")
            try:
                await handle_engine_event({"event": "sms.synced", "data": {"deviceId": "phone-a"}}, factory)
                return drain(rep)
            finally:
                live_hub.unsubscribe(rep)
        events = run_with_factory(database, scenario)
    # The read is scoped to the handset named by the event before the limit.
    assert calls == [("GET", "/messages", {"limit": 50, "device": "device:phone-a"})]
    assert [e["body"] for e in events] == ["hi"]


def test_sms_synced_for_one_handset_ignores_rows_from_another_handset(monkeypatch):
    calls = []
    now = datetime.now(timezone.utc).isoformat()

    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        calls.append((method, path, dict(query or {})))
        return {"ok": True, "messages": [
            {"handle": "h8", "deviceId": "phone-b", "folder": "Inbox", "from": "+12125550199", "body": "other phone", "date": now},
            {"handle": "h9", "deviceId": "phone-a", "folder": "Inbox", "from": "+12125550100", "body": "hi", "date": now},
        ]}
    monkeypatch.setattr(live_events, "phone_request", fake_phone_request)
    with temporary_database() as database:
        database.seed(*people_and_lead())

        async def scenario(factory):
            rep = live_hub.subscribe(REP, "rep")
            try:
                await handle_engine_event({"event": "sms.synced", "data": {"deviceId": "phone-a"}}, factory)
                return drain(rep)
            finally:
                live_hub.unsubscribe(rep)
        events = run_with_factory(database, scenario)
        stored = database.run(lambda session: session.scalars(select(PhoneMessage)))
    assert calls == [("GET", "/messages", {"limit": 50, "device": "device:phone-a"})]
    assert [e["body"] for e in events] == ["hi"]
    assert [row.device_id for row in stored] == ["phone-a"]


def test_sms_synced_without_a_handset_keeps_the_unqualified_read(monkeypatch):
    calls = []

    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        calls.append((method, path, dict(query or {})))
        return {"ok": True, "messages": []}
    monkeypatch.setattr(live_events, "phone_request", fake_phone_request)
    with temporary_database() as database:
        database.seed(*people_and_lead())

        async def scenario(factory):
            await handle_engine_event({"event": "sms.synced", "data": {}}, factory)
        run_with_factory(database, scenario)
    assert calls == [("GET", "/messages", {"limit": 50})]


def test_unknown_engine_events_are_ignored():
    async def scenario():
        sub = live_hub.subscribe(owner, "owner")
        try:
            await handle_engine_event({"event": "something.else"}, lambda: _NullSession())
            return drain(sub)
        finally:
            live_hub.unsubscribe(sub)
    assert asyncio.run(scenario()) == []


class _NullSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


# ---- Routes --------------------------------------------------------------

def _call_test_user():
    user = User(id=REP, username="rep", email="r@example.com", display_name="Rep", role="rep", active=True)
    user._forge_organization_id = TEST_ORGANIZATION
    return user


def test_the_stream_requires_a_signed_in_user():
    with TestClient(app) as client:
        assert client.get("/api/v1/live/stream", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_decline_and_answer_go_to_the_bridge_for_that_phone(monkeypatch):
    sent = []

    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        sent.append((method, path, payload, dict(_routing)))
        body = {"ok": True, "deviceId": payload["deviceId"], "_bridge_connection_id": "pc-1"}
        if payload.get("expectedNumber"):
            body["number"] = payload["expectedNumber"]
            body["observedCallId"] = payload.get("observedCallId") or "4"
        return body
    monkeypatch.setattr(live_router, "phone_request", fake_phone_request)
    with temporary_database() as database:
        database.seed(*people_and_lead())
        app.dependency_overrides[db_session] = database.dependency
        app.dependency_overrides[current_user] = _call_test_user
        try:
            with TestClient(app) as client:
                assert client.post("/api/v1/communications/calls/incoming/decline", json={"device_id": "phone-a"}).status_code == 200
                answered = client.post("/api/v1/communications/calls/incoming/answer", json={"device_id": "phone-a", "phone_number": "(212) 555-0100", "call_id": "4"})
        finally:
            app.dependency_overrides.clear()
        assert answered.status_code == 200
        body = answered.json()
        assert body["lead"]["id"] == "E-1"
        call = database.run(lambda session: session.get(CallSession, body["call_id"]))
    assert sent == [
        ("POST", "/decline", {"deviceId": "phone-a"}, {"user_id": REP, "shared_device": True}),
        ("POST", "/answer", {"deviceId": "phone-a", "expectedNumber": "(212) 555-0100", "observedCallId": "4"},
         {"user_id": REP, "shared_device": True}),
    ]
    # The answered call is an ordinary active CRM call, so hold/keypad/end work on it.
    assert call.state == "active" and call.user_id == REP and call.device_id == "phone-a" and call.lead_id == "E-1"
    assert call.native_call_id == "4" and call.native_bridge_connection_id == "pc-1"


def test_device_state_indicators_do_not_claim_an_exact_call_has_ended():
    with temporary_database() as database:
        database.seed(*people_and_lead(), CallSession(id="call-1", user_id=REP, device_id="phone-a", lead_id="E-1",
                                                      remote_number="+12125550100", state="active",
                                                      connected_at=datetime.now(timezone.utc) - timedelta(seconds=90)))

        async def scenario(factory):
            rep = live_hub.subscribe(REP, "rep")
            try:
                await handle_engine_event({"event": "call.state", "bridge_user_id": REP, "data": {"deviceId": "phone-a", "active": True, "held": True, "setup": 0}}, factory)
                await handle_engine_event({"event": "call.state", "bridge_user_id": REP, "data": {"deviceId": "phone-a", "active": False, "held": False, "setup": 0}}, factory)
                return drain(rep)
            finally:
                live_hub.unsubscribe(rep)
        events = run_with_factory(database, scenario)
        call = database.run(lambda session: session.get(CallSession, "call-1"))
    assert [(e["held"], e["ended"], e["call_id"]) for e in events] == [(True, False, None), (False, True, None)]
    assert call.state == "active" and call.ended_at is None


def test_a_dialing_indicator_does_not_end_the_crm_call():
    with temporary_database() as database:
        database.seed(*people_and_lead(), CallSession(id="call-1", user_id=REP, device_id="phone-a", remote_number="+1",
                                                      state="active", connected_at=datetime.now(timezone.utc)))

        async def scenario(factory):
            await handle_engine_event({"event": "call.state", "bridge_user_id": REP, "data": {"deviceId": "phone-a", "active": False, "setup": 3}}, factory)
        run_with_factory(database, scenario)
        call = database.run(lambda session: session.get(CallSession, "call-1"))
    assert call.state == "active"


def test_device_mismatch_cannot_close_even_one_active_call():
    with temporary_database() as database:
        database.seed(*people_and_lead(), CallSession(id="call-1", user_id=REP, device_id="stored-phone",
                                                      remote_number="+1", state="active",
                                                      connected_at=datetime.now(timezone.utc) - timedelta(seconds=90)))

        async def scenario(factory):
            rep = live_hub.subscribe(REP, "rep")
            try:
                await handle_engine_event({"event": "call.state", "bridge_user_id": REP,
                                           "data": {"deviceId": "event-phone", "active": False, "setup": 0}}, factory)
                return drain(rep)
            finally:
                live_hub.unsubscribe(rep)
        events = run_with_factory(database, scenario)
        call = database.run(lambda session: session.get(CallSession, "call-1"))
    assert [(event["call_id"], event["ended"]) for event in events] == [(None, True)]
    assert call.state == "active" and call.ended_at is None


def test_a_rep_bridge_does_not_guess_when_that_rep_has_multiple_active_calls():
    with temporary_database() as database:
        database.seed(*people_and_lead(),
                      CallSession(id="call-1", user_id=REP, device_id="stored-phone-1", remote_number="+1", state="active"),
                      CallSession(id="call-2", user_id=REP, device_id="stored-phone-2", remote_number="+2", state="active"))

        async def scenario(factory):
            await handle_engine_event({"event": "call.state", "bridge_user_id": REP,
                                       "data": {"deviceId": "event-phone", "active": False, "setup": 0}}, factory)
        run_with_factory(database, scenario)
        async def fetch_calls(session):
            return list((await session.scalars(select(CallSession).order_by(CallSession.id))).all())
        calls = database.run(fetch_calls)
    assert [call.state for call in calls] == ["active", "active"]


def test_a_bridge_refusal_is_reported_not_swallowed(monkeypatch):
    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        return {"ok": False, "error": "Nothing is ringing"}
    monkeypatch.setattr(live_router, "phone_request", fake_phone_request)
    app.dependency_overrides[current_user] = _call_test_user
    try:
        with TestClient(app) as client:
            response = client.post("/api/v1/communications/calls/incoming/decline", json={"device_id": "phone-a"})
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 502 and response.json()["detail"] == "Nothing is ringing"


def test_answer_refuses_an_unconfirmed_or_mismatched_caller(monkeypatch):
    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        return {"ok": True, "deviceId": payload["deviceId"], "number": "+13055550999", "observedCallId": "9"}
    monkeypatch.setattr(live_router, "phone_request", fake_phone_request)
    with temporary_database() as database:
        database.seed(*people_and_lead())
        app.dependency_overrides[db_session] = database.dependency
        app.dependency_overrides[current_user] = _call_test_user
        try:
            with TestClient(app) as client:
                response = client.post("/api/v1/communications/calls/incoming/answer",
                                       json={"device_id": "phone-a", "phone_number": "(212) 555-0100", "call_id": "4"})
        finally:
            app.dependency_overrides.clear()
        calls = database.run(lambda session: session.scalars(select(CallSession)))
    assert response.status_code == 502
    assert list(calls) == []


def test_incoming_event_without_a_handset_is_not_published():
    with temporary_database() as database:
        database.seed(*people_and_lead())

        async def scenario(factory):
            rep = live_hub.subscribe(REP, "rep")
            try:
                await handle_engine_event({"event": "call.incoming", "data": {
                    "number": "+12125550100", "ringing": True, "callId": "4"}}, factory)
                return drain(rep)
            finally:
                live_hub.unsubscribe(rep)
        events = run_with_factory(database, scenario)
    assert events == []


def test_call_state_keeps_handset_identity_without_closing_the_crm_call():
    with temporary_database() as database:
        database.seed(*people_and_lead(), CallSession(id="call-1", user_id=REP, device_id="phone-a", lead_id="E-1",
                                                      remote_number="+12125550100", state="active",
                                                      connected_at=datetime.now(timezone.utc)))

        async def scenario(factory):
            rep = live_hub.subscribe(REP, "rep")
            try:
                await handle_engine_event({"event": "call.state", "bridge_user_id": REP, "data": {
                    "deviceId": "phone-a", "active": True, "held": False, "setup": 0,
                    "callId": "4", "number": "+12125550100"}}, factory)
                return drain(rep)
            finally:
                live_hub.unsubscribe(rep)
        events = run_with_factory(database, scenario)
        call = database.run(lambda session: session.get(CallSession, "call-1"))
    assert events[0]["call_id"] is None and events[0]["native_call_id"] == "4"
    assert events[0]["device_id"] == "phone-a" and events[0]["phone_number"] == "+12125550100"
    assert call.state == "active"
