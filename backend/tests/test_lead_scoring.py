"""Phase 2 (lead scoring): the pure formula, persistence, and the
current-user-scoped routes."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from dbfixtures import temporary_database
from forge_backend.models import Lead, User
from forge_backend.services.lead_scoring import compute_lead_score, score_and_persist, top_scored_leads
from test_routes_against_database import ADMIN, REP, owner, api, people  # noqa: F401  (shared fixtures)

MOMENT = datetime(2026, 9, 21, 12, tzinfo=timezone.utc)


def base_lead(**overrides) -> Lead:
    defaults = dict(
        id="lead-1", external_id="E-1", company_name="Acme Co", contact_name="Jane Doe",
        status="new", revenue_text="", statements_json=[], statement_text="",
        quality_issues=[], duplicate_candidates=[], favorite=False,
        unsubscribed=False, do_not_engage=False, last_activity_at=None,
    )
    defaults.update(overrides)
    return Lead(**defaults)


# --------------------------------------------------------------------------
# Pure formula
# --------------------------------------------------------------------------

def test_unsubscribed_lead_scores_zero_and_is_excluded():
    result = compute_lead_score(base_lead(unsubscribed=True, revenue_text="$5,000,000"), moment=MOMENT)
    assert result.total == 0
    assert result.excluded_reason == "unsubscribed"


def test_do_not_engage_lead_scores_zero_and_is_excluded():
    result = compute_lead_score(base_lead(do_not_engage=True), moment=MOMENT)
    assert result.total == 0
    assert result.excluded_reason == "do_not_engage"


@pytest.mark.parametrize("status", ["ignore", "closed"])
def test_terminal_status_leads_score_zero(status):
    result = compute_lead_score(base_lead(status=status), moment=MOMENT)
    assert result.total == 0
    assert result.excluded_reason == f"status_{status}"


def test_higher_revenue_scores_higher():
    low = compute_lead_score(base_lead(revenue_text="$5,000"), moment=MOMENT)
    high = compute_lead_score(base_lead(revenue_text="$2,500,000"), moment=MOMENT)
    assert high.breakdown["revenue"] > low.breakdown["revenue"]
    assert high.total > low.total


def test_revenue_text_with_no_parseable_number_scores_zero_revenue_points():
    result = compute_lead_score(base_lead(revenue_text="unknown"), moment=MOMENT)
    assert result.breakdown["revenue"] == 0


def test_uploaded_statements_score_higher_than_free_text_statement():
    with_upload = compute_lead_score(base_lead(statements_json=[{"id": "doc-1"}]), moment=MOMENT)
    with_text_only = compute_lead_score(base_lead(statement_text="some notes"), moment=MOMENT)
    with_neither = compute_lead_score(base_lead(), moment=MOMENT)
    assert with_upload.breakdown["documentation"] > with_text_only.breakdown["documentation"] > with_neither.breakdown["documentation"]


def test_recent_activity_scores_higher_than_stale_activity():
    fresh = compute_lead_score(base_lead(last_activity_at=MOMENT - timedelta(hours=1)), moment=MOMENT)
    stale = compute_lead_score(base_lead(last_activity_at=MOMENT - timedelta(days=60)), moment=MOMENT)
    never = compute_lead_score(base_lead(last_activity_at=None), moment=MOMENT)
    assert fresh.breakdown["recency"] > stale.breakdown["recency"] == never.breakdown["recency"] == 0


def test_quality_issues_penalize_and_penalty_is_capped():
    one_issue = compute_lead_score(base_lead(quality_issues=["bad_phone"]), moment=MOMENT)
    many_issues = compute_lead_score(base_lead(quality_issues=["a", "b", "c", "d", "e", "f", "g"]), moment=MOMENT)
    assert one_issue.breakdown["quality_penalty"] == -3
    assert many_issues.breakdown["quality_penalty"] == -15  # capped, not -21


def test_duplicate_candidates_penalize():
    result = compute_lead_score(base_lead(duplicate_candidates=["lead-2"]), moment=MOMENT)
    assert result.breakdown["duplicate_penalty"] == -10


def test_favorite_boosts_score():
    plain = compute_lead_score(base_lead(revenue_text="$50,000"), moment=MOMENT)
    starred = compute_lead_score(base_lead(revenue_text="$50,000", favorite=True), moment=MOMENT)
    assert starred.total == plain.total + 5


def test_score_never_goes_negative_even_with_every_penalty_stacked():
    result = compute_lead_score(base_lead(
        quality_issues=["a", "b", "c", "d", "e"], duplicate_candidates=["x"],
    ), moment=MOMENT)
    assert result.total == 0


def test_score_never_exceeds_one_hundred():
    result = compute_lead_score(base_lead(
        revenue_text="$10,000,000", statements_json=[{"id": "1"}],
        last_activity_at=MOMENT, favorite=True,
    ), moment=MOMENT)
    assert result.total <= 100


# --------------------------------------------------------------------------
# Persistence
# --------------------------------------------------------------------------

def test_score_and_persist_creates_then_updates_thesame_row():
    with temporary_database() as database:
        async def work(session):
            lead = base_lead(revenue_text="$10,000")
            session.add(lead)
            await session.flush()
            first = await score_and_persist(session, lead, moment=MOMENT)
            first_total = first.total  # capture before mutating the same row in place
            first_lead_id = first.lead_id
            lead.favorite = True
            second = await score_and_persist(session, lead, moment=MOMENT)
            return first_total, second.total, first_lead_id == second.lead_id

        first_total, second_total, same_row = database.run(work)
        assert second_total == first_total + 5
        assert same_row


def test_top_scored_leads_orders_by_score_descending_and_respects_owner_scope():
    with temporary_database() as database:
        database.seed(*people())

        async def work(session):
            leads = [
                base_lead(id="lead-a", external_id="E-a", revenue_text="$1,000,000", owner_user_id=REP),
                base_lead(id="lead-b", external_id="E-b", revenue_text="$10,000", owner_user_id=REP),
                base_lead(id="lead-c", external_id="E-c", revenue_text="$2,000,000", owner_user_id=owner),
            ]
            for lead in leads:
                session.add(lead)
            await session.flush()
            for lead in leads:
                await score_and_persist(session, lead, moment=MOMENT)
            rep_view = await top_scored_leads(session, owner_user_id=REP, limit=10)
            owner_view = await top_scored_leads(session, owner_user_id=None, limit=10)
            return rep_view, owner_view

        rep_view, owner_view = database.run(work)
        assert [row["lead_id"] for row in rep_view] == ["lead-a", "lead-b"]
        assert [row["lead_id"] for row in owner_view] == ["lead-c", "lead-a", "lead-b"]


# --------------------------------------------------------------------------
# Router
# --------------------------------------------------------------------------

def test_router_computes_on_first_read_and_recalculates_on_demand(api):  # noqa: F811
    async def seed(session):
        session.add(base_lead(id="lead-x", external_id="E-x", owner_user_id=owner, revenue_text="$20,000"))
        await session.commit()
    api.db.run(seed)

    first = api.client.get("/api/v1/lead-scoring/lead-x")
    assert first.status_code == 200
    assert first.json()["total"] > 0

    async def mark_favorite(session):
        from sqlalchemy import select
        lead = await session.get(Lead, "lead-x")
        lead.favorite = True
        await session.commit()
    api.db.run(mark_favorite)

    recalculated = api.client.post("/api/v1/lead-scoring/lead-x/recalculate")
    assert recalculated.json()["total"] == first.json()["total"] + 5


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_router_rep_cannot_read_protected_owner_lead_score(api):  # noqa: F811
    """Retained Rule 8 / Target 20: shared by default (200), hidden when owner_leads_private is ON (404)."""
    from dbfixtures import TEST_ORGANIZATION
    from forge_backend.models import Organization

    async def seed(session):
        session.add(base_lead(id="lead-y", external_id="E-y", owner_user_id=owner))
        await session.commit()
    api.db.run(seed)

    assert api.client.get("/api/v1/lead-scoring/lead-y").status_code == 200

    async def protect(session):
        org = await session.get(Organization, TEST_ORGANIZATION)
        org.owner_leads_private = True
        await session.commit()
    api.db.run(protect)

    response = api.client.get("/api/v1/lead-scoring/lead-y")
    assert response.status_code == 404


def test_router_unknown_lead_returns_404(api):  # noqa: F811
    response = api.client.get("/api/v1/lead-scoring/does-not-exist")
    assert response.status_code == 404


def test_router_reading_an_already_scored_lead_returns_the_cached_row_not_a_recompute(api):  # noqa: F811
    async def seed(session):
        session.add(base_lead(id="lead-cached", external_id="E-cached", owner_user_id=owner, revenue_text="$10,000"))
        await session.commit()
    api.db.run(seed)

    first = api.client.get("/api/v1/lead-scoring/lead-cached").json()

    async def make_stale(session):
        from forge_backend.models import Lead as LeadModel
        lead = await session.get(LeadModel, "lead-cached")
        lead.revenue_text = "$5,000,000"  # would score higher if recomputed
        await session.commit()
    api.db.run(make_stale)

    second = api.client.get("/api/v1/lead-scoring/lead-cached").json()
    assert second["total"] == first["total"]  # cached, not silently recomputed on every GET


def test_router_top_returns_the_leaderboard_for_owner(api):  # noqa: F811
    async def seed(session):
        session.add(base_lead(id="lead-top", external_id="E-top", owner_user_id=owner, revenue_text="$1,000,000"))
        await session.commit()
    api.db.run(seed)
    api.client.get("/api/v1/lead-scoring/lead-top")  # computes and persists the score
    response = api.client.get("/api/v1/lead-scoring/top")
    assert response.status_code == 200
    assert [row["lead_id"] for row in response.json()] == ["lead-top"]


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_router_top_is_scoped_to_the_reps_own_leads(api):  # noqa: F811
    async def seed(session):
        mine = base_lead(id="lead-mine", external_id="E-mine", owner_user_id=REP, revenue_text="$1,000,000")
        theirs = base_lead(id="lead-theirs", external_id="E-theirs", owner_user_id=owner, revenue_text="$2,000,000")
        session.add_all([mine, theirs])
        await session.flush()
        # Both leads are scored up front (via the pure service function, not
        # the rep-scoped HTTP client) so the assertion actually proves the
        # router's scoping filter works, rather than "theirs" simply having
        # no score row to begin with.
        await score_and_persist(session, mine, moment=MOMENT)
        await score_and_persist(session, theirs, moment=MOMENT)
        await session.commit()
    api.db.run(seed)
    # Retained Rule 8 / Target 20: shared by default, then hidden when owner_leads_private is ON.
    from dbfixtures import TEST_ORGANIZATION
    from forge_backend.models import Organization
    shared = api.client.get("/api/v1/lead-scoring/top")
    assert [row["lead_id"] for row in shared.json()] == ["lead-theirs", "lead-mine"]

    async def protect(session):
        org = await session.get(Organization, TEST_ORGANIZATION)
        org.owner_leads_private = True
        await session.commit()
    api.db.run(protect)

    response = api.client.get("/api/v1/lead-scoring/top")
    assert [row["lead_id"] for row in response.json()] == ["lead-mine"]


# --------------------------------------------------------------------------
# Small defensive branches in the pure formula
# --------------------------------------------------------------------------

def test_revenue_text_that_fails_decimal_parsing_scores_zero_not_a_crash():
    # Survives the character filter (digits/dots/minus only) but is not
    # valid Decimal syntax — must degrade to 0 points, not raise.
    result = compute_lead_score(base_lead(revenue_text="1.2.3"), moment=MOMENT)
    assert result.breakdown["revenue"] == 0


def test_last_activity_in_the_future_clamps_to_zero_age_not_a_negative_bonus():
    future = compute_lead_score(base_lead(last_activity_at=MOMENT + timedelta(hours=1)), moment=MOMENT)
    now = compute_lead_score(base_lead(last_activity_at=MOMENT), moment=MOMENT)
    assert future.breakdown["recency"] == now.breakdown["recency"]
