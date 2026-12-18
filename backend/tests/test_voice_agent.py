"""Phase 5 (voice agent skeleton): safe actions execute immediately,
lead-reaching actions always go through the pending-actions tray, and
approve/decline actually run (or don't run) the real registered handler.
Audio I/O is out of scope for this module and therefore for these tests —
see services/voice_agent.py's module docstring.
"""
from __future__ import annotations

import pytest

from dbfixtures import TEST_ORGANIZATION, temporary_database
from voice_test_fixtures import seed_voice_people  # noqa: F401
from forge_backend.models import Lead, User, Organization, OrganizationMembership
from forge_backend.models.cascade_entities import CascadeRun, LeadCascadeSettings
from forge_backend.models.entities import LeadContactIdentity
from forge_backend.models.voice_agent_entities import PendingAction
from forge_backend.services import voice_agent as agent
from test_routes_against_database import ADMIN, REP, owner, api, people  # noqa: F401  (shared fixtures)


def a_lead(**overrides) -> Lead:
    defaults = dict(id="lead-1", external_id="E-1", company_name="Acme Co", contact_name="Jane Doe", status="new", owner_user_id=REP, notes="")
    defaults.update(overrides)
    return Lead(**defaults)


# --------------------------------------------------------------------------
# Safe actions run immediately, no confirmation
# --------------------------------------------------------------------------

def test_search_leads_executes_immediately_and_scopes_to_owner_for_a_rep():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            session.add_all([a_lead(id="lead-a", external_id="E-a", company_name="Acme Corp", owner_user_id=REP),
                              a_lead(id="lead-b", external_id="E-b", company_name="Acme Widgets", owner_user_id=owner)])
            await session.flush()
            rep = await session.get(User, REP)
            first = await agent.dispatch_intent(session, user=rep, action_type="search_leads", payload={"query": "acme"})
            exact = await agent.dispatch_intent(session, user=rep, action_type="search_leads", payload={"query": "Acme Widgets"})
            assert [lead["id"] for lead in exact["result"]["leads"]] == ["lead-b"]
            return first
        result = database.run(work)
        assert result["executed"] is True
        assert [lead["id"] for lead in result["result"]["leads"]] == ["lead-a"]


def test_add_note_executes_immediately_and_appends():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            lead = a_lead(notes="existing note")
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            result = await agent.dispatch_intent(session, user=rep, action_type="add_note", payload={"lead_id": lead.id, "text": "called, no answer"})
            return result, lead.notes
        result, notes = database.run(work)
        assert result["executed"] is True
        assert notes == "existing note\ncalled, no answer"


def test_get_lead_summary_denies_a_rep_reading_private_owner_lead():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            (await session.get(Organization, TEST_ORGANIZATION)).owner_leads_private = True
            await session.flush()
            session.add(a_lead(owner_user_id=owner))
            await session.flush()
            rep = await session.get(User, REP)
            with pytest.raises(agent.VoiceAgentError, match="Lead not found"):
                await agent.dispatch_intent(session, user=rep, action_type="get_lead_summary", payload={"lead_id": "lead-1"})
        database.run(work)


def test_unknown_action_type_raises():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            rep = await session.get(User, REP)
            with pytest.raises(agent.VoiceAgentError, match="Unknown action"):
                await agent.dispatch_intent(session, user=rep, action_type="delete_everything", payload={})
        database.run(work)


# --------------------------------------------------------------------------
# Lead-reaching actions always file a pending action
# --------------------------------------------------------------------------

def test_send_sms_never_sends_immediately_it_always_files_a_pending_action(monkeypatch):
    calls = []
    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        calls.append(payload)
        return {"ok": True}
    monkeypatch.setattr(agent, "phone_request", fake_phone_request)

    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            lead = a_lead()
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            return await agent.dispatch_intent(session, user=rep, action_type="send_sms", payload={"lead_id": lead.id, "phone": "+12125550100", "message": "hi"})
        result = database.run(work)
        assert result["executed"] is False
        assert "pending_action_id" in result
        assert calls == []  # the real engine was never touched before approval


def test_approving_a_pending_send_sms_actually_sends_it(monkeypatch):
    calls = []
    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        calls.append(payload)
        return {"ok": True}
    monkeypatch.setattr(agent, "phone_request", fake_phone_request)

    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            lead = a_lead()
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            dispatched = await agent.dispatch_intent(session, user=rep, action_type="send_sms", payload={"lead_id": lead.id, "phone": "+12125550100", "message": "hi"})
            resolved = await agent.approve_pending_action(session, dispatched["pending_action_id"], actor=rep)
            return resolved.status, resolved.result_json
        status, result = database.run(work)
        assert status == "executed"
        assert result["sent"] is False and result["accepted_by_phone"] is True
        assert calls == [{"phone": "+12125550100", "message": "hi", "deviceMode": "selected"}]


def test_declining_a_pending_action_never_calls_the_engine(monkeypatch):
    calls = []
    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        calls.append(payload)
        return {"ok": True}
    monkeypatch.setattr(agent, "phone_request", fake_phone_request)

    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            lead = a_lead()
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            dispatched = await agent.dispatch_intent(session, user=rep, action_type="send_sms", payload={"lead_id": lead.id, "phone": "+12125550100", "message": "hi"})
            resolved = await agent.decline_pending_action(session, dispatched["pending_action_id"], actor=rep)
            return resolved.status
        assert database.run(work) == "declined"
        assert calls == []


def test_a_pending_action_that_fails_on_approval_is_marked_failed_not_silently_dropped(monkeypatch):
    async def failing_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        return {"ok": False, "error": "device offline"}
    monkeypatch.setattr(agent, "phone_request", failing_phone_request)

    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            lead = a_lead()
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            dispatched = await agent.dispatch_intent(session, user=rep, action_type="send_sms", payload={"lead_id": lead.id, "phone": "+12125550100", "message": "hi"})
            with pytest.raises(agent.VoiceAgentError):
                await agent.approve_pending_action(session, dispatched["pending_action_id"], actor=rep)
            row = await session.get(PendingAction, dispatched["pending_action_id"])
            return row.status, row.result_json
        status, result = database.run(work)
        assert status == "failed"
        assert "device offline" in result["error"]


def test_approving_send_sms_raises_when_the_phone_engine_itself_errors(monkeypatch):
    async def raising_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        raise agent.PhoneEngineError("bluetooth link down")
    monkeypatch.setattr(agent, "phone_request", raising_phone_request)

    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            lead = a_lead()
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            dispatched = await agent.dispatch_intent(session, user=rep, action_type="send_sms", payload={"lead_id": lead.id, "phone": "+12125550100", "message": "hi"})
            with pytest.raises(agent.VoiceAgentError, match="bluetooth link down"):
                await agent.approve_pending_action(session, dispatched["pending_action_id"], actor=rep)
            row = await session.get(PendingAction, dispatched["pending_action_id"])
            return row.status
        assert database.run(work) == "failed"


def test_a_rep_cannot_approve_another_reps_pending_action():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            lead = a_lead(owner_user_id=REP)
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            admin = await session.get(User, ADMIN)
            dispatched = await agent.dispatch_intent(session, user=rep, action_type="send_sms", payload={"lead_id": lead.id, "phone": "+12125550100", "message": "hi"})
            with pytest.raises(agent.VoiceAgentError, match="another operator"):
                await agent.approve_pending_action(session, dispatched["pending_action_id"], actor=admin)
        database.run(work)


def test_owner_cannot_approve_other_operators_pending_action(monkeypatch):
    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        return {"ok": True}
    monkeypatch.setattr(agent, "phone_request", fake_phone_request)

    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            lead = a_lead(owner_user_id=REP)
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            owner_user = await session.get(User, owner)
            dispatched = await agent.dispatch_intent(session, user=rep, action_type="send_sms", payload={"lead_id": lead.id, "phone": "+12125550100", "message": "hi"})
            with pytest.raises(agent.VoiceAgentError, match="another operator"):
                await agent.approve_pending_action(session, dispatched["pending_action_id"], actor=owner_user)
            return (await session.get(PendingAction, dispatched["pending_action_id"])).status
        assert database.run(work) == "pending"


def test_resolving_an_already_resolved_pending_action_raises():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            lead = a_lead()
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            dispatched = await agent.dispatch_intent(session, user=rep, action_type="send_sms", payload={"lead_id": lead.id, "phone": "+12125550100", "message": "hi"})
            await agent.decline_pending_action(session, dispatched["pending_action_id"], actor=rep)
            with pytest.raises(agent.VoiceAgentError, match="already resolved"):
                await agent.decline_pending_action(session, dispatched["pending_action_id"], actor=rep)
        database.run(work)


# --------------------------------------------------------------------------
# Router
# --------------------------------------------------------------------------

def test_router_dispatch_list_and_approve_round_trip(api, monkeypatch):  # noqa: F811
    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        return {"ok": True}
    monkeypatch.setattr(agent, "phone_request", fake_phone_request)

    async def seed(session):
        session.add(a_lead(id="lead-v", external_id="E-v", owner_user_id=owner))
        await session.commit()
    api.db.run(seed)

    dispatched = api.client.post("/api/v1/voice-agent/dispatch", json={"action_type": "send_sms", "payload": {"lead_id": "lead-v", "phone": "+12125550100", "message": "hi"}})
    assert dispatched.status_code == 200
    body = dispatched.json()
    assert body["executed"] is False

    pending = api.client.get("/api/v1/voice-agent/pending").json()
    assert len(pending) == 1 and pending[0]["id"] == body["pending_action_id"]
    assert api.client.get(f"/api/v1/voice-agent/pending/{body['pending_action_id']}").json()["status"] == "pending"

    approved = api.client.post(f"/api/v1/voice-agent/pending/{body['pending_action_id']}/approve")
    assert approved.status_code == 200
    assert approved.json()["status"] == "executed"
    assert api.client.get(f"/api/v1/voice-agent/pending/{body['pending_action_id']}").json()["status"] == "executed"

    assert api.client.get("/api/v1/voice-agent/pending").json() == []


def test_router_unknown_action_returns_422(api):  # noqa: F811
    response = api.client.post("/api/v1/voice-agent/dispatch", json={"action_type": "nonsense", "payload": {}})
    assert response.status_code == 422


def test_router_decline_round_trip(api):  # noqa: F811
    async def seed(session):
        session.add(a_lead(id="lead-w", external_id="E-w", owner_user_id=owner))
        await session.commit()
    api.db.run(seed)
    dispatched = api.client.post("/api/v1/voice-agent/dispatch", json={"action_type": "send_sms", "payload": {"lead_id": "lead-w", "phone": "+12125550100", "message": "hi"}}).json()
    declined = api.client.post(f"/api/v1/voice-agent/pending/{dispatched['pending_action_id']}/decline")
    assert declined.status_code == 200
    assert declined.json()["status"] == "declined"
    assert api.client.get(f"/api/v1/voice-agent/pending/{dispatched['pending_action_id']}").json()["status"] == "declined"


def test_router_approve_unknown_pending_action_returns_404(api):  # noqa: F811
    response = api.client.post("/api/v1/voice-agent/pending/does-not-exist/approve")
    assert response.status_code == 404


def test_router_decline_unknown_pending_action_returns_404(api):  # noqa: F811
    response = api.client.post("/api/v1/voice-agent/pending/does-not-exist/decline")
    assert response.status_code == 404
    assert api.client.get("/api/v1/voice-agent/pending/does-not-exist").status_code == 404


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_router_list_pending_is_scoped_to_the_reps_own(api):  # noqa: F811
    async def seed(session):
        session.add_all([
            a_lead(id="lead-mine", external_id="E-mine", owner_user_id=REP),
            a_lead(id="lead-theirs", external_id="E-theirs", owner_user_id=owner),
        ])
        await session.commit()
    api.db.run(seed)
    api.client.post("/api/v1/voice-agent/dispatch", json={"action_type": "send_sms", "payload": {"lead_id": "lead-mine", "phone": "+12125550100", "message": "hi"}})

    async def owner_dispatches_too(session):
        from forge_backend.services import voice_agent as agent_svc
        owner_user = await session.get(User, owner)
        result = await agent_svc.dispatch_intent(session, user=owner_user, action_type="send_sms", payload={"lead_id": "lead-theirs", "phone": "+12125550100", "message": "hi"})
        return result["pending_action_id"]
    owner_pending_id = api.db.run(owner_dispatches_too)

    pending = api.client.get("/api/v1/voice-agent/pending").json()
    assert len(pending) == 1
    assert pending[0]["payload"]["lead_id"] == "lead-mine"
    assert api.client.get(f"/api/v1/voice-agent/pending/{owner_pending_id}").status_code == 404


# --------------------------------------------------------------------------
# Every registered tool's success path, and guards not reachable through the
# router's own Pydantic validation
# --------------------------------------------------------------------------

def test_search_leads_rejects_an_empty_query():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            rep = await session.get(User, REP)
            with pytest.raises(agent.VoiceAgentError, match="query is required"):
                await agent.dispatch_intent(session, user=rep, action_type="search_leads", payload={"query": "  "})
        database.run(work)


def test_search_leads_is_unrestricted_for_owner():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            session.add_all([a_lead(id="lead-a", external_id="E-a", company_name="Acme Corp", owner_user_id=REP),
                              a_lead(id="lead-b", external_id="E-b", company_name="Acme Widgets", owner_user_id=owner)])
            await session.flush()
            owner_user = await session.get(User, owner)
            return await agent.dispatch_intent(session, user=owner_user, action_type="search_leads", payload={"query": "acme"})
        result = database.run(work)
        assert {lead["id"] for lead in result["result"]["leads"]} == {"lead-a", "lead-b"}


def test_get_lead_summary_succeeds_for_the_owning_rep():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            lead = a_lead(notes="prior note")
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            return await agent.dispatch_intent(session, user=rep, action_type="get_lead_summary", payload={"lead_id": lead.id})
        result = database.run(work)
        assert result["executed"] is True
        assert result["result"]["company_name"] == "Acme Co"
        assert result["result"]["notes"] == "prior note"
        assert result["result"]["score"] is None  # never scored — no LeadScore row, not a crash


def test_get_lead_summary_unknown_lead_raises():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            rep = await session.get(User, REP)
            with pytest.raises(agent.VoiceAgentError, match="Lead not found"):
                await agent.dispatch_intent(session, user=rep, action_type="get_lead_summary", payload={"lead_id": "does-not-exist"})
        database.run(work)


def test_add_note_rejects_empty_text():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            lead = a_lead()
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            with pytest.raises(agent.VoiceAgentError, match="text is required"):
                await agent.dispatch_intent(session, user=rep, action_type="add_note", payload={"lead_id": lead.id, "text": "  "})
        database.run(work)


def test_add_note_unknown_lead_raises():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            rep = await session.get(User, REP)
            with pytest.raises(agent.VoiceAgentError, match="Lead not found"):
                await agent.dispatch_intent(session, user=rep, action_type="add_note", payload={"lead_id": "does-not-exist", "text": "hi"})
        database.run(work)


def test_add_note_denies_a_rep_on_private_owner_lead():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            (await session.get(Organization, TEST_ORGANIZATION)).owner_leads_private = True
            await session.flush()
            lead = a_lead(owner_user_id=owner)
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            with pytest.raises(agent.VoiceAgentError, match="Lead not found"):
                await agent.dispatch_intent(session, user=rep, action_type="add_note", payload={"lead_id": lead.id, "text": "hi"})
        database.run(work)


def test_send_sms_rejects_a_lead_with_no_saved_phone_and_no_explicit_one():
    # send_sms is confirm-first: dispatch_intent only files the pending
    # action (no validation happens until a human approves it), so the
    # guard fires at approve_pending_action time, not here. With a lead_id
    # given and no explicit phone, it now looks up the lead's saved mobile
    # number (voice commands never carry a phone number) rather than just
    # requiring one in the payload.
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            lead = a_lead()
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            dispatched = await agent.dispatch_intent(session, user=rep, action_type="send_sms", payload={"lead_id": lead.id, "phone": "", "message": "hi"})
            with pytest.raises(agent.VoiceAgentError, match="No phone number"):
                await agent.approve_pending_action(session, dispatched["pending_action_id"], actor=rep)
        database.run(work)


def test_send_sms_rejects_an_empty_message_with_a_bare_phone():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            rep = await session.get(User, REP)
            dispatched = await agent.dispatch_intent(session, user=rep, action_type="send_sms", payload={"phone": "+12125550100", "message": "  "})
            with pytest.raises(agent.VoiceAgentError, match="required"):
                await agent.approve_pending_action(session, dispatched["pending_action_id"], actor=rep)
        database.run(work)


def test_send_sms_denies_a_rep_on_private_owner_lead():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            (await session.get(Organization, TEST_ORGANIZATION)).owner_leads_private = True
            await session.flush()
            lead = a_lead(owner_user_id=owner)
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            dispatched = await agent.dispatch_intent(session, user=rep, action_type="send_sms", payload={"lead_id": lead.id, "phone": "+12125550100", "message": "hi"})
            with pytest.raises(agent.VoiceAgentError, match="Lead not found"):
                await agent.approve_pending_action(session, dispatched["pending_action_id"], actor=rep)
        database.run(work)


def test_approving_send_sms_denied_by_compliance_policy_raises_and_marks_failed(monkeypatch):
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            lead = a_lead(do_not_engage=True)
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            # dispatch_intent itself doesn't check campaign_block_reason until
            # approval time, since the lead-reaching action is only actually
            # run when a human approves it — a lead can go do-not-engage
            # between "file the pending action" and "approve it".
            dispatched = await agent.dispatch_intent(session, user=rep, action_type="send_sms", payload={"lead_id": lead.id, "phone": "+12125550100", "message": "hi"})
            with pytest.raises(agent.VoiceAgentError):
                await agent.approve_pending_action(session, dispatched["pending_action_id"], actor=rep)
            from forge_backend.models.voice_agent_entities import PendingAction as PA
            row = await session.get(PA, dispatched["pending_action_id"])
            return row.status
        assert database.run(work) == "failed"


def test_approving_send_sms_held_by_sending_policy_cooldown_raises():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            lead = a_lead()
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            from forge_backend.services.sending_policy import record_send
            await record_send(session, channel="sms", user_id=REP, destination="+12125550100", lead=lead)
            dispatched = await agent.dispatch_intent(session, user=rep, action_type="send_sms", payload={"lead_id": lead.id, "phone": "+12125550100", "message": "hi"})
            with pytest.raises(agent.VoiceAgentError):
                await agent.approve_pending_action(session, dispatched["pending_action_id"], actor=rep)
        database.run(work)


def test_send_sms_with_no_lead_id_sends_to_a_bare_number(monkeypatch):
    """A voice command can name just a phone number with no CRM lead behind
    it — send_sms must not require one."""
    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        return {"ok": True}
    monkeypatch.setattr(agent, "phone_request", fake_phone_request)
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            rep = await session.get(User, REP)
            dispatched = await agent.dispatch_intent(session, user=rep, action_type="send_sms", payload={"phone": "+12125550100", "message": "hi"})
            resolved = await agent.approve_pending_action(session, dispatched["pending_action_id"], actor=rep)
            return resolved.status
        assert database.run(work) == "executed"


def test_approve_unknown_pending_action_raises():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            rep = await session.get(User, REP)
            with pytest.raises(agent.VoiceAgentError, match="not found"):
                await agent.approve_pending_action(session, "does-not-exist", actor=rep)
        database.run(work)


def test_decline_unknown_pending_action_raises():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            rep = await session.get(User, REP)
            with pytest.raises(agent.VoiceAgentError, match="not found"):
                await agent.decline_pending_action(session, "does-not-exist", actor=rep)
        database.run(work)


def test_approving_an_already_approved_action_raises():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            lead = a_lead()
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            dispatched = await agent.dispatch_intent(session, user=rep, action_type="send_sms", payload={"lead_id": lead.id, "phone": "+12125550100", "message": "hi"})
            await agent.decline_pending_action(session, dispatched["pending_action_id"], actor=rep)
            with pytest.raises(agent.VoiceAgentError, match="already resolved"):
                await agent.approve_pending_action(session, dispatched["pending_action_id"], actor=rep)
        database.run(work)


def test_decline_denied_for_another_operator():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            lead = a_lead(owner_user_id=REP)
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            admin = await session.get(User, ADMIN)
            dispatched = await agent.dispatch_intent(session, user=rep, action_type="send_sms", payload={"lead_id": lead.id, "phone": "+12125550100", "message": "hi"})
            with pytest.raises(agent.VoiceAgentError, match="another operator"):
                await agent.decline_pending_action(session, dispatched["pending_action_id"], actor=admin)
        database.run(work)


def test_approve_with_an_action_type_no_longer_in_the_registry_raises():
    """Defends the edge case where a pending action was filed under an
    action type that has since been removed from TOOL_REGISTRY."""
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            rep = await session.get(User, REP)
            from forge_backend.models.voice_agent_entities import PendingAction as PA
            pending = PA(user_id=REP, action_type="retired_action", payload_json={})
            session.add(pending)
            await session.flush()
            with pytest.raises(agent.VoiceAgentError, match="Unknown action"):
                await agent.approve_pending_action(session, pending.id, actor=rep)
        database.run(work)


# --------------------------------------------------------------------------
# resolve_lead by contact_name (voice commands never have a lead_id)
# --------------------------------------------------------------------------

def test_resolve_lead_by_contact_name_finds_a_unique_match():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            session.add(a_lead(id="lead-j", external_id="E-j", company_name="Johnson Roofing", contact_name="Mr. Johnson"))
            await session.flush()
            rep = await agent.authorize_voice_member(session, REP)
            lead = await agent.resolve_lead(session, rep, {"contact_name": "Johnson"})
            return lead.id
        assert database.run(work) == "lead-j"


def test_resolve_lead_by_contact_name_raises_on_no_match():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            rep = await session.get(User, REP)
            with pytest.raises(agent.VoiceAgentError, match="No lead found"):
                await agent.resolve_lead(session, rep, {"contact_name": "Nobody"})
        database.run(work)


def test_resolve_lead_by_contact_name_raises_on_ambiguous_match():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            session.add_all([
                a_lead(id="lead-1", external_id="E-1", contact_name="John Smith"),
                a_lead(id="lead-2", external_id="E-2", contact_name="Johnny Appleseed"),
            ])
            await session.flush()
            rep = await agent.authorize_voice_member(session, REP)
            with pytest.raises(agent.VoiceAgentError, match="Multiple leads match"):
                await agent.resolve_lead(session, rep, {"contact_name": "John"})
        database.run(work)


def test_send_sms_by_contact_name_uses_the_leads_saved_mobile_number(monkeypatch):
    calls = []
    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        calls.append(payload)
        return {"ok": True}
    monkeypatch.setattr(agent, "phone_request", fake_phone_request)

    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            lead = a_lead(id="lead-j", external_id="E-j", contact_name="Mr. Johnson")
            session.add(lead)
            session.add(LeadContactIdentity(lead_id=lead.id, kind="phone", normalized_value="+12125550199", display_value="+12125550199"))
            await session.flush()
            rep = await session.get(User, REP)
            dispatched = await agent.dispatch_intent(session, user=rep, action_type="send_sms", payload={"contact_name": "Johnson", "message": "I will call you soon"})
            resolved = await agent.approve_pending_action(session, dispatched["pending_action_id"], actor=rep)
            return resolved.status
        assert database.run(work) == "executed"
    assert calls == [{"phone": "+12125550199", "message": "I will call you soon", "deviceMode": "selected"}]


# --------------------------------------------------------------------------
# place_call / send_whatsapp / start_cascade / update_lead_status
# --------------------------------------------------------------------------

def test_place_call_is_confirm_first_and_uses_the_saved_number(monkeypatch):
    calls = []
    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        calls.append(payload)
        return {"ok": True}
    monkeypatch.setattr(agent, "phone_request", fake_phone_request)

    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            lead = a_lead(id="lead-j", external_id="E-j", contact_name="Mr. Johnson")
            session.add(lead)
            session.add(LeadContactIdentity(lead_id=lead.id, kind="phone", normalized_value="+12125550199", display_value="+12125550199"))
            await session.flush()
            rep = await session.get(User, REP)
            dispatched = await agent.dispatch_intent(session, user=rep, action_type="place_call", payload={"contact_name": "Johnson"})
            assert dispatched["executed"] is False
            resolved = await agent.approve_pending_action(session, dispatched["pending_action_id"], actor=rep)
            return resolved.status
        assert database.run(work) == "executed"
    assert calls == [{"phone": "+12125550199", "deviceMode": "selected"}]


def test_place_call_without_a_saved_number_raises():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            lead = a_lead(id="lead-j", external_id="E-j", contact_name="Mr. Johnson")
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            dispatched = await agent.dispatch_intent(session, user=rep, action_type="place_call", payload={"contact_name": "Johnson"})
            with pytest.raises(agent.VoiceAgentError, match="No phone number"):
                await agent.approve_pending_action(session, dispatched["pending_action_id"], actor=rep)
        database.run(work)


def test_send_whatsapp_checks_the_number_is_linked_before_sending(monkeypatch):
    wa_calls = []
    async def fake_is_linked(number, **_routing):
        return True
    async def fake_wa_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        wa_calls.append(payload)
        return {"id": "wamid-1"}
    monkeypatch.setattr(agent, "is_whatsapp_linked", fake_is_linked)
    monkeypatch.setattr(agent, "wa_request", fake_wa_request)

    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            lead = a_lead(id="lead-j", external_id="E-j", contact_name="Mr. Johnson")
            session.add(lead)
            session.add(LeadContactIdentity(lead_id=lead.id, kind="phone", normalized_value="+12125550199", display_value="+12125550199"))
            await session.flush()
            rep = await session.get(User, REP)
            dispatched = await agent.dispatch_intent(session, user=rep, action_type="send_whatsapp", payload={"contact_name": "Johnson", "message": "hi"})
            resolved = await agent.approve_pending_action(session, dispatched["pending_action_id"], actor=rep)
            return resolved.status
        assert database.run(work) == "executed"
    assert wa_calls == [{"to": "+12125550199", "message": "hi"}]


def test_send_whatsapp_raises_when_number_is_not_linked(monkeypatch):
    async def fake_is_linked(number, **_routing):
        return False
    monkeypatch.setattr(agent, "is_whatsapp_linked", fake_is_linked)

    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            lead = a_lead(id="lead-j", external_id="E-j", contact_name="Mr. Johnson")
            session.add(lead)
            session.add(LeadContactIdentity(lead_id=lead.id, kind="phone", normalized_value="+12125550199", display_value="+12125550199"))
            await session.flush()
            rep = await session.get(User, REP)
            dispatched = await agent.dispatch_intent(session, user=rep, action_type="send_whatsapp", payload={"contact_name": "Johnson", "message": "hi"})
            with pytest.raises(agent.VoiceAgentError, match="not on WhatsApp"):
                await agent.approve_pending_action(session, dispatched["pending_action_id"], actor=rep)
        database.run(work)


def test_start_cascade_is_confirm_first_and_starts_a_real_run(monkeypatch):
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            lead = a_lead(id="lead-j", external_id="E-j", contact_name="Mr. Johnson")
            session.add(lead)
            await session.flush()
            session.add(LeadCascadeSettings(lead_id=lead.id, enabled=True))
            await session.flush()
            rep = await session.get(User, REP)
            dispatched = await agent.dispatch_intent(session, user=rep, action_type="start_cascade", payload={"contact_name": "Johnson"})
            assert dispatched["executed"] is False
            resolved = await agent.approve_pending_action(session, dispatched["pending_action_id"], actor=rep)
            return resolved.status, resolved.result_json
        status, result = database.run(work)
        assert status == "executed"
        assert result["state"] == "calling"


def test_start_cascade_raises_when_disabled_for_the_lead():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            lead = a_lead(id="lead-j", external_id="E-j", contact_name="Mr. Johnson")
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            dispatched = await agent.dispatch_intent(session, user=rep, action_type="start_cascade", payload={"contact_name": "Johnson"})
            with pytest.raises(agent.VoiceAgentError, match="turned off"):
                await agent.approve_pending_action(session, dispatched["pending_action_id"], actor=rep)
        database.run(work)


def test_update_lead_status_executes_immediately_and_normalizes():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            lead = a_lead(id="lead-j", external_id="E-j", contact_name="Mr. Johnson", status="new")
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            result = await agent.dispatch_intent(session, user=rep, action_type="update_lead_status", payload={"contact_name": "Johnson", "status": "engaging"})
            return result
        result = database.run(work)
        assert result["executed"] is True
        assert result["result"]["status"] == "engaging"

@pytest.mark.parametrize("action_type", ["send_sms", "place_call", "send_whatsapp", "bare_sms"])
def test_voice_denies_destination_on_private_owner_lead(monkeypatch, action_type):
    calls = []

    async def unexpected_transport(*args, **kwargs):
        calls.append((args, kwargs))
        return {"ok": True, "id": "should-not-send"}

    monkeypatch.setattr(agent, "phone_request", unexpected_transport)
    monkeypatch.setattr(agent, "wa_request", unexpected_transport)
    monkeypatch.setattr(agent, "is_whatsapp_linked", unexpected_transport)
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            (await session.get(Organization, TEST_ORGANIZATION)).owner_leads_private = True
            await session.flush()
            own = a_lead(id="voice-own", external_id="voice-own-ext")
            other = a_lead(id="voice-other", external_id="voice-other-ext", owner_user_id=owner)
            session.add_all([own, other])
            await session.flush()
            session.add(LeadContactIdentity(lead_id=other.id, kind="phone",
                                            normalized_value="+12125550199", display_value="+12125550199"))
            await session.flush()
            rep = await session.get(User, REP)
            payload = {"phone": "+12125550199", "message": "Hello"}
            if action_type != "bare_sms":
                payload["lead_id"] = own.id
            dispatched = await agent.dispatch_intent(
                session, user=rep, action_type="send_sms" if action_type == "bare_sms" else action_type, payload=payload)
            with pytest.raises(agent.VoiceAgentError, match="Lead not found"):
                await agent.approve_pending_action(session, dispatched["pending_action_id"], actor=rep)
            pending = await session.get(PendingAction, dispatched["pending_action_id"])
            assert pending.status == "failed"

        database.run(work)
    assert calls == []


@pytest.mark.parametrize("actor_id", [REP, owner])
def test_voice_sms_uses_only_authorized_bridge(monkeypatch, actor_id):
    calls = []

    async def capture_transport(method, path, payload=None, **routing):
        calls.append((path, routing))
        return {"ok": True}

    monkeypatch.setattr(agent, "phone_request", capture_transport)
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            actor = await session.get(User, actor_id)
            pending = await agent.dispatch_intent(session, user=actor, action_type="send_sms",
                                                  payload={"phone": "+12125550100", "message": "Hello"})
            resolved = await agent.approve_pending_action(session, pending["pending_action_id"], actor=actor)
            assert resolved.status == "executed"

        database.run(work)
    assert calls == [("/send-sms", {"user_id": actor_id})]

@pytest.mark.parametrize("revocation", ["inactive_user", "inactive_membership"])
def test_approval_rechecks_original_requesters_current_authorization(monkeypatch, revocation):
    calls = []
    async def unexpected_transport(*args, **kwargs):
        calls.append((args, kwargs))
        return {"ok": True}
    monkeypatch.setattr(agent, "phone_request", unexpected_transport)
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            rep = await session.get(User, REP)
            result = await agent.dispatch_intent(
                session, user=rep, action_type="send_sms",
                payload={"phone": "+12125550100", "message": "Hello"})
            if revocation == "inactive_user":
                rep.active = False
            else:
                member = await session.get(OrganizationMembership, (TEST_ORGANIZATION, REP))
                member.active = False
            await session.commit()
            with pytest.raises(agent.VoiceAgentError, match="Active organization membership required"):
                await agent.approve_pending_action(session, result["pending_action_id"], actor=rep)
            assert (await session.get(PendingAction, result["pending_action_id"])).status == "pending"
        database.run(work)
    assert calls == []


def test_dispatch_uses_active_membership_not_cached_permissions():
    from sqlalchemy import select
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            rep = await session.get(User, REP)
            member = await session.get(OrganizationMembership, (TEST_ORGANIZATION, REP))
            member.active = False
            await session.commit()
            rep._forge_permissions = {"leads.write"}
            with pytest.raises(agent.VoiceAgentError, match="Active organization membership required"):
                await agent.dispatch_intent(session, user=rep, action_type="send_sms",
                                            payload={"phone": "+12125550100", "message": "Hello"})
            assert (await session.scalars(select(PendingAction))).all() == []
        database.run(work)


def test_voice_approval_uses_current_membership_role_instead_of_global_owner_role():
    from dbfixtures import TEST_ORGANIZATION
    from forge_backend.models import OrganizationMembership

    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            rep = await session.get(User, REP)
            owner_user = await session.get(User, owner)
            result = await agent.dispatch_intent(
                session, user=rep, action_type="send_sms",
                payload={"phone": "+12125550100", "message": "Hello"})
            member = await session.get(OrganizationMembership, (TEST_ORGANIZATION, owner_user.id))
            member.role_id = "test-role-rep"
            await session.commit()
            assert owner_user.role == "owner"
            with pytest.raises(agent.VoiceAgentError, match="another operator"):
                await agent.approve_pending_action(session, result["pending_action_id"], actor=owner_user)
            pending = await session.get(PendingAction, result["pending_action_id"])
            assert pending.status == "pending"

        database.run(work)


def test_expired_voice_confirmation_cannot_dispatch():
    from datetime import datetime, timedelta, timezone
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            rep = await session.get(User, REP)
            moment = datetime.now(timezone.utc)
            result = await agent.dispatch_intent(session, user=rep, action_type="send_sms", payload={}, moment=moment)
            with pytest.raises(agent.VoiceAgentError, match="expired"):
                await agent.approve_pending_action(session, result["pending_action_id"], actor=rep, moment=moment + timedelta(minutes=6))
            row = await session.get(PendingAction, result["pending_action_id"])
            assert row.status == "failed"
            assert "expired" in row.result_json["error"]
        database.run(work)


def test_expired_confirmation_never_invokes_handler_fixture(monkeypatch):
    import asyncio
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    moment = datetime.now(timezone.utc)
    pending = SimpleNamespace(id="fixture", status="pending", user_id=REP, action_type="send_sms",
                              created_at=moment - timedelta(minutes=6), result_json=None)
    actor = SimpleNamespace(id=REP, role="rep")
    db = SimpleNamespace(get=AsyncMock(return_value=pending), commit=AsyncMock())
    authorize = AsyncMock(return_value=actor)
    claim = AsyncMock(return_value=True)
    handler = AsyncMock()
    original = agent.TOOL_REGISTRY["send_sms"]
    monkeypatch.setattr(agent, "authorize_voice_member", authorize)
    monkeypatch.setattr(agent, "_claim_pending", claim)
    monkeypatch.setitem(agent.TOOL_REGISTRY, "send_sms", agent.ToolSpec(
        original.name, original.requires_confirmation, handler))
    with pytest.raises(agent.VoiceAgentError, match="expired"):
        asyncio.run(agent.approve_pending_action(db, pending.id, actor=actor, moment=moment))
    claim.assert_awaited_once()
    assert claim.await_args.kwargs["claim_status"] == "failed"
    handler.assert_not_awaited()


def test_voice_search_and_resolution_reject_overlong_queries_without_server_error():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            rep = await agent.authorize_voice_member(session, REP)
            with pytest.raises(agent.VoiceAgentError, match="at most 120"):
                await agent.dispatch_intent(session, user=rep, action_type="search_leads", payload={"query": "x" * 121})
            with pytest.raises(agent.VoiceAgentError, match="at most 120"):
                await agent.resolve_lead(session, rep, {"contact_name": "x" * 121})
        database.run(work)
