"""Phase 4 (auto-reply AI drafts): the regex guardrail, the low-stakes
heuristic, similarity retrieval, mode-change permissions, and the generate/
resolve flow with the real HTTP call to Groq monkeypatched out."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

from dbfixtures import temporary_database
from forge_backend.models import Lead, Organization, OrganizationMembership, User
from dbfixtures import TEST_ORGANIZATION
from forge_backend.models.ai_draft_entities import AUTONOMOUS, AUTO_LOW_STAKES, DRAFT_ONLY, AiDraft
from forge_backend.services import auto_reply_drafts as drafts
from forge_backend.services.key_pool_manager import add_key
from test_routes_against_database import ADMIN, REP, owner, api, people  # noqa: F401  (shared fixtures)

MOMENT = datetime(2026, 9, 21, 12, tzinfo=timezone.utc)


def seed_ai_people(database):
    for user in people():
        if user.role == "admin":
            user.role = "rep"
        database.seed_identity(user, permissions=("ai.drafts.use", "leads.read"))


def a_lead(**overrides) -> Lead:
    defaults = dict(id="lead-1", external_id="E-1", company_name="Acme Co", contact_name="Jane Doe", status="new", owner_user_id=REP)
    defaults.update(overrides)
    return Lead(**defaults)


# --------------------------------------------------------------------------
# strip_ai_tells
# --------------------------------------------------------------------------

def test_strip_ai_tells_removes_em_and_en_dashes():
    assert "—" not in drafts.strip_ai_tells("Sure thing—let's connect tomorrow")
    assert "–" not in drafts.strip_ai_tells("Sure thing–let's connect tomorrow")


@pytest.mark.parametrize("phrase", ["I hope this message finds you well", "In today's fast-paced world", "leverage", "delve into"])
def test_strip_ai_tells_removes_stock_phrases_case_insensitively(phrase):
    cleaned = drafts.strip_ai_tells(f"{phrase}, here's a quick update on your loan.")
    assert phrase.lower() not in cleaned.lower()


def test_strip_ai_tells_collapses_leftover_double_spaces():
    cleaned = drafts.strip_ai_tells("Hi there. In conclusion, let's talk tomorrow.")
    assert "  " not in cleaned


def test_strip_ai_tells_leaves_ordinary_text_untouched():
    plain = "Hey, got your message. Can you call me at 3pm?"
    assert drafts.strip_ai_tells(plain) == plain


# --------------------------------------------------------------------------
# is_low_stakes
# --------------------------------------------------------------------------

def test_short_plain_message_is_low_stakes():
    assert drafts.is_low_stakes("Sounds good, talk soon!") is True


def test_message_mentioning_a_contract_is_not_low_stakes():
    assert drafts.is_low_stakes("I can guarantee this contract terms won't change.") is False


def test_very_long_message_is_not_low_stakes_regardless_of_content():
    assert drafts.is_low_stakes("Sounds good. " * 40) is False


# --------------------------------------------------------------------------
# similarity / retrieval
# --------------------------------------------------------------------------

def test_retrieve_similar_examples_ranks_by_shared_wording():
    with temporary_database() as database:
        seed_ai_people(database)
        async def work(session):
            lead = a_lead()
            session.add(lead)
            await session.flush()
            close = AiDraft(lead_id=lead.id, requested_by_user_id=REP, channel="sms",
                             inbound_excerpt="can you call me about the loan rate", draft_body="Sure, calling now",
                             final_body="Sure, calling now", status="approved", resolved_at=MOMENT)
            far = AiDraft(lead_id=lead.id, requested_by_user_id=REP, channel="sms",
                          inbound_excerpt="what time does the office close", draft_body="5pm",
                          final_body="5pm", status="approved", resolved_at=MOMENT)
            session.add_all([close, far])
            await session.flush()
            return await drafts.retrieve_similar_examples(session, "sms", "can you call about the loan rate today", lead_id=lead.id, requested_by_user_id=REP)
        results = database.run(work)
        assert results[0].inbound_excerpt == "can you call me about the loan rate"


def test_retrieve_similar_examples_ignores_pending_and_rejected_drafts():
    with temporary_database() as database:
        seed_ai_people(database)
        async def work(session):
            lead = a_lead()
            session.add(lead)
            await session.flush()
            session.add(AiDraft(lead_id=lead.id, requested_by_user_id=REP, channel="sms",
                                 inbound_excerpt="call me about the loan", draft_body="ok", status="pending"))
            session.add(AiDraft(lead_id=lead.id, requested_by_user_id=REP, channel="sms",
                                 inbound_excerpt="call me about the loan", draft_body="ok", status="rejected", resolved_at=MOMENT))
            await session.flush()
            return await drafts.retrieve_similar_examples(session, "sms", "call me about the loan", lead_id=lead.id, requested_by_user_id=REP)
        assert database.run(work) == []


# --------------------------------------------------------------------------
# set_mode permissions
# --------------------------------------------------------------------------

def test_rep_can_change_their_own_mode():
    with temporary_database() as database:
        seed_ai_people(database)
        async def work(session):
            rep = await session.get(User, REP)
            row = await drafts.set_mode(session, rep, REP, AUTONOMOUS)
            assert row.mode == AUTONOMOUS
        database.run(work)


def test_rep_cannot_change_another_reps_mode():
    with temporary_database() as database:
        seed_ai_people(database)
        async def work(session):
            rep = await session.get(User, REP)
            with pytest.raises(drafts.DraftError, match="Change your own AI draft settings"):
                await drafts.set_mode(session, rep, ADMIN, DRAFT_ONLY)
        database.run(work)


def test_owner_cannot_change_a_reps_mode_without_switching_work_account():
    with temporary_database() as database:
        seed_ai_people(database)
        async def work(session):
            owner_user = await session.get(User, owner)
            with pytest.raises(drafts.DraftError, match="Change your own AI draft settings"):
                await drafts.set_mode(session, owner_user, REP, AUTO_LOW_STAKES)
        database.run(work)


def test_owner_can_raise_their_own_mode():
    with temporary_database() as database:
        seed_ai_people(database)
        async def work(session):
            owner_user = await session.get(User, owner)
            row = await drafts.set_mode(session, owner_user, owner, AUTONOMOUS)
            return row.mode
        assert database.run(work) == AUTONOMOUS


def test_invalid_mode_is_rejected():
    with temporary_database() as database:
        seed_ai_people(database)
        async def work(session):
            owner_user = await session.get(User, owner)
            with pytest.raises(drafts.DraftError, match="Invalid mode"):
                await drafts.set_mode(session, owner_user, owner, "godmode")
        database.run(work)


# --------------------------------------------------------------------------
# generate_draft / resolve_draft
# --------------------------------------------------------------------------

def test_generate_draft_cleans_the_model_output_and_records_recommendation(monkeypatch):
    monkeypatch.setattr(drafts, "_call_groq", lambda api_key, prompt, examples: "I hope this message finds you well—sure, let's talk tomorrow.")

    with temporary_database() as database:
        seed_ai_people(database)
        async def work(session):
            lead = a_lead()
            session.add(lead)
            await session.flush()
            await add_key(session, provider="groq", secret="sk-test-key", label="", added_by_user_id=owner)
            rep = await session.get(User, REP)
            return await drafts.generate_draft(session, lead=lead, channel="sms", inbound_text="you free tomorrow?", requested_by=rep, moment=MOMENT)
        draft = database.run(work)
        assert "hope this message finds you well" not in draft.draft_body.lower()
        assert "—" not in draft.draft_body
        assert draft.status == "pending"
        assert draft.recommended_action == "auto_send_eligible"


def test_generate_draft_recommends_approval_for_high_stakes_content(monkeypatch):
    monkeypatch.setattr(drafts, "_call_groq", lambda api_key, prompt, examples: "I can guarantee this contract works out.")

    with temporary_database() as database:
        seed_ai_people(database)
        async def work(session):
            lead = a_lead()
            session.add(lead)
            await session.flush()
            await add_key(session, provider="groq", secret="sk-test-key", label="", added_by_user_id=owner)
            rep = await session.get(User, REP)
            return await drafts.generate_draft(session, lead=lead, channel="sms", inbound_text="what's the deal?", requested_by=rep, moment=MOMENT)
        draft = database.run(work)
        assert draft.recommended_action == "needs_approval"


def test_generate_draft_with_no_key_configured_raises_provider_error():
    with temporary_database() as database:
        seed_ai_people(database)
        async def work(session):
            lead = a_lead()
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            with pytest.raises(drafts.ProviderError):
                await drafts.generate_draft(session, lead=lead, channel="sms", inbound_text="hi", requested_by=rep, moment=MOMENT)
        database.run(work)


def test_generate_draft_reports_key_failure_on_provider_error(monkeypatch):
    def boom(api_key, prompt, examples):
        raise drafts.ProviderError("rate limited")
    monkeypatch.setattr(drafts, "_call_groq", boom)

    with temporary_database() as database:
        seed_ai_people(database)
        async def work(session):
            lead = a_lead()
            session.add(lead)
            await session.flush()
            key = await add_key(session, provider="groq", secret="sk-test-key", label="", added_by_user_id=owner)
            rep = await session.get(User, REP)
            with pytest.raises(drafts.ProviderError):
                await drafts.generate_draft(session, lead=lead, channel="sms", inbound_text="hi", requested_by=rep, moment=MOMENT)
            from forge_backend.models import ApiKeyPoolEntry
            row = await session.get(ApiKeyPoolEntry, key["id"])
            return row.consecutive_failures
        assert database.run(work) == 1


def test_resolve_draft_approve_edit_reject_each_set_the_expected_status():
    with temporary_database() as database:
        seed_ai_people(database)
        async def work(session):
            lead = a_lead()
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            approved = AiDraft(lead_id=lead.id, requested_by_user_id=REP, channel="sms", draft_body="ok")
            edited = AiDraft(lead_id=lead.id, requested_by_user_id=REP, channel="sms", draft_body="ok")
            rejected = AiDraft(lead_id=lead.id, requested_by_user_id=REP, channel="sms", draft_body="ok")
            session.add_all([approved, edited, rejected])
            await session.flush()
            a = await drafts.resolve_draft(session, approved.id, actor=rep, action="approve", moment=MOMENT)
            e = await drafts.resolve_draft(session, edited.id, actor=rep, action="edit", edited_body="Changed text—better", moment=MOMENT)
            r = await drafts.resolve_draft(session, rejected.id, actor=rep, action="reject", moment=MOMENT)
            return a.status, a.final_body, e.status, e.final_body, r.status, r.final_body
        a_status, a_body, e_status, e_body, r_status, r_body = database.run(work)
        assert (a_status, a_body) == ("approved", "ok")
        assert e_status == "edited" and "—" not in e_body
        assert (r_status, r_body) == ("rejected", None)


def test_resolve_draft_twice_raises():
    with temporary_database() as database:
        seed_ai_people(database)
        async def work(session):
            lead = a_lead()
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            draft = AiDraft(lead_id=lead.id, requested_by_user_id=REP, channel="sms", draft_body="ok")
            session.add(draft)
            await session.flush()
            await drafts.resolve_draft(session, draft.id, actor=rep, action="approve", moment=MOMENT)
            with pytest.raises(drafts.DraftError, match="already resolved"):
                await drafts.resolve_draft(session, draft.id, actor=rep, action="approve", moment=MOMENT)
        database.run(work)


# --------------------------------------------------------------------------
# Router
# --------------------------------------------------------------------------

def test_router_generate_and_resolve_round_trip(api, monkeypatch):  # noqa: F811
    from forge_backend.api import ai_draft_router
    monkeypatch.setattr(drafts, "_call_groq", lambda api_key, prompt, examples: "Sounds good, talk soon!")

    async def seed(session):
        session.add(a_lead(id="lead-q", external_id="E-q", owner_user_id=owner))
        await add_key(session, provider="groq", secret="sk-router-test", label="", added_by_user_id=owner)
        await session.commit()
    api.db.run(seed)

    created = api.client.post("/api/v1/ai-drafts/generate", json={"lead_id": "lead-q", "channel": "sms", "inbound_text": "you around?"})
    assert created.status_code == 200
    draft_id = created.json()["id"]

    pending = api.client.get("/api/v1/ai-drafts/pending").json()
    assert any(item["id"] == draft_id for item in pending)

    resolved = api.client.post(f"/api/v1/ai-drafts/{draft_id}/resolve", json={"action": "approve"})
    assert resolved.status_code == 200
    assert resolved.json()["status"] == "approved"

    assert api.client.get("/api/v1/ai-drafts/pending").json() == []


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_router_rep_can_change_their_own_mode(api):  # noqa: F811
    response = api.client.put(f"/api/v1/ai-drafts/settings/{REP}", json={"mode": "autonomous"})
    assert response.status_code == 200
    assert response.json()["mode"] == "autonomous"


def test_router_read_my_mode(api):  # noqa: F811
    response = api.client.get("/api/v1/ai-drafts/settings/me")
    assert response.status_code == 200
    assert response.json() == {"user_id": owner, "mode": DRAFT_ONLY}


def test_router_owner_cannot_change_a_reps_mode_without_switching(api):  # noqa: F811
    response = api.client.put(f"/api/v1/ai-drafts/settings/{REP}", json={"mode": "auto_low_stakes"})
    assert response.status_code == 403


def test_router_generate_returns_503_when_provider_is_unavailable(api):  # noqa: F811
    async def seed(session):
        session.add(a_lead(id="lead-r", external_id="E-r", owner_user_id=owner))
        await session.commit()
    api.db.run(seed)
    response = api.client.post("/api/v1/ai-drafts/generate", json={"lead_id": "lead-r", "channel": "sms", "inbound_text": "hi"})
    assert response.status_code == 503


def test_router_resolve_unknown_draft_returns_404(api):  # noqa: F811
    response = api.client.post("/api/v1/ai-drafts/does-not-exist/resolve", json={"action": "approve"})
    assert response.status_code == 404


def test_router_resolve_already_resolved_draft_returns_409(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(drafts, "_call_groq", lambda api_key, prompt, examples: "sounds good")
    async def seed(session):
        session.add(a_lead(id="lead-s", external_id="E-s", owner_user_id=owner))
        from forge_backend.services.key_pool_manager import add_key as add_key_svc
        await add_key_svc(session, provider="groq", secret="sk-router-409", label="", added_by_user_id=owner)
        await session.commit()
    api.db.run(seed)
    created = api.client.post("/api/v1/ai-drafts/generate", json={"lead_id": "lead-s", "channel": "sms", "inbound_text": "hi"}).json()
    api.client.post(f"/api/v1/ai-drafts/{created['id']}/resolve", json={"action": "approve"})
    second = api.client.post(f"/api/v1/ai-drafts/{created['id']}/resolve", json={"action": "approve"})
    assert second.status_code == 409


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_router_list_pending_is_scoped_to_the_reps_own_leads(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(drafts, "_call_groq", lambda api_key, prompt, examples: "sounds good")
    async def seed(session):
        session.add_all([
            a_lead(id="lead-mine", external_id="E-mine", owner_user_id=REP),
            a_lead(id="lead-theirs", external_id="E-theirs", owner_user_id=owner),
        ])
        from forge_backend.services.key_pool_manager import add_key as add_key_svc
        await add_key_svc(session, provider="groq", secret="sk-scope-test", label="", added_by_user_id=owner)
        await session.commit()
    api.db.run(seed)
    api.client.post("/api/v1/ai-drafts/generate", json={"lead_id": "lead-mine", "channel": "sms", "inbound_text": "hi"})
    pending = api.client.get("/api/v1/ai-drafts/pending").json()
    assert [item["lead_id"] for item in pending] == ["lead-mine"]


# --------------------------------------------------------------------------
# _call_groq: the real HTTP body, urlopen monkeypatched (same pattern this
# codebase already uses for phone_engine._request_sync in test_strict_services.py)
# --------------------------------------------------------------------------

class _FakeHttpResponse:
    def __init__(self, body: bytes):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self.body


def test_call_groq_parses_a_real_success_response(monkeypatch):
    payload = {"choices": [{"message": {"content": "Sure, talk soon!"}}]}
    import json as json_module
    monkeypatch.setattr(drafts, "urlopen", lambda *a, **k: _FakeHttpResponse(json_module.dumps(payload).encode()))
    assert drafts._call_groq("sk-test", "you free?", []) == "Sure, talk soon!"


def test_call_groq_includes_examples_as_few_shot_messages(monkeypatch):
    captured = {}
    def fake_urlopen(request, timeout=None):
        import json as json_module
        captured["body"] = json_module.loads(request.data)
        return _FakeHttpResponse(json_module.dumps({"choices": [{"message": {"content": "ok"}}]}).encode())
    monkeypatch.setattr(drafts, "urlopen", fake_urlopen)
    example = AiDraft(lead_id="lead-1", requested_by_user_id=REP, channel="sms", inbound_excerpt="prior question", draft_body="prior answer", final_body="prior answer")
    drafts._call_groq("sk-test", "new question", [example])
    roles = [m["role"] for m in captured["body"]["messages"]]
    assert roles == ["system", "user", "assistant", "user"]


def test_call_groq_raises_provider_error_on_http_error(monkeypatch):
    from urllib.error import HTTPError
    def raise_http_error(*a, **k):
        raise HTTPError("https://api.groq.com", 429, "Too Many Requests", {}, None)
    monkeypatch.setattr(drafts, "urlopen", raise_http_error)
    with pytest.raises(drafts.ProviderError, match="429"):
        drafts._call_groq("sk-test", "hi", [])


def test_call_groq_raises_provider_error_on_connection_failure(monkeypatch):
    from urllib.error import URLError
    monkeypatch.setattr(drafts, "urlopen", lambda *a, **k: (_ for _ in ()).throw(URLError("down")))
    with pytest.raises(drafts.ProviderError, match="unavailable"):
        drafts._call_groq("sk-test", "hi", [])


def test_call_groq_raises_provider_error_on_malformed_response_shape(monkeypatch):
    import json as json_module
    monkeypatch.setattr(drafts, "urlopen", lambda *a, **k: _FakeHttpResponse(json_module.dumps({"unexpected": "shape"}).encode()))
    with pytest.raises(drafts.ProviderError, match="unexpected response shape"):
        drafts._call_groq("sk-test", "hi", [])


# --------------------------------------------------------------------------
# generate_draft / resolve_draft guards not reachable through the router's
# own Pydantic validation
# --------------------------------------------------------------------------

def test_generate_draft_rejects_an_invalid_channel_at_the_service_layer():
    with temporary_database() as database:
        seed_ai_people(database)
        async def work(session):
            lead = a_lead()
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            with pytest.raises(drafts.DraftError, match="sms or email"):
                await drafts.generate_draft(session, lead=lead, channel="carrier-pigeon", inbound_text="hi", requested_by=rep, moment=MOMENT)
        database.run(work)


def test_generate_draft_rejects_an_unsupported_provider():
    with temporary_database() as database:
        seed_ai_people(database)
        async def work(session):
            lead = a_lead()
            session.add(lead)
            await session.flush()
            await add_key(session, provider="ollama", secret="sk-test", label="", added_by_user_id=owner)
            rep = await session.get(User, REP)
            with pytest.raises(drafts.ProviderError, match="Unsupported provider"):
                await drafts.generate_draft(session, lead=lead, channel="sms", inbound_text="hi", requested_by=rep, provider="ollama", moment=MOMENT)
        database.run(work)


def test_resolve_draft_rejects_an_invalid_action_at_the_service_layer():
    with temporary_database() as database:
        seed_ai_people(database)
        async def work(session):
            lead = a_lead()
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            draft = AiDraft(lead_id=lead.id, requested_by_user_id=REP, channel="sms", draft_body="ok")
            session.add(draft)
            await session.flush()
            with pytest.raises(drafts.DraftError, match="Invalid action"):
                await drafts.resolve_draft(session, draft.id, actor=rep, action="delete", moment=MOMENT)
        database.run(work)


def test_resolve_draft_unknown_draft_id_raises():
    with temporary_database() as database:
        seed_ai_people(database)
        async def work(session):
            rep = await session.get(User, REP)
            with pytest.raises(drafts.DraftError, match="Draft not found"):
                await drafts.resolve_draft(session, "does-not-exist", actor=rep, action="approve", moment=MOMENT)
        database.run(work)


def test_resolve_draft_edit_with_empty_body_raises():
    with temporary_database() as database:
        seed_ai_people(database)
        async def work(session):
            lead = a_lead()
            session.add(lead)
            await session.flush()
            rep = await session.get(User, REP)
            draft = AiDraft(lead_id=lead.id, requested_by_user_id=REP, channel="sms", draft_body="ok")
            session.add(draft)
            await session.flush()
            with pytest.raises(drafts.DraftError, match="edited_body is required"):
                await drafts.resolve_draft(session, draft.id, actor=rep, action="edit", edited_body="   ", moment=MOMENT)
        database.run(work)


def test_get_or_create_settings_returns_thesame_row_on_a_second_call():
    with temporary_database() as database:
        seed_ai_people(database)
        async def work(session):
            first = await drafts.get_or_create_settings(session, REP)
            await session.commit()
            second = await drafts.get_or_create_settings(session, REP)
            return first.user_id, second.user_id, first is second or first.user_id == second.user_id
        first_id, second_id, same = database.run(work)
        assert first_id == second_id == REP


def test_similarity_is_zero_for_text_with_no_real_words():
    assert drafts._similarity("", "call me back") == 0.0
    assert drafts._similarity("...", "call me back") == 0.0


# --------------------------------------------------------------------------
# ai_draft_router's own _owned_lead guard and Pydantic validators
# --------------------------------------------------------------------------

def test_router_generate_for_an_unknown_lead_returns_404(api):  # noqa: F811
    response = api.client.post("/api/v1/ai-drafts/generate", json={"lead_id": "does-not-exist", "channel": "sms", "inbound_text": "hi"})
    assert response.status_code == 404


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_router_generate_for_a_private_owner_lead_returns_404(api):  # noqa: F811
    async def seed(session):
        (await session.get(Organization, TEST_ORGANIZATION)).owner_leads_private = True
        session.add(a_lead(id="lead-foreign", external_id="E-foreign", owner_user_id=owner))
        await session.commit()
    api.db.run(seed)
    response = api.client.post("/api/v1/ai-drafts/generate", json={"lead_id": "lead-foreign", "channel": "sms", "inbound_text": "hi"})
    assert response.status_code == 404


def test_router_invalid_mode_returns_422(api):  # noqa: F811
    response = api.client.put(f"/api/v1/ai-drafts/settings/{owner}", json={"mode": "godmode"})
    assert response.status_code == 422


def test_router_invalid_channel_returns_422(api):  # noqa: F811
    async def seed(session):
        session.add(a_lead(id="lead-badchannel", external_id="E-badchannel", owner_user_id=owner))
        await session.commit()
    api.db.run(seed)
    response = api.client.post("/api/v1/ai-drafts/generate", json={"lead_id": "lead-badchannel", "channel": "carrier-pigeon", "inbound_text": "hi"})
    assert response.status_code == 422


def test_router_invalid_resolve_action_returns_422(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(drafts, "_call_groq", lambda api_key, prompt, examples: "sounds good")
    async def seed(session):
        session.add(a_lead(id="lead-badaction", external_id="E-badaction", owner_user_id=owner))
        from forge_backend.services.key_pool_manager import add_key as add_key_svc
        await add_key_svc(session, provider="groq", secret="sk-badaction", label="", added_by_user_id=owner)
        await session.commit()
    api.db.run(seed)
    created = api.client.post("/api/v1/ai-drafts/generate", json={"lead_id": "lead-badaction", "channel": "sms", "inbound_text": "hi"}).json()
    response = api.client.post(f"/api/v1/ai-drafts/{created['id']}/resolve", json={"action": "delete"})
    assert response.status_code == 422


@pytest.mark.parametrize("revocation", ["inactive_user", "membership", "private_owner_lead"])
def test_ai_provider_is_not_called_after_access_revocation(revocation, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Provider must not be called without current access")
    monkeypatch.setattr(drafts, "_call_groq", forbidden)
    with temporary_database() as database:
        seed_ai_people(database)
        async def work(session):
            lead = a_lead()
            session.add(lead)
            await session.flush()
            await add_key(session, provider="groq", secret="sk-test-key", label="", added_by_user_id=owner)
            rep = await session.get(User, REP)
            # The in-memory identity is intentionally stale.
            rep._forge_permissions = {"ai.drafts.use", "leads.read"}
            member = await session.get(OrganizationMembership, (TEST_ORGANIZATION, REP))
            if revocation == "inactive_user":
                rep.active = False
            elif revocation == "membership":
                member.active = False
            else:
                (await session.get(Organization, TEST_ORGANIZATION)).owner_leads_private = True
                lead.owner_user_id = owner
            await session.commit()
            with pytest.raises(HTTPException) as exc:
                await drafts.generate_draft(session, lead=lead, channel="sms", inbound_text="hi", requested_by=rep)
            assert exc.value.status_code == (404 if revocation == "private_owner_lead" else 403)
        database.run(work)


def test_owner_cannot_approve_revoked_requester_draft_but_can_reject():
    with temporary_database() as database:
        seed_ai_people(database)
        async def work(session):
            lead = a_lead()
            session.add(lead)
            await session.flush()
            draft = AiDraft(lead_id=lead.id, requested_by_user_id=REP, channel="sms", draft_body="ok")
            session.add(draft)
            await session.flush()
            member = await session.get(OrganizationMembership, (TEST_ORGANIZATION, REP))
            member.active = False
            await session.commit()
            owner_user = await session.get(User, owner)
            with pytest.raises(HTTPException) as exc:
                await drafts.resolve_draft(session, draft.id, actor=owner_user, action="approve")
            assert exc.value.status_code == 403
            assert draft.status == "pending"
            row = await drafts.resolve_draft(session, draft.id, actor=owner_user, action="reject")
            assert row.status == "rejected"
        database.run(work)


def test_inactive_member_cannot_change_their_own_ai_mode():
    with temporary_database() as database:
        seed_ai_people(database)
        async def work(session):
            member = await session.get(OrganizationMembership, (TEST_ORGANIZATION, REP))
            member.active = False
            await session.commit()
            rep = await session.get(User, REP)
            with pytest.raises(HTTPException) as exc:
                await drafts.set_mode(session, rep, REP, AUTO_LOW_STAKES)
            assert exc.value.status_code == 403
        database.run(work)
