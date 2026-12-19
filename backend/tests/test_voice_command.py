"""Voice command intent parsing: the real HTTP call to Groq is monkeypatched
out (same pattern as test_auto_reply_drafts.py), leaving the parse -> dispatch
-> spoken-reply pipeline under real test."""
from __future__ import annotations

import pytest

from dbfixtures import temporary_database
from voice_test_fixtures import seed_voice_people  # noqa: F401
from forge_backend.models import Lead, User
from forge_backend.models.entities import LeadContactIdentity
from forge_backend.services import voice_agent as agent
from forge_backend.services import voice_command as vc
from forge_backend.services.key_pool_manager import add_key
from test_routes_against_database import ADMIN, REP, owner, api, people  # noqa: F401  (shared fixtures)


def a_lead(**overrides) -> Lead:
    defaults = dict(id="lead-1", external_id="E-1", company_name="Johnson Roofing", contact_name="Mr. Johnson", status="new", owner_user_id=REP, notes="")
    defaults.update(overrides)
    return Lead(**defaults)


def fake_intent(intent: dict):
    return lambda api_key, text: intent


# --------------------------------------------------------------------------
# parse_intent / run_voice_command
# --------------------------------------------------------------------------

def test_run_voice_command_dispatches_a_read_only_action_immediately(monkeypatch):
    monkeypatch.setattr(vc, "_call_groq", fake_intent({"action_type": "search_leads", "payload": {"query": "johnson"}}))
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            session.add(a_lead())
            await session.flush()
            await add_key(session, provider="groq", secret="sk-test", label="", added_by_user_id=owner)
            rep = await session.get(User, REP)
            return await vc.run_voice_command(session, user=rep, text="find johnson")
        result = database.run(work)
        assert result["executed"] is True
        assert "Johnson Roofing" in result["reply"]


def test_run_voice_command_files_a_pending_action_for_send_sms_and_previews_it(monkeypatch):
    monkeypatch.setattr(vc, "_call_groq", fake_intent({"action_type": "send_sms", "payload": {"contact_name": "Johnson", "message": "I will call you soon"}}))
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            lead = a_lead()
            session.add(lead)
            session.add(LeadContactIdentity(lead_id=lead.id, kind="phone", normalized_value="+12125550199", display_value="+12125550199"))
            await session.flush()
            await add_key(session, provider="groq", secret="sk-test", label="", added_by_user_id=owner)
            rep = await session.get(User, REP)
            return await vc.run_voice_command(session, user=rep, text="text mr johnson and tell him I'll call him soon")
        result = database.run(work)
        assert result["executed"] is False
        assert "pending_action_id" in result
        assert "Mr. Johnson" in result["reply"]
        assert "confirm" in result["reply"].lower()


def test_run_voice_command_unknown_intent_replies_without_dispatching(monkeypatch):
    monkeypatch.setattr(vc, "_call_groq", fake_intent({"action_type": "unknown", "payload": {"reason": "no name given"}}))
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            await add_key(session, provider="groq", secret="sk-test", label="", added_by_user_id=owner)
            rep = await session.get(User, REP)
            return await vc.run_voice_command(session, user=rep, text="do something vague")
        result = database.run(work)
        assert result["executed"] is False
        assert result["action_type"] == "unknown"
        assert result["reply"] == "no name given"


def test_run_voice_command_rejects_an_action_type_outside_the_tool_registry(monkeypatch):
    monkeypatch.setattr(vc, "_call_groq", fake_intent({"action_type": "delete_everything", "payload": {}}))
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            await add_key(session, provider="groq", secret="sk-test", label="", added_by_user_id=owner)
            rep = await session.get(User, REP)
            return await vc.run_voice_command(session, user=rep, text="delete everything")
        result = database.run(work)
        assert result["executed"] is False
        assert result["action_type"] == "unknown"


def test_run_voice_command_surfaces_a_voice_agent_error_as_a_spoken_reply(monkeypatch):
    monkeypatch.setattr(vc, "_call_groq", fake_intent({"action_type": "get_lead_summary", "payload": {"lead_id": "does-not-exist"}}))
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            await add_key(session, provider="groq", secret="sk-test", label="", added_by_user_id=owner)
            rep = await session.get(User, REP)
            return await vc.run_voice_command(session, user=rep, text="summarize this lead")
        result = database.run(work)
        assert result["executed"] is False
        assert result.get("error") is True
        assert "Lead not found" in result["reply"]


def test_run_voice_command_rejects_empty_text():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            rep = await session.get(User, REP)
            with pytest.raises(vc.VoiceCommandError, match="Say a command"):
                await vc.run_voice_command(session, user=rep, text="   ")
        database.run(work)


def test_run_voice_command_raises_when_no_groq_key_is_available():
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            rep = await session.get(User, REP)
            with pytest.raises(vc.VoiceCommandError):
                await vc.run_voice_command(session, user=rep, text="find johnson")
        database.run(work)


def test_run_voice_command_reports_key_failure_when_groq_returns_bad_json(monkeypatch):
    monkeypatch.setattr(vc, "_call_groq", lambda api_key, text: (_ for _ in ()).throw(vc.VoiceCommandError("Groq returned non-JSON output")))
    with temporary_database() as database:
        async def work(session):
            await seed_voice_people(session, people())
            await session.flush()
            key = await add_key(session, provider="groq", secret="sk-test", label="", added_by_user_id=owner)
            rep = await session.get(User, REP)
            with pytest.raises(vc.VoiceCommandError, match="non-JSON"):
                await vc.run_voice_command(session, user=rep, text="garbled audio")
            from forge_backend.models.key_pool_entities import ApiKeyUsageEvent
            events = (await session.scalars(__import__("sqlalchemy").select(ApiKeyUsageEvent).where(ApiKeyUsageEvent.key_id == key["id"]))).all()
            return [event.event_type for event in events]
        events = database.run(work)
        assert "failure" in events


# --------------------------------------------------------------------------
# Router
# --------------------------------------------------------------------------

def test_router_command_round_trip(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(vc, "_call_groq", fake_intent({"action_type": "add_note", "payload": {"contact_name": "Johnson", "text": "left a voicemail"}}))

    async def seed(session):
        session.add(a_lead(id="lead-c", external_id="E-c", owner_user_id=owner))
        await add_key(session, provider="groq", secret="sk-test", label="", added_by_user_id=owner)
        await session.commit()
    api.db.run(seed)

    response = api.client.post("/api/v1/voice-agent/command", json={"text": "note that I left johnson a voicemail"})
    assert response.status_code == 200
    body = response.json()
    assert body["executed"] is True
    assert body["action_type"] == "add_note"


def test_router_command_returns_503_when_groq_is_unavailable(api):  # noqa: F811
    response = api.client.post("/api/v1/voice-agent/command", json={"text": "find johnson"})
    assert response.status_code == 503


def test_router_command_rejects_empty_text(api):  # noqa: F811
    response = api.client.post("/api/v1/voice-agent/command", json={"text": ""})
    assert response.status_code == 422

def test_revoked_voice_permission_blocks_intent_provider_before_parsing(monkeypatch):
    """Targets 12/13 removed Permission/RolePermission tables; Retained Rule 6 still blocks
    deactivated users before invoking the intent provider."""
    from fastapi.testclient import TestClient
    from forge_backend.main import app
    from forge_backend.api.dependencies import db_session
    from forge_backend.core.security import issue_session_token
    from forge_backend.models import UserSession

    calls = []
    async def unexpected_groq(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("Deactivated user must not invoke intent provider")
    monkeypatch.setattr(vc, "_call_groq", unexpected_groq)

    with temporary_database() as database:
        database.seed_identity(User(id="deactivated-rep", username="deact", email="deact@example.test",
                                    display_name="Deactivated", role="rep", active=False))
        token, token_hash = issue_session_token()
        database.seed(UserSession(id="sess-deact", user_id="deactivated-rep", token_hash=token_hash))
        saved = dict(app.dependency_overrides)
        app.dependency_overrides[db_session] = database.dependency
        try:
            with TestClient(app) as client:
                response = client.post("/api/v1/voice-agent/command",
                                       headers={"Authorization": f"Bearer {token}"},
                                       json={"text": "find johnson"})
                assert response.status_code == 401
                assert calls == []
        finally:
            app.dependency_overrides.clear()
            app.dependency_overrides.update(saved)
