"""Phase 3 (auto-send cascade): settings inheritance, mobile-number
filtering, the manual-trigger guardrails, and the calling/texting/whatsapp/
emailing state machine — each external engine call is monkeypatched onto
the service module directly, same as `api_router`/`campaign_engine` do in
the shared `api` fixture, so no real Bluetooth/WhatsApp/SMTP is touched.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from dbfixtures import temporary_database
from voice_test_fixtures import seed_voice_people
from forge_backend.models import CallSession, Lead, LeadContactIdentity, Mailbox, PhoneClassification, User
from forge_backend.models.cascade_entities import CascadeAttempt, CascadeRun
from forge_backend.services import auto_send_cascade as cascade
from test_routes_against_database import ADMIN, REP, owner, api, people  # noqa: F401  (shared fixtures)

MOMENT = datetime(2026, 9, 21, 12, tzinfo=timezone.utc)


def a_lead(**overrides) -> Lead:
    defaults = dict(id="lead-1", external_id="E-1", company_name="Acme Co", contact_name="Jane Doe", status="new", owner_user_id=REP)
    defaults.update(overrides)
    return Lead(**defaults)


async def seed_base(session, *, mobiles=("+12125550100",), lead=None):
    await seed_voice_people(session, people())
    lead = lead or a_lead()
    session.add(lead)
    await session.flush()
    for number in mobiles:
        session.add(LeadContactIdentity(lead_id=lead.id, kind="phone", normalized_value=number, display_value=number))
        session.add(PhoneClassification(phone_number=number, classification="mobile"))
    await session.flush()
    return lead


# --------------------------------------------------------------------------
# Settings inheritance
# --------------------------------------------------------------------------

def test_lead_settings_inherit_the_owning_reps_defaults():
    with temporary_database() as database:
        async def work(session):
            session.add_all(people())
            await session.flush()
            await cascade.update_user_settings(session, REP, default_whatsapp_enabled=False)
            lead = a_lead()
            session.add(lead)
            await session.flush()
            return await cascade.get_or_create_lead_settings(session, lead)
        row = database.run(work)
        assert row.call_enabled is True and row.sms_enabled is True and row.email_enabled is True
        assert row.whatsapp_enabled is False


def test_lead_settings_master_switch_defaults_off():
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            return await cascade.get_or_create_lead_settings(session, lead)
        row = database.run(work)
        assert row.enabled is False


# --------------------------------------------------------------------------
# mobile_numbers_for_lead
# --------------------------------------------------------------------------

def test_mobile_numbers_excludes_landlines_and_do_not_engage_numbers():
    with temporary_database() as database:
        database.seed_identity(User(id=REP, username="fixture-rep", email="fixture-rep@example.test", display_name="Synthetic User", role="rep"))
        async def work(session):
            lead = a_lead()
            session.add(lead)
            await session.flush()
            session.add_all([
                LeadContactIdentity(lead_id=lead.id, kind="phone", normalized_value="+1mobile", display_value="mobile"),
                LeadContactIdentity(lead_id=lead.id, kind="phone", normalized_value="+1landline", display_value="landline"),
                LeadContactIdentity(lead_id=lead.id, kind="phone", normalized_value="+1blocked", display_value="blocked"),
                LeadContactIdentity(lead_id=lead.id, kind="phone", normalized_value="+1unknown", display_value="unknown"),
            ])
            session.add_all([
                PhoneClassification(phone_number="+1mobile", classification="mobile"),
                PhoneClassification(phone_number="+1landline", classification="landline"),
                PhoneClassification(phone_number="+1blocked", classification="mobile", do_not_engage=True),
            ])
            return await cascade.mobile_numbers_for_lead(session, lead.id)
        numbers = database.run(work)
        # unclassified numbers are included (opt-in classification elsewhere),
        # landline and do-not-engage-flagged mobiles are excluded.
        assert set(numbers) == {"+1mobile", "+1unknown"}


# --------------------------------------------------------------------------
# start_cascade guardrails
# --------------------------------------------------------------------------

def test_start_cascade_rejects_when_master_switch_is_off():
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            rep = await session.get(User, REP)
            with pytest.raises(cascade.CascadeError, match="turned off"):
                await cascade.start_cascade(session, lead, rep)
        database.run(work)


def test_start_cascade_does_not_refuse_do_not_engage_leads():
    # User rule (2026-09-21): no do-not-engage gate; only an email unsubscribe blocks.
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session, lead=a_lead(do_not_engage=True))
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            return run.state
        assert database.run(work) != "done"


def test_start_cascade_rejects_a_second_run_while_one_is_active():
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True)
            rep = await session.get(User, REP)
            await cascade.start_cascade(session, lead, rep)
            with pytest.raises(cascade.CascadeError, match="already running"):
                await cascade.start_cascade(session, lead, rep)
        database.run(work)


def test_start_cascade_with_no_channels_enabled_completes_immediately():
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True, call_enabled=False, sms_enabled=False, whatsapp_enabled=False, email_enabled=False)
            rep = await session.get(User, REP)
            return await cascade.start_cascade(session, lead, rep)
        run = database.run(work)
        assert run.state == "done" and run.outcome == "no_channels_enabled"


def test_only_owner_may_trigger_a_cascade_acting_for_another_rep():
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True)
            rep = await session.get(User, REP)
            admin = await session.get(User, ADMIN)
            with pytest.raises(cascade.CascadeError, match="Only owner"):
                await cascade.start_cascade(session, lead, admin, acting_for=rep)
        database.run(work)


def test_owner_can_trigger_a_cascade_acting_for_a_rep_and_it_is_logged():
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True, sms_enabled=False, whatsapp_enabled=False, email_enabled=False, call_enabled=False)
            owner_user = await session.get(User, owner)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, owner_user, acting_for=rep)
            return run.acting_for_user_id
        assert database.run(work) == REP


# --------------------------------------------------------------------------
# advance_cascade: calling phase
# --------------------------------------------------------------------------

def test_calling_phase_places_a_real_call_and_records_the_attempt(monkeypatch):
    calls = []
    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        calls.append((method, path, payload))
        return {"ok": True, "deviceId": "dev-1"}
    monkeypatch.setattr(cascade, "phone_request", fake_phone_request)

    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            await cascade.advance_cascade(session, run, moment=MOMENT)
            attempts = (await session.scalars(select_attempts(run.id))).all()
            return run.active_call_session_id, run.state, [(a.channel, a.target, a.status, a.reason, a.call_session_id) for a in attempts]
        call_session_id, state, attempts = database.run(work)
        assert call_session_id is not None
        assert state == "calling"
        assert calls == [("POST", "/call", {"phone": "+12125550100", "deviceMode": "selected"})]
        assert attempts == [("call", "+12125550100", "in_progress", None, call_session_id)]


def test_calling_phase_treats_answered_disposition_as_connected_and_stops(monkeypatch):
    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        return {"ok": True, "deviceId": "dev-1"}
    monkeypatch.setattr(cascade, "phone_request", fake_phone_request)

    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            await cascade.advance_cascade(session, run, moment=MOMENT)
            call = await session.get(CallSession, run.active_call_session_id)
            call.state = "ended"
            call.disposition = "answered"
            await cascade.advance_cascade(session, run, moment=MOMENT + timedelta(minutes=1))
            return run.state, run.outcome
        state, outcome = database.run(work)
        assert (state, outcome) == ("done", "connected")


def test_calling_phase_advances_to_next_mobile_on_no_answer(monkeypatch):
    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        return {"ok": True, "deviceId": "dev-1"}
    monkeypatch.setattr(cascade, "phone_request", fake_phone_request)

    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session, mobiles=("+1first", "+1second"))
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            await cascade.advance_cascade(session, run, moment=MOMENT)
            first_call_id = run.active_call_session_id
            call = await session.get(CallSession, first_call_id)
            call.state = "ended"
            call.disposition = "no_answer"
            await cascade.advance_cascade(session, run, moment=MOMENT + timedelta(minutes=1))
            return run.call_index, run.active_call_session_id != first_call_id
        call_index, moved_to_new_call = database.run(work)
        assert call_index == 1
        assert moved_to_new_call


def test_calling_phase_resolves_the_attempt_when_a_call_ends_unanswered(monkeypatch):
    """Real bug, found live: a real call was answered and hung up on the
    phone itself (no disposition set through the CRM), and the cascade's own
    CascadeAttempt row for that call stayed "in_progress" forever even
    though the cascade correctly moved on to texting/WhatsApp. The record of
    what happened to the call attempt itself must not just hang forever."""
    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        return {"ok": True, "deviceId": "dev-1"}
    monkeypatch.setattr(cascade, "phone_request", fake_phone_request)

    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            await cascade.advance_cascade(session, run, moment=MOMENT)
            call = await session.get(CallSession, run.active_call_session_id)
            call.state = "ended"  # ended with no disposition set -- the real-world case found live
            await cascade.advance_cascade(session, run, moment=MOMENT + timedelta(minutes=1))
            attempts = (await session.scalars(select_attempts(run.id))).all()
            return [(a.channel, a.status, a.reason) for a in attempts if a.channel == "call"]
        call_attempts = database.run(work)
        assert call_attempts == [("call", "uncertain", "Call outcome not confirmed")]


def test_calling_phase_waits_while_a_call_is_still_in_progress(monkeypatch):
    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        return {"ok": True, "deviceId": "dev-1"}
    monkeypatch.setattr(cascade, "phone_request", fake_phone_request)

    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            await cascade.advance_cascade(session, run, moment=MOMENT)
            call_id_before = run.active_call_session_id
            # Still "active" and well within the timeout — nothing should change.
            result = await cascade.advance_cascade(session, run, moment=MOMENT + timedelta(seconds=30))
            return call_id_before, run.active_call_session_id, result
        before, after, result = database.run(work)
        assert before == after
        assert result["reason"] == "call_in_progress"


def test_calling_phase_never_places_a_second_call_while_the_first_is_active_past_timeout(monkeypatch):
    call_attempts = []
    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        call_attempts.append(payload)
        return {"ok": True, "deviceId": "dev-1"}
    monkeypatch.setattr(cascade, "phone_request", fake_phone_request)

    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            await cascade.advance_cascade(session, run, moment=MOMENT)
            # Well past CALL_ANSWER_TIMEOUT_MINUTES, but the call is still "active".
            await cascade.advance_cascade(session, run, moment=MOMENT + timedelta(minutes=10))
            return len(call_attempts)
        assert database.run(work) == 1


def select_attempts(run_id):
    from sqlalchemy import select
    return select(CascadeAttempt).where(CascadeAttempt.run_id == run_id)


# --------------------------------------------------------------------------
# advance_cascade: texting phase
# --------------------------------------------------------------------------

def test_texting_phase_sends_to_each_eligible_mobile(monkeypatch):
    """Distinct eligible numbers are not blocked by obsolete lead cooldowns."""
    sent = []
    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        if path == "/send-sms":
            sent.append(payload["phone"])
        return {"ok": True, "acceptedByPhone": True, "deviceId": "dev-1"}
    monkeypatch.setattr(cascade, "phone_request", fake_phone_request)
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session, mobiles=("+12125550100", "+12125550101", "+12125550102"))
            from forge_backend.models import SmsOptOut
            session.add(SmsOptOut(phone_number="+12125550102", source="manual"))
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True, call_enabled=False, whatsapp_enabled=False, email_enabled=False)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            assert run.state == "texting"
            await cascade.advance_cascade(session, run, moment=MOMENT)
            attempts = (await session.scalars(select_attempts(run.id))).all()
            return run.state, run.outcome, [(a.target, a.status) for a in attempts]
        state, outcome, attempts = database.run(work)
        assert sorted(sent) == ["+12125550100", "+12125550101"]
        assert sorted(attempts) == [("+12125550100", "accepted"), ("+12125550101", "accepted"), ("+12125550102", "skipped")]
        assert (state, outcome) == ("done", "exhausted")


# --------------------------------------------------------------------------
# advance_cascade: whatsapp phase
# --------------------------------------------------------------------------

def test_whatsapp_phase_only_messages_confirmed_linked_numbers(monkeypatch):
    async def fake_wa_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        if path.startswith("/check/"):
            return {"exists": path == "/check/1linked"}
        return {"id": "wa-1", "status": "sent"}
    monkeypatch.setattr(cascade, "wa_request", fake_wa_request)

    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session, mobiles=("+1linked", "+1notlinked"))
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True, call_enabled=False, sms_enabled=False, email_enabled=False)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            assert run.state == "whatsapp"
            await cascade.advance_cascade(session, run, moment=MOMENT)
            attempts = (await session.scalars(select_attempts(run.id))).all()
            return {(a.channel, a.target, a.status, a.reason) for a in attempts}
        results = database.run(work)
        # Retained Rule 13: WhatsApp provider acceptance is recorded as 'accepted', not confirmed 'sent'.
        assert ("whatsapp", "+1linked", "accepted", None) in results
        assert ("whatsapp", "+1notlinked", "skipped", "Not confirmed on WhatsApp") in results


# --------------------------------------------------------------------------
# advance_cascade: emailing phase
# --------------------------------------------------------------------------

def test_emailing_phase_skips_when_no_mailbox_is_connected():
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            session.add(LeadContactIdentity(lead_id=lead.id, kind="email", normalized_value="primary@example.com", display_value="primary@example.com"))
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True, call_enabled=False, sms_enabled=False, whatsapp_enabled=False)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            assert run.state == "emailing"
            await cascade.advance_cascade(session, run, moment=MOMENT)
            attempts = (await session.scalars(select_attempts(run.id))).all()
            return run.outcome, [(a.target, a.status, a.reason) for a in attempts]
        outcome, attempts = database.run(work)
        assert outcome == "exhausted"
        assert attempts == [("primary@example.com", "skipped", "No connected mailbox")]


@pytest.mark.parametrize(
    ("smtp_result", "expected"),
    [
        ("accepted", {"primary@example.com": "accepted", "secondary@example.com": "accepted"}),
        ("partial", {"primary@example.com": "accepted", "secondary@example.com": "failed"}),
        ("refused", {"primary@example.com": "failed", "secondary@example.com": "failed"}),
        ("unknown", {"primary@example.com": "uncertain", "secondary@example.com": "uncertain"}),
    ],
)
def test_emailing_phase_preserves_same_lead_bcc_and_reports_outcome(monkeypatch, smtp_result, expected):
    from forge_backend.core.crypto import encrypt_secret
    from sqlalchemy import select
    from forge_backend.models import SendLog
    from forge_backend.models.outbound_entities import OutboundReservation
    from forge_backend.services.email_transport import EmailPartialDelivery, EmailRecipientsRefused, EmailTransportError

    sent = []

    def fake_send_email(**kwargs):
        sent.append(kwargs)
        refused = {"secondary@example.com": (550, b"Refused")}
        if smtp_result == "partial":
            raise EmailPartialDelivery(refused, kwargs["message_id"])
        if smtp_result == "refused":
            raise EmailRecipientsRefused({**refused, "primary@example.com": (550, b"Refused")})
        if smtp_result == "unknown":
            raise EmailTransportError("No definitive outcome")

    monkeypatch.setattr(cascade, "send_email", fake_send_email)

    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            session.add_all([
                LeadContactIdentity(lead_id=lead.id, kind="email", normalized_value="primary@example.com", display_value="primary@example.com", is_primary=True, created_at=MOMENT),
                LeadContactIdentity(lead_id=lead.id, kind="email", normalized_value="secondary@example.com", display_value="secondary@example.com", created_at=MOMENT - timedelta(days=1)),
            ])
            session.add(Mailbox(owner_user_id=REP, email_address="rep@scottdaleinvestments.com", display_name="Rep", enabled=True, sync_state="active", smtp_host="smtp.example.com", password_encrypted=encrypt_secret("test-password")))
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True, call_enabled=False, sms_enabled=False, whatsapp_enabled=False)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            await cascade.advance_cascade(session, run, moment=MOMENT)
            attempts = (await session.scalars(select_attempts(run.id))).all()
            assert {a.target: a.status for a in attempts if a.channel == "email"} == expected
            assert await session.scalar(select(SendLog.id).where(SendLog.channel == "email").limit(1)) is None
            reservation = await session.scalar(select(OutboundReservation).where(
                OutboundReservation.scope == "cascade", OutboundReservation.parent_id == run.id,
                OutboundReservation.channel == "email",
            ))
            assert reservation is not None
            assert reservation.state == ("reserved" if smtp_result == "unknown" else "recorded")
            await cascade.advance_cascade(session, run, moment=MOMENT + timedelta(minutes=1))
        database.run(work)
        assert len(sent) == 1
        assert sent[0]["to"] == "primary@example.com"
        assert sent[0]["bcc"] == "secondary@example.com"


# --------------------------------------------------------------------------
# No stop on do-not-engage (removed 2026-09-21)
# --------------------------------------------------------------------------

def test_advance_cascade_keeps_going_if_lead_becomes_do_not_engage_mid_run(monkeypatch):
    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        return {"ok": True, "deviceId": "dev-1"}
    monkeypatch.setattr(cascade, "phone_request", fake_phone_request)

    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            await cascade.advance_cascade(session, run, moment=MOMENT)
            lead.do_not_engage = True
            await cascade.advance_cascade(session, run, moment=MOMENT + timedelta(minutes=1))
            return run.state, run.outcome
        state, outcome = database.run(work)
        assert outcome != "do_not_engage"
        assert state != "done"


# --------------------------------------------------------------------------
# Router: permissions and validation only (engine calls covered above)
# --------------------------------------------------------------------------

def test_router_settings_round_trip(api):  # noqa: F811
    updated = api.client.put("/api/v1/cascade/settings/me", json={"default_whatsapp_enabled": False})
    assert updated.status_code == 200
    assert updated.json()["default_whatsapp_enabled"] is False
    fetched = api.client.get("/api/v1/cascade/settings/me").json()
    assert fetched["default_whatsapp_enabled"] is False


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_router_rep_cannot_set_another_reps_defaults(api):  # noqa: F811
    """Cross-user /cascade/settings/{user_id} route is retired; only /settings/me is exposed."""
    response = api.client.put(f"/api/v1/cascade/settings/{owner}", json={"default_call_enabled": False})
    assert response.status_code == 404


def test_router_start_returns_409_when_master_switch_is_off(api):  # noqa: F811
    async def seed(session):
        session.add(a_lead(id="lead-z", external_id="E-z", owner_user_id=owner))
        await session.commit()
    api.db.run(seed)
    response = api.client.post("/api/v1/cascade/leads/lead-z/start")
    assert response.status_code == 409


def test_router_identity_crud(api):  # noqa: F811
    created = api.client.post("/api/v1/cascade/identities", json={"email_address": "owner@forge.example", "display_name": "owner", "is_primary": True})
    assert created.status_code == 200
    identity_id = created.json()["id"]
    listed = api.client.get("/api/v1/cascade/identities").json()
    assert len(listed) == 1
    deleted = api.client.delete(f"/api/v1/cascade/identities/{identity_id}")
    assert deleted.status_code == 200
    assert api.client.get("/api/v1/cascade/identities").json() == []


# --------------------------------------------------------------------------
# Guards and defensive branches not otherwise exercised
# --------------------------------------------------------------------------

def test_update_lead_settings_on_a_lead_with_no_settings_row_raises():
    with temporary_database() as database:
        async def work(session):
            session.add_all(people())
            await session.flush()
            lead = a_lead()
            session.add(lead)
            await session.flush()
            with pytest.raises(cascade.CascadeError, match="not found"):
                await cascade.update_lead_settings(session, lead.id, enabled=True)
        database.run(work)


def test_mobile_numbers_for_lead_with_no_phone_identities_returns_empty_list():
    with temporary_database() as database:
        database.seed_identity(User(id=REP, username="fixture-rep", email="fixture-rep@example.test", display_name="Synthetic User", role="rep"))
        async def work(session):
            lead = a_lead()
            session.add(lead)
            await session.flush()
            return await cascade.mobile_numbers_for_lead(session, lead.id)
        assert database.run(work) == []


def test_is_whatsapp_linked_returns_false_when_the_engine_errors(monkeypatch):
    async def failing_wa_request(*a, **k):
        raise cascade.WaEngineError("wa-engine unreachable")
    monkeypatch.setattr(cascade, "wa_request", failing_wa_request)
    import asyncio
    assert asyncio.run(cascade.is_whatsapp_linked("+12125550100", user_id=owner)) is False


def test_next_state_walks_the_pipeline_and_stops_at_done():
    from types import SimpleNamespace
    settings = SimpleNamespace(call_enabled=True, sms_enabled=True, whatsapp_enabled=True, email_enabled=True)
    assert cascade._next_state(None, settings) == "calling"
    assert cascade._next_state("calling", settings) == "texting"
    assert cascade._next_state("texting", settings) == "whatsapp"
    assert cascade._next_state("whatsapp", settings) == "emailing"
    assert cascade._next_state("emailing", settings) == "done"
    assert cascade._next_state("done", settings) == "done"
    settings.sms_enabled = settings.whatsapp_enabled = False
    assert cascade._next_state("calling", settings) == "emailing"
    settings.call_enabled = settings.email_enabled = False
    assert cascade._next_state(None, settings) == "done"


def test_advance_cascade_raises_if_lead_settings_disappear_after_start():
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            from forge_backend.models.cascade_entities import LeadCascadeSettings
            settings_row = await session.get(LeadCascadeSettings, lead.id)
            await session.delete(settings_row)
            await session.flush()
            with pytest.raises(cascade.CascadeError, match="not found"):
                await cascade.advance_cascade(session, run, moment=MOMENT)
        database.run(work)


def test_cascade_state_unknown_run_id_raises():
    with temporary_database() as database:
        async def work(session):
            with pytest.raises(cascade.CascadeError, match="not found"):
                await cascade.cascade_state(session, "does-not-exist")
        database.run(work)


def test_advance_cascade_on_an_already_finished_run_is_a_no_op(monkeypatch):
    calls = []
    async def fake_phone_request(*a, **k):
        calls.append(a)
        return {"ok": True}
    monkeypatch.setattr(cascade, "phone_request", fake_phone_request)
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True, call_enabled=False, sms_enabled=False, whatsapp_enabled=False, email_enabled=False)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)  # completes immediately: no_channels_enabled
            result = await cascade.advance_cascade(session, run, moment=MOMENT)
            return result
        result = database.run(work)
        assert result == {"advanced": False, "reason": "already_finished"}
        assert calls == []


def test_advance_cascade_when_the_lead_is_missing_from_lookup(monkeypatch):
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            # A persisted run and contact identity hold foreign keys to the lead.
            # Simulate only the missing-row lookup to exercise this defensive path.
            from sqlalchemy.ext.asyncio import AsyncSession
            actual_get = AsyncSession.get
            async def missing_lead_get(self, entity, ident, *args, **kwargs):
                if entity is Lead and ident == lead.id:
                    return None
                return await actual_get(self, entity, ident, *args, **kwargs)
            monkeypatch.setattr(AsyncSession, "get", missing_lead_get)
            await cascade.advance_cascade(session, run, moment=MOMENT)
            return run.state, run.outcome
        state, outcome = database.run(work)
        assert (state, outcome) == ("done", "exhausted")


def test_advance_cascade_with_no_matching_handler_for_the_current_state():
    """Defends the edge case of a run whose state is "done" but whose
    outcome was never set (should not happen through normal transitions,
    but advance_cascade must degrade safely rather than crash)."""
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            run.state = "done"
            await session.flush()
            return await cascade.advance_cascade(session, run, moment=MOMENT)
        result = database.run(work)
        assert result == {"advanced": False, "reason": "done"}


# --------------------------------------------------------------------------
# Calling phase: branches not covered above
# --------------------------------------------------------------------------

def test_calling_phase_advances_through_all_channels_when_mobiles_are_exhausted(monkeypatch):
    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        return {"ok": True, "deviceId": "dev-1"}
    monkeypatch.setattr(cascade, "phone_request", fake_phone_request)
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session, mobiles=())  # no mobiles at all
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True, whatsapp_enabled=False, email_enabled=False)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            assert run.state == "calling"
            await cascade.advance_cascade(session, run, moment=MOMENT)
            return run.state, run.outcome
        state, outcome = database.run(work)
        assert (state, outcome) == ("texting", None)


def test_calling_phase_with_no_mobiles_and_nothing_else_enabled_completes_exhausted():
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session, mobiles=())
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True, sms_enabled=False, whatsapp_enabled=False, email_enabled=False)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            await cascade.advance_cascade(session, run, moment=MOMENT)
            return run.state, run.outcome
        assert database.run(work) == ("done", "exhausted")


def test_calling_phase_still_dials_a_lead_whose_status_is_ignore(monkeypatch):
    calls = []
    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        calls.append(payload)
        return {"ok": True, "deviceId": "dev-1"}
    monkeypatch.setattr(cascade, "phone_request", fake_phone_request)
    with temporary_database() as database:
        # User rule (2026-09-21): lead status never blocks a call.
        async def work(session):
            lead = await seed_base(session)
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            lead.status = "ignore"
            await session.flush()
            await cascade.advance_cascade(session, run, moment=MOMENT)
            attempts = (await session.scalars(select_attempts(run.id))).all()
            return calls, run.call_index, [(a.status, a.reason) for a in attempts]
        calls_made, call_index, attempts = database.run(work)
        assert len(calls_made) == 1
        assert "+12125550100" in calls_made[0].values()
        # call_index only advances when a number is skipped/failed, not when
        # a call is actually placed -- this asserted 1 leftover from when
        # status=="ignore" used to skip the call outright (pre "no
        # restrictions" rule); placing a real call leaves it at 0.
        assert call_index == 0
        assert attempts[0][0] != "skipped"


def test_calling_phase_quarantines_uncertain_phone_engine_error(monkeypatch):
    async def failing_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        raise cascade.PhoneEngineError("bluetooth link down")
    monkeypatch.setattr(cascade, "phone_request", failing_phone_request)
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            await cascade.advance_cascade(session, run, moment=MOMENT)
            attempts = (await session.scalars(select_attempts(run.id))).all()
            return run.call_index, run.active_call_session_id, [(a.status, a.reason) for a in attempts]
        call_index, active_call, attempts = database.run(work)
        assert call_index == 1
        assert active_call is None
        assert attempts == [("uncertain", cascade.UNCERTAIN_REASON)]


@pytest.mark.parametrize("route_unavailable", [False, True])
def test_calling_phase_records_a_failed_attempt_when_the_engine_rejects_the_call(monkeypatch, route_unavailable):
    async def rejecting_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        if route_unavailable:
            raise cascade.PhoneRouteUnavailable("no signal")
        return {"ok": False, "error": "no signal"}
    monkeypatch.setattr(cascade, "phone_request", rejecting_phone_request)
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            await cascade.advance_cascade(session, run, moment=MOMENT)
            attempts = (await session.scalars(select_attempts(run.id))).all()
            return run.call_index, [(a.status, a.reason) for a in attempts]
        call_index, attempts = database.run(work)
        assert call_index == 1
        assert attempts == [("failed", "no signal")]


# --------------------------------------------------------------------------
# Texting phase: branches not covered above
# --------------------------------------------------------------------------

def test_texting_phase_skips_a_number_opted_out_of_sms(monkeypatch):
    # Explicit opt-outs must block dispatch before a provider call.
    texts = []
    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        texts.append(payload)
        return {"ok": True, "deviceId": "dev-1"}
    monkeypatch.setattr(cascade, "phone_request", fake_phone_request)
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True, call_enabled=False, whatsapp_enabled=False, email_enabled=False)
            from forge_backend.models import SmsOptOut
            session.add(SmsOptOut(phone_number="+12125550100", source="manual"))
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            await cascade.advance_cascade(session, run, moment=MOMENT)
            attempts = (await session.scalars(select_attempts(run.id))).all()
            return [(a.status, a.reason) for a in attempts]
        attempts = database.run(work)
        assert texts == []
        assert any(status == "skipped" and "opted out" in reason for status, reason in attempts)


def test_texting_phase_quarantines_uncertain_phone_engine_error(monkeypatch):
    async def failing_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        raise cascade.PhoneEngineError("bluetooth link down")
    monkeypatch.setattr(cascade, "phone_request", failing_phone_request)
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True, call_enabled=False, whatsapp_enabled=False, email_enabled=False)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            await cascade.advance_cascade(session, run, moment=MOMENT)
            attempts = (await session.scalars(select_attempts(run.id))).all()
            return [(a.status, a.reason) for a in attempts]
        assert database.run(work) == [("uncertain", cascade.UNCERTAIN_REASON)]


@pytest.mark.parametrize("route_unavailable", [False, True])
def test_texting_phase_records_a_failed_attempt_when_the_engine_rejects_the_send(monkeypatch, route_unavailable):
    async def rejecting_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        if route_unavailable:
            raise cascade.PhoneRouteUnavailable("device busy")
        return {"ok": False, "error": "device busy"}
    monkeypatch.setattr(cascade, "phone_request", rejecting_phone_request)
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True, call_enabled=False, whatsapp_enabled=False, email_enabled=False)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            await cascade.advance_cascade(session, run, moment=MOMENT)
            attempts = (await session.scalars(select_attempts(run.id))).all()
            return [(a.status, a.reason) for a in attempts]
        assert database.run(work) == [("failed", "device busy")]


def test_texting_phase_transitions_to_whatsapp_when_whatsapp_is_enabled(monkeypatch):
    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        return {"ok": True, "deviceId": "dev-1", "acceptedByPhone": True}
    monkeypatch.setattr(cascade, "phone_request", fake_phone_request)
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True, call_enabled=False, email_enabled=False)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            assert run.state == "texting"
            await cascade.advance_cascade(session, run, moment=MOMENT)
            return run.state, run.outcome
        assert database.run(work) == ("whatsapp", None)


# --------------------------------------------------------------------------
# WhatsApp phase: branches not covered above
# --------------------------------------------------------------------------

def test_whatsapp_phase_quarantines_uncertain_send_error(monkeypatch):
    async def fake_wa_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        if path.startswith("/check/"):
            return {"exists": True}
        raise cascade.WaEngineError("session logged out")
    monkeypatch.setattr(cascade, "wa_request", fake_wa_request)
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True, call_enabled=False, sms_enabled=False, email_enabled=False)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            await cascade.advance_cascade(session, run, moment=MOMENT)
            attempts = (await session.scalars(select_attempts(run.id))).all()
            return [(a.status, a.reason) for a in attempts]
        assert database.run(work) == [("uncertain", cascade.UNCERTAIN_REASON)]


def test_whatsapp_phase_transitions_to_emailing_when_email_is_enabled(monkeypatch):
    async def fake_wa_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        return {"exists": False}
    monkeypatch.setattr(cascade, "wa_request", fake_wa_request)
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True, call_enabled=False, sms_enabled=False)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            assert run.state == "whatsapp"
            await cascade.advance_cascade(session, run, moment=MOMENT)
            return run.state, run.outcome
        assert database.run(work) == ("emailing", None)


# --------------------------------------------------------------------------
# Emailing phase: branches not covered above
# --------------------------------------------------------------------------

def test_emailing_phase_with_no_email_on_file_completes_exhausted():
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True, call_enabled=False, sms_enabled=False, whatsapp_enabled=False)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            await cascade.advance_cascade(session, run, moment=MOMENT)
            attempts = (await session.scalars(select_attempts(run.id))).all()
            return run.state, run.outcome, attempts
        state, outcome, attempts = database.run(work)
        assert (state, outcome) == ("done", "exhausted")
        assert attempts == []


def test_emailing_phase_skips_when_held_by_sending_policy():
    """Removal Target 69 retired legacy lead_cooldown_hours/get_policy; Retained Rule 20 still skips
    unsubscribed recipients via EmailOptOut."""
    from forge_backend.models import EmailOptOut
    from forge_backend.services import sending_policy
    assert not hasattr(sending_policy, "get_policy")
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            session.add(LeadContactIdentity(lead_id=lead.id, kind="email", normalized_value="primary@example.com", display_value="primary@example.com"))
            session.add(EmailOptOut(email_address="primary@example.com", source="test"))
            session.add(Mailbox(owner_user_id=REP, email_address="rep@scottdaleinvestments.com", display_name="Rep", enabled=True, sync_state="active"))
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True, call_enabled=False, sms_enabled=False, whatsapp_enabled=False)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            await cascade.advance_cascade(session, run, moment=MOMENT)
            attempts = (await session.scalars(select_attempts(run.id))).all()
            assert any(a.channel == "email" and a.status == "skipped" for a in attempts)
        database.run(work)

def test_emailing_phase_quarantines_generic_smtp_error(monkeypatch):
    from forge_backend.core.crypto import encrypt_secret
    from forge_backend.services.email_transport import EmailTransportError
    def failing_send_email(**kwargs):
        raise EmailTransportError("SMTP authentication failed")
    monkeypatch.setattr(cascade, "send_email", failing_send_email)
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            session.add(LeadContactIdentity(lead_id=lead.id, kind="email", normalized_value="primary@example.com", display_value="primary@example.com"))
            session.add(Mailbox(owner_user_id=REP, email_address="rep@scottdaleinvestments.com", display_name="Rep", enabled=True, sync_state="active", smtp_host="smtp.example.com", password_encrypted=encrypt_secret("test-password")))
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True, call_enabled=False, sms_enabled=False, whatsapp_enabled=False)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            await cascade.advance_cascade(session, run, moment=MOMENT)
            attempts = (await session.scalars(select_attempts(run.id))).all()
            return [(a.status, a.reason) for a in attempts]
        assert database.run(work) == [("uncertain", cascade.UNCERTAIN_REASON)]


# --------------------------------------------------------------------------
# Router: endpoints with zero coverage above (settings, lead settings,
# successful start/run/advance, identity cross-user paths)
# --------------------------------------------------------------------------

def test_router_read_my_settings(api):  # noqa: F811
    response = api.client.get("/api/v1/cascade/settings/me")
    assert response.status_code == 200
    assert response.json()["user_id"] == owner


def test_router_owner_can_write_a_reps_defaults(api):  # noqa: F811
    """Cross-user /cascade/settings/{user_id} is retired (404); /settings/me updates caller defaults (200)."""
    assert api.client.put(f"/api/v1/cascade/settings/{REP}", json={"default_whatsapp_enabled": False}).status_code == 404
    response = api.client.put("/api/v1/cascade/settings/me", json={"default_whatsapp_enabled": False})
    assert response.status_code == 200
    assert response.json()["user_id"] == owner and response.json()["default_whatsapp_enabled"] is False


def test_router_read_and_write_lead_settings(api):  # noqa: F811
    async def seed(session):
        session.add(a_lead(id="lead-settings", external_id="E-settings", owner_user_id=owner))
        await session.commit()
    api.db.run(seed)
    read = api.client.get("/api/v1/cascade/leads/lead-settings/settings")
    assert read.status_code == 200 and read.json()["enabled"] is False
    written = api.client.put("/api/v1/cascade/leads/lead-settings/settings", json={"enabled": True, "whatsapp_enabled": False})
    assert written.status_code == 200
    assert written.json()["enabled"] is True and written.json()["whatsapp_enabled"] is False


def test_router_trigger_cascade_success(api, monkeypatch):  # noqa: F811
    from forge_backend.api import cascade_router
    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        return {"ok": True, "deviceId": "dev-1"}
    monkeypatch.setattr(cascade, "phone_request", fake_phone_request)
    async def seed(session):
        session.add(a_lead(id="lead-start", external_id="E-start", owner_user_id=owner))
        session.add(LeadContactIdentity(lead_id="lead-start", kind="phone", normalized_value="+12125550100", display_value="+12125550100"))
        session.add(PhoneClassification(phone_number="+12125550100", classification="mobile"))
        await session.commit()
    api.db.run(seed)
    api.client.put("/api/v1/cascade/leads/lead-start/settings", json={"enabled": True})
    response = api.client.post("/api/v1/cascade/leads/lead-start/start")
    assert response.status_code == 200
    body = response.json()
    assert body["state"] == "calling"
    run_id = body["id"]

    run_read = api.client.get(f"/api/v1/cascade/runs/{run_id}")
    assert run_read.status_code == 200 and run_read.json()["id"] == run_id

    advanced = api.client.post(f"/api/v1/cascade/runs/{run_id}/advance")
    assert advanced.status_code == 200
    assert len(advanced.json()["attempts"]) == 1


def test_router_run_not_found_returns_404(api):  # noqa: F811
    assert api.client.get("/api/v1/cascade/runs/does-not-exist").status_code == 404
    assert api.client.post("/api/v1/cascade/runs/does-not-exist/advance").status_code == 404


def test_router_trigger_cascade_with_unknown_acting_for_user_returns_422(api):  # noqa: F811
    async def seed(session):
        session.add(a_lead(id="lead-actingfor", external_id="E-actingfor", owner_user_id=owner))
        await session.commit()
    api.db.run(seed)
    api.client.put("/api/v1/cascade/leads/lead-actingfor/settings", json={"enabled": True})
    response = api.client.post("/api/v1/cascade/leads/lead-actingfor/start?acting_for_user_id=does-not-exist")
    assert response.status_code == 422


def test_router_owner_can_trigger_acting_for_a_rep(api, monkeypatch):  # noqa: F811
    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        return {"ok": True}
    monkeypatch.setattr(cascade, "phone_request", fake_phone_request)
    async def seed(session):
        session.add(a_lead(id="lead-af2", external_id="E-af2", owner_user_id=owner))
        await session.commit()
    api.db.run(seed)
    api.client.put("/api/v1/cascade/leads/lead-af2/settings", json={"enabled": True, "call_enabled": False, "whatsapp_enabled": False, "email_enabled": False})
    response = api.client.post(f"/api/v1/cascade/leads/lead-af2/start?acting_for_user_id={REP}")
    assert response.status_code == 200


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_router_identities_cross_user_view_requires_owner(api):  # noqa: F811
    """Cross-user sender identity access is refused with 404."""
    response = api.client.get(f"/api/v1/cascade/identities?user_id={owner}")
    assert response.status_code == 404


def test_router_owner_can_view_a_reps_identities(api):  # noqa: F811
    """Cross-user sender identity view/add is refused (404); caller can add and view own identity (200)."""
    assert api.client.post(f"/api/v1/cascade/identities?user_id={REP}", json={"email_address": "rep@forge.example"}).status_code == 404
    assert api.client.get(f"/api/v1/cascade/identities?user_id={REP}").status_code == 404
    assert api.client.post("/api/v1/cascade/identities", json={"email_address": "self@forge.example"}).status_code == 200
    response = api.client.get("/api/v1/cascade/identities")
    assert response.status_code == 200 and len(response.json()) == 1


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_router_rep_cannot_add_an_identity_for_another_user(api):  # noqa: F811
    """Cross-user sender identity creation is refused with 404."""
    response = api.client.post(f"/api/v1/cascade/identities?user_id={owner}", json={"email_address": "owner@forge.example"})
    assert response.status_code == 404


def test_router_duplicate_identity_returns_409(api):  # noqa: F811
    api.client.post("/api/v1/cascade/identities", json={"email_address": "dup@forge.example"})
    response = api.client.post("/api/v1/cascade/identities", json={"email_address": "dup@forge.example"})
    assert response.status_code == 409


def test_router_adding_a_new_primary_identity_unsets_the_old_one(api):  # noqa: F811
    first = api.client.post("/api/v1/cascade/identities", json={"email_address": "first@forge.example", "is_primary": True}).json()
    second = api.client.post("/api/v1/cascade/identities", json={"email_address": "second@forge.example", "is_primary": True}).json()
    listed = {item["id"]: item["is_primary"] for item in api.client.get("/api/v1/cascade/identities").json()}
    assert listed[first["id"]] is False
    assert listed[second["id"]] is True


def test_router_delete_identity_not_found(api):  # noqa: F811
    assert api.client.delete("/api/v1/cascade/identities/does-not-exist").status_code == 404


def test_router_owned_lead_guard_unknown_lead_returns_404(api):  # noqa: F811
    assert api.client.get("/api/v1/cascade/leads/does-not-exist/settings").status_code == 404


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_router_owned_lead_guard_protected_lead_returns_404(api):  # noqa: F811
    """Retained Rule 8 / Target 20: shared by default (200), hidden when owner_leads_private is ON (404)."""
    from dbfixtures import TEST_ORGANIZATION
    from forge_backend.models import Organization
    async def seed(session):
        session.add(a_lead(id="lead-foreign", external_id="E-foreign", owner_user_id=owner))
        await session.commit()
    api.db.run(seed)
    assert api.client.get("/api/v1/cascade/leads/lead-foreign/settings").status_code == 200
    async def protect(session):
        org = await session.get(Organization, TEST_ORGANIZATION)
        org.owner_leads_private = True
        await session.commit()
    api.db.run(protect)
    response = api.client.get("/api/v1/cascade/leads/lead-foreign/settings")
    assert response.status_code == 404


@pytest.mark.parametrize("revocation", ["inactive_membership", "deactivated_user", "protected_owner_lead"])
def test_queued_cascade_rechecks_live_authorization_before_dispatch(monkeypatch, revocation):
    """Targets 12/13/14 retired permission_rules; Retained Rules 6 & 8 still block queued
    cascade dispatch when membership/user is deactivated or owner privacy hides the lead."""
    from dbfixtures import TEST_ORGANIZATION
    from forge_backend.models import Organization, OrganizationMembership

    calls = []
    async def unexpected(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("Unauthorized provider call")
    def unexpected_email(**kwargs):
        calls.append(kwargs)
        raise AssertionError("Unauthorized email")
    monkeypatch.setattr(cascade, "phone_request", unexpected)
    monkeypatch.setattr(cascade, "wa_request", unexpected)
    monkeypatch.setattr(cascade, "send_email", unexpected_email)

    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True, call_enabled=True,
                                               sms_enabled=False, whatsapp_enabled=False)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            if revocation == "inactive_membership":
                member = await session.get(OrganizationMembership, (TEST_ORGANIZATION, REP))
                member.active = False
            elif revocation == "deactivated_user":
                rep.active = False
            else:
                lead.owner_user_id = owner
                org = await session.get(Organization, TEST_ORGANIZATION)
                org.owner_leads_private = True
            await session.commit()
            state = run.state
            result = await cascade.advance_cascade(session, run, moment=MOMENT)
            assert result["reason"] == "permission_denied"
            assert not result["advanced"] and run.state == state and run.outcome is None
            assert (await session.scalars(select_attempts(run.id))).all() == []
        database.run(work)
    assert calls == []


def test_revocation_after_call_end_prevents_next_call_but_preserves_reconciliation(monkeypatch):
    """Retained Rule 6: deactivating membership after call end preserves reconciliation
    and prevents the next call from dispatching."""
    from dbfixtures import TEST_ORGANIZATION
    from forge_backend.models import OrganizationMembership

    calls = []
    async def fake_phone(method, path, payload=None, **routing):
        calls.append((path, routing))
        return {"ok": True, "deviceId": "test-phone"}
    monkeypatch.setattr(cascade, "phone_request", fake_phone)
    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session, mobiles=("+12125550100", "+12125550101"))
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True)
            rep = await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, rep)
            assert (await cascade.advance_cascade(session, run, moment=MOMENT))["reason"] == "call_placed"
            call = await session.get(CallSession, run.active_call_session_id)
            call.state = "ended"
            call.disposition = "no_answer"
            member = await session.get(OrganizationMembership, (TEST_ORGANIZATION, REP))
            member.active = False
            await session.commit()
            result = await cascade.advance_cascade(session, run, moment=MOMENT + timedelta(minutes=1))
            assert result["reason"] == "permission_denied"
            assert run.active_call_session_id is None and run.call_index == 1
            attempts = (await session.scalars(select_attempts(run.id))).all()
            assert len(attempts) == 1 and attempts[0].status == "no_answer"
        database.run(work)
    assert calls == [("/call", {"user_id": REP})]


def test_acting_for_email_uses_rep_mailbox_and_sender_attribution(monkeypatch):
    from forge_backend.core.crypto import encrypt_secret
    from forge_backend.models import SendLog
    from forge_backend.models.outbound_entities import OutboundReservation
    from sqlalchemy import select

    sent = {}
    def capture(**kwargs):
        sent.update(kwargs)
    monkeypatch.setattr(cascade, "send_email", capture)

    with temporary_database() as database:
        async def work(session):
            lead = await seed_base(session)
            session.add(LeadContactIdentity(lead_id=lead.id, kind="email", normalized_value="primary@example.com", display_value="primary@example.com"))
            session.add_all([
                Mailbox(id="owner-mail", owner_user_id=owner, email_address="owner@scottdaleinvestments.com", display_name="Owner", enabled=True, sync_state="active"),
                Mailbox(id="rep-mail", owner_user_id=REP, email_address="rep@scottdaleinvestments.com", display_name="Rep", enabled=True, sync_state="active", smtp_host="smtp.example.com", password_encrypted=encrypt_secret("test-password")),
            ])
            await cascade.get_or_create_lead_settings(session, lead)
            await cascade.update_lead_settings(session, lead.id, enabled=True, call_enabled=False, sms_enabled=False, whatsapp_enabled=False)
            owner_user, rep = await session.get(User, owner), await session.get(User, REP)
            run = await cascade.start_cascade(session, lead, owner_user, acting_for=rep)
            await cascade.advance_cascade(session, run, moment=MOMENT)
            assert await session.scalar(select(SendLog.id).where(SendLog.channel == "email").limit(1)) is None
            reservation = await session.scalar(select(OutboundReservation).where(
                OutboundReservation.scope == "cascade", OutboundReservation.parent_id == run.id,
                OutboundReservation.channel == "email",
            ))
            assert reservation is not None
            assert reservation.sender_user_id == REP and reservation.sender_mailbox_id == "rep-mail"
            assert run.triggered_by_user_id == owner and run.acting_for_user_id == REP
        database.run(work)
    assert sent["sender_address"] == "rep@scottdaleinvestments.com"
