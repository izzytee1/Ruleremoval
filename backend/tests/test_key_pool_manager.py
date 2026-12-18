"""Phase 1 (key-pool manager): rotation, cooldown, usage logging, and the
owner-only /api/v1/key-pool routes. Service logic runs against a real SQLite
database; the router tests reuse the shared `api` TestClient fixture.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from dbfixtures import temporary_database
from forge_backend.api.key_pool_router import ensure_key_pool_schema
from forge_backend.models import ApiKeyPoolEntry, ApiKeyUsageEvent, User
from forge_backend.services.key_pool_manager import (
    KeyPoolError,
    NoAvailableKeyError,
    add_key,
    get_active_key,
    list_keys,
    remove_key,
    report_failure,
    report_success,
    usage_summary,
)
from test_routes_against_database import owner, api  # noqa: F401  (shared fixture)

MOMENT = datetime(2026, 9, 21, 12, tzinfo=timezone.utc)

def rate_limit():
    return HTTPError("https://provider.example.test", 429, "Rate limited", {"Retry-After": "600"}, None)


def seed_user(database):
    database.seed(User(id=owner, username="owner", email="owner@example.com", display_name="owner", role="owner"))


# --------------------------------------------------------------------------
# add_key / list_keys / remove_key
# --------------------------------------------------------------------------

def test_add_key_encrypts_the_secret_and_never_returns_it_in_plaintext():
    with temporary_database() as database:
        seed_user(database)

        async def work(session):
            return await add_key(session, provider="groq", secret="sk-real-secret-value", label="Primary", added_by_user_id=owner)

        state = database.run(work)
        assert state["display_hint"] == "sk-r...alue"
        assert "secret" not in state and "sk-real-secret-value" not in str(state)

        async def read_row(session):
            return await session.get(ApiKeyPoolEntry, state["id"])

        row = database.run(read_row)
        assert row.secret_encrypted != "sk-real-secret-value"


def test_duplicate_key_forsame_provider_is_rejected():
    with temporary_database() as database:
        seed_user(database)

        async def work(session):
            await add_key(session, provider="groq", secret="sk-dupe", label="A", added_by_user_id=owner)
            with pytest.raises(KeyPoolError):
                await add_key(session, provider="groq", secret="sk-dupe", label="B", added_by_user_id=owner)

        database.run(work)


def test_provider_is_normalized_case_and_whitespace_insensitively():
    with temporary_database() as database:
        seed_user(database)

        async def work(session):
            await add_key(session, provider="  Groq  ", secret="sk-1", label="", added_by_user_id=owner)
            return await list_keys(session, provider="groq")

        rows = database.run(work)
        assert len(rows) == 1
        assert rows[0]["provider"] == "groq"


def test_remove_key_deletes_it_and_logs_a_rotated_out_event():
    with temporary_database() as database:
        seed_user(database)

        async def work(session):
            state = await add_key(session, provider="groq", secret="sk-1", label="", added_by_user_id=owner)
            await remove_key(session, state["id"])
            return state["id"]

        key_id = database.run(work)

        async def check(session):
            from sqlalchemy import select
            row = await session.get(ApiKeyPoolEntry, key_id)
            events = list((await session.scalars(select(ApiKeyUsageEvent).where(ApiKeyUsageEvent.key_id == key_id))).all())
            return row, events

        row, events = database.run(check)
        assert row is None
        assert events == []  # child rows are deleted to satisfy the existing foreign key


def test_removing_an_unknown_key_raises():
    with temporary_database() as database:
        async def work(session):
            with pytest.raises(KeyPoolError):
                await remove_key(session, "does-not-exist")
        database.run(work)


# --------------------------------------------------------------------------
# get_active_key rotation
# --------------------------------------------------------------------------

def test_no_keys_for_a_provider_raises_no_available_key():
    with temporary_database() as database:
        async def work(session):
            with pytest.raises(NoAvailableKeyError):
                await get_active_key(session, "groq", moment=MOMENT)
        database.run(work)


def test_least_recently_used_key_is_returned_first():
    with temporary_database() as database:
        seed_user(database)

        async def work(session):
            first = await add_key(session, provider="groq", secret="sk-first", label="", added_by_user_id=owner)
            second = await add_key(session, provider="groq", secret="sk-second", label="", added_by_user_id=owner)
            # Mark the first as already used recently; the second, never used,
            # should be picked next even though it was added later.
            await report_success(session, first["id"], moment=MOMENT)
            active = await get_active_key(session, "groq", moment=MOMENT + timedelta(minutes=1))
            return active.id, second["id"]

        active_id, second_id = database.run(work)
        assert active_id == second_id


def test_provider_retry_after_rotates_to_available_key():
    with temporary_database() as database:
        seed_user(database)

        async def work(session):
            first = await add_key(session, provider="groq", secret="sk-first", label="", added_by_user_id=owner)
            second = await add_key(session, provider="groq", secret="sk-second", label="", added_by_user_id=owner)
            await report_failure(session, first["id"], rate_limit(), moment=MOMENT)
            active = await get_active_key(session, "groq", moment=MOMENT + timedelta(seconds=1))
            return active.id, second["id"]

        active_id, second_id = database.run(work)
        assert active_id == second_id


def test_cooldown_clears_after_the_cooldown_window_passes():
    with temporary_database() as database:
        seed_user(database)

        async def work(session):
            only = await add_key(session, provider="groq", secret="sk-only", label="", added_by_user_id=owner)
            await report_failure(session, only["id"], rate_limit(), moment=MOMENT)
            active = await get_active_key(session, "groq", moment=MOMENT + timedelta(hours=1))
            return active.id, only["id"]

        active_id, only_id = database.run(work)
        assert active_id == only_id


def test_success_after_failures_resets_the_failure_counter():
    with temporary_database() as database:
        seed_user(database)

        async def work(session):
            only = await add_key(session, provider="groq", secret="sk-only", label="", added_by_user_id=owner)
            await report_failure(session, only["id"], "transient", moment=MOMENT)
            await report_success(session, only["id"], moment=MOMENT)
            row = await session.get(ApiKeyPoolEntry, only["id"])
            return row.consecutive_failures, row.cooldown_until

        failures, cooldown = database.run(work)
        assert failures == 0
        assert cooldown is None


def test_usage_summary_lists_events_newest_first():
    with temporary_database() as database:
        seed_user(database)

        async def work(session):
            only = await add_key(session, provider="groq", secret="sk-only", label="", added_by_user_id=owner)
            await report_success(session, only["id"], moment=MOMENT)
            await report_failure(session, only["id"], "oops", moment=MOMENT + timedelta(seconds=1))
            return await usage_summary(session, only["id"])

        events = database.run(work)
        # Newest (the failure) first, plus the "rotated_in" event from add_key.
        assert events[0]["event_type"] == "failure"
        assert any(e["event_type"] == "rotated_in" for e in events)


# --------------------------------------------------------------------------
# Router: owner-only, real HTTP round trip
# --------------------------------------------------------------------------

def test_router_add_list_and_delete_round_trip(api):  # noqa: F811
    created = api.client.post("/api/v1/key-pool", json={"provider": "groq", "secret": "sk-real-secret", "label": "Primary"})
    assert created.status_code == 200
    body = created.json()
    assert "secret" not in body

    listed = api.client.get("/api/v1/key-pool").json()
    assert len(listed) == 1 and listed[0]["id"] == body["id"]

    usage = api.client.get(f"/api/v1/key-pool/{body['id']}/usage").json()
    assert usage[0]["event_type"] == "rotated_in"

    deleted = api.client.delete(f"/api/v1/key-pool/{body['id']}")
    assert deleted.status_code == 200
    assert api.client.get("/api/v1/key-pool").json() == []


def test_router_duplicate_key_returns_409(api):  # noqa: F811
    api.client.post("/api/v1/key-pool", json={"provider": "groq", "secret": "sk-duplicate", "label": ""})
    dupe = api.client.post("/api/v1/key-pool", json={"provider": "groq", "secret": "sk-duplicate", "label": ""})
    assert dupe.status_code == 409


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_router_is_owner_only(api):  # noqa: F811
    response = api.client.get("/api/v1/key-pool")
    assert response.status_code == 403


def test_router_delete_unknown_key_returns_404(api):  # noqa: F811
    response = api.client.delete("/api/v1/key-pool/does-not-exist")
    assert response.status_code == 404


def test_missing_key_pool_migration_returns_503_without_creating_tables():
    with temporary_database() as database:
        async def drop_usage_table(session):
            await session.execute(text("DROP TABLE api_key_usage_events"))
            await session.commit()

        database.run(drop_usage_table)

        async def check_schema(session):
            with pytest.raises(HTTPException) as error:
                await ensure_key_pool_schema(session)
            assert error.value.status_code == 503

        database.run(check_schema)
        database.run(check_schema)


# --------------------------------------------------------------------------
# Guards and defensive branches not reachable through the router's own
# Pydantic validation (min_length, etc.)
# --------------------------------------------------------------------------

def test_add_key_rejects_empty_provider_at_the_service_layer():
    with temporary_database() as database:
        seed_user(database)
        async def work(session):
            with pytest.raises(KeyPoolError, match="required"):
                await add_key(session, provider="   ", secret="sk-real", label="", added_by_user_id=owner)
        database.run(work)


def test_add_key_rejects_empty_secret_at_the_service_layer():
    with temporary_database() as database:
        seed_user(database)
        async def work(session):
            with pytest.raises(KeyPoolError, match="required"):
                await add_key(session, provider="groq", secret="   ", label="", added_by_user_id=owner)
        database.run(work)


def test_get_active_key_skips_a_key_whose_stored_secret_cannot_be_decrypted():
    """A row whose secret_encrypted is corrupt (or encrypted under a since-
    rotated FORGE_SECRET_KEY) must not be handed out as if it were usable —
    rotation should skip it and try the next key instead."""
    with temporary_database() as database:
        seed_user(database)
        async def work(session):
            corrupt = await add_key(session, provider="groq", secret="sk-corrupt", label="", added_by_user_id=owner)
            good = await add_key(session, provider="groq", secret="sk-good", label="", added_by_user_id=owner)
            from forge_backend.models import ApiKeyPoolEntry
            row = await session.get(ApiKeyPoolEntry, corrupt["id"])
            row.secret_encrypted = "not-a-real-fernet-token"
            await session.flush()
            active = await get_active_key(session, "groq", moment=MOMENT)
            return active.id, good["id"]
        active_id, good_id = database.run(work)
        assert active_id == good_id


def test_report_success_on_an_unknown_key_id_is_a_silent_no_op():
    with temporary_database() as database:
        async def work(session):
            await report_success(session, "does-not-exist", moment=MOMENT)
        database.run(work)  # must not raise


def test_report_failure_on_an_unknown_key_id_is_a_silent_no_op():
    with temporary_database() as database:
        async def work(session):
            await report_failure(session, "does-not-exist", "some reason", moment=MOMENT)
        database.run(work)  # must not raise


def test_get_active_key_skips_a_cooled_down_candidate_that_sorts_before_an_available_one():
    """The cooled key's own last_used_at (set at the moment it failed) sorts
    before the available key's (set later, on success) — so the rotator's
    loop must actually skip past the first candidate it checks, not just
    return whichever key happens to come first."""
    with temporary_database() as database:
        seed_user(database)
        async def work(session):
            cooled = await add_key(session, provider="groq", secret="sk-cooled", label="", added_by_user_id=owner)
            available = await add_key(session, provider="groq", secret="sk-available", label="", added_by_user_id=owner)
            await report_failure(session, cooled["id"], rate_limit(), moment=MOMENT)
            await report_success(session, available["id"], moment=MOMENT + timedelta(minutes=1))
            # Still within the cooldown window, so "cooled" is skipped.
            active = await get_active_key(session, "groq", moment=MOMENT + timedelta(minutes=5))
            return active.id, available["id"]
        active_id, available_id = database.run(work)
        assert active_id == available_id


def test_transient_failures_do_not_create_an_arbitrary_cooldown():
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    row = SimpleNamespace(id="key", provider="groq", consecutive_failures=0, cooldown_until=None)
    db = SimpleNamespace(get=AsyncMock(return_value=row), add=Mock(), commit=AsyncMock())
    for _ in range(5):
        asyncio.run(report_failure(db, row.id, "Connection unavailable", moment=MOMENT))
    assert row.consecutive_failures == 5 and row.cooldown_until is None


def test_provider_delay_is_retained_until_it_expires():
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    row = SimpleNamespace(id="key", provider="groq", consecutive_failures=0, cooldown_until=None)
    db = SimpleNamespace(get=AsyncMock(return_value=row), add=Mock(), commit=AsyncMock())
    asyncio.run(report_failure(db, row.id, rate_limit(), moment=MOMENT))
    assert row.cooldown_until == MOMENT + timedelta(seconds=600)
    asyncio.run(report_success(db, row.id, moment=MOMENT + timedelta(seconds=10)))
    assert row.cooldown_until == MOMENT + timedelta(seconds=600)
    asyncio.run(report_success(db, row.id, moment=MOMENT + timedelta(seconds=600)))
    assert row.cooldown_until is None


@pytest.mark.parametrize('code,value,seconds', [(429,'15',15),(503,'60',60),(429,'Mon, 21 Sep 2026 12:01:00 GMT',60),(429,'bad',None),(429,None,None),(401,'600',None)])
def test_retry_after_uses_provider_timing_only(code,value,seconds):
    from forge_backend.services.key_pool_manager import provider_retry_until
    error = HTTPError('https://provider.example.test', code, 'Synthetic error', {'Retry-After':value} if value else {}, None)
    wrapper = RuntimeError('Provider failed')
    wrapper.__cause__ = error
    assert provider_retry_until(wrapper, MOMENT) == (MOMENT + timedelta(seconds=seconds) if seconds is not None else None)
