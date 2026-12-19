"""Private campaign dispatch, API state changes, concurrency, and crash recovery."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import update

from dbfixtures import TEST_ORGANIZATION, temporary_database
from forge_backend.api.dependencies import current_user
from forge_backend.core.crypto import encrypt_secret
from forge_backend.core.database import db_session
from forge_backend.models import Lead, LeadContactIdentity, Mailbox, OrganizationMembership, User
from forge_backend.services import private_campaigns, private_schedule_store
from forge_backend.services.email_transport import EmailRejected, EmailTransportError
from forge_backend.services.private_campaigns import _dispatch_one, scheduled_view
from test_grok_private_schedule_capacity import FakeIMAP


def _user():
    return User(id="rep-private", username="rep-private", email="rep-private@example.test",
                display_name="Private Rep", role="rep", active=True, password_hash="synthetic")


def _mailbox():
    return Mailbox(
        id="mailbox-private", owner_user_id="rep-private", email_address="rep-private@example.test",
        display_name="Private", enabled=True, private_schedule_enabled=True,
        password_encrypted=encrypt_secret("synthetic-password"),
        imap_host="imap.example.test", imap_port=993, imap_use_ssl=True,
        smtp_host="smtp.example.test", smtp_port=587, smtp_use_tls=True,
        login_username="rep-private@example.test", send_only=False,
    )


def _lead():
    return Lead(id="lead-private", external_id="lead-private", company_name="Synthetic Co",
                contact_name="Pat", owner_user_id="rep-private")


def _identity():
    return LeadContactIdentity(id="id-private", lead_id="lead-private", kind="email",
                               normalized_value="pat@example.test", display_value="pat@example.test",
                               is_primary=True)


async def _enable_personal(session):
    await session.execute(update(OrganizationMembership).where(
        OrganizationMembership.user_id == "rep-private",
        OrganizationMembership.organization_id == TEST_ORGANIZATION,
    ).values(personal_email_allowed=True))
    await session.commit()


def _seed(database):
    database.seed_identity(_user())
    database.run(_enable_personal)
    database.seed(_mailbox(), _lead(), _identity())


def _install_provider(monkeypatch, store_box):
    from contextlib import contextmanager

    @contextmanager
    def provider(*_args):
        try:
            yield store_box
        except (OSError, ValueError):
            raise HTTPException(502, "Private schedule provider operation could not be confirmed") from None

    monkeypatch.setattr(private_schedule_store, "_provider", provider)
    monkeypatch.setattr(private_schedule_store, "decrypt_secret", lambda _value: "synthetic-password")
    monkeypatch.setattr(private_campaigns, "decrypt_secret", lambda _value: "synthetic-password")


def _job_payload(due=None):
    when = due or (datetime.now(timezone.utc) - timedelta(seconds=5))
    return {
        "state": "scheduled",
        "subject": "Synthetic subject",
        "body": "Synthetic body",
        "interval_seconds": 0,
        "groups": [{"lead_id": "lead-private", "addresses": ["pat@example.test"],
                    "due": when.isoformat(), "status": "pending"}],
    }


def test_private_dispatch_records_accepted_and_does_not_resend(monkeypatch):
    sends = []

    def accepted(**_kwargs):
        sends.append("sent")

    monkeypatch.setattr(private_campaigns, "send_email", accepted)
    monkeypatch.setattr(private_campaigns, "append_private_sent", lambda *_args, **_kwargs: True)
    provider = FakeIMAP()
    _install_provider(monkeypatch, provider)
    with temporary_database() as database:
        _seed(database)

        async def scenario(session):
            user = await session.get(User, "rep-private")
            user._forge_organization_id = TEST_ORGANIZATION
            mailbox = await session.get(Mailbox, "mailbox-private")
            job_id = str(uuid4())
            await private_campaigns.save_private_schedule(session, mailbox, user, job_id, _job_payload(), expected_revision=None)
            await session.commit()
            mailbox = await session.get(Mailbox, "mailbox-private")
            user = await session.get(User, "rep-private")
            user._forge_organization_id = TEST_ORGANIZATION
            await _dispatch_one(session, user, mailbox)
            await session.commit()
            stored = private_schedule_store._read(mailbox, "synthetic-password", TEST_ORGANIZATION, job_id)
            assert stored["payload"]["groups"][0]["status"] == "accepted"
            assert stored["payload"]["state"] == "complete"
            await _dispatch_one(session, user, mailbox)
            assert sends == ["sent"]

        database.run(scenario)


def test_private_dispatch_quarantines_unknown_smtp_outcome(monkeypatch):
    def lost(**_kwargs):
        raise EmailTransportError("connection lost after submission")

    monkeypatch.setattr(private_campaigns, "send_email", lost)
    monkeypatch.setattr(private_campaigns, "append_private_sent", lambda *_args, **_kwargs: True)
    provider = FakeIMAP()
    _install_provider(monkeypatch, provider)
    with temporary_database() as database:
        _seed(database)

        async def scenario(session):
            user = await session.get(User, "rep-private")
            user._forge_organization_id = TEST_ORGANIZATION
            mailbox = await session.get(Mailbox, "mailbox-private")
            job_id = str(uuid4())
            await private_campaigns.save_private_schedule(session, mailbox, user, job_id, _job_payload(), expected_revision=None)
            await session.commit()
            mailbox = await session.get(Mailbox, "mailbox-private")
            user = await session.get(User, "rep-private")
            user._forge_organization_id = TEST_ORGANIZATION
            await _dispatch_one(session, user, mailbox)
            await session.commit()
            stored = private_schedule_store._read(mailbox, "synthetic-password", TEST_ORGANIZATION, job_id)
            assert stored["payload"]["groups"][0]["status"] == "uncertain"
            await _dispatch_one(session, user, mailbox)
            again = private_schedule_store._read(mailbox, "synthetic-password", TEST_ORGANIZATION, job_id)
            assert again["revision"] == stored["revision"]
            assert again["payload"]["groups"][0]["status"] == "uncertain"

        database.run(scenario)


def test_private_dispatch_records_definitive_smtp_rejection(monkeypatch):
    def rejected(**_kwargs):
        raise EmailRejected("mailbox refused")

    monkeypatch.setattr(private_campaigns, "send_email", rejected)
    provider = FakeIMAP()
    _install_provider(monkeypatch, provider)
    with temporary_database() as database:
        _seed(database)

        async def scenario(session):
            user = await session.get(User, "rep-private")
            user._forge_organization_id = TEST_ORGANIZATION
            mailbox = await session.get(Mailbox, "mailbox-private")
            job_id = str(uuid4())
            await private_campaigns.save_private_schedule(session, mailbox, user, job_id, _job_payload(), expected_revision=None)
            await session.commit()
            mailbox = await session.get(Mailbox, "mailbox-private")
            user = await session.get(User, "rep-private")
            user._forge_organization_id = TEST_ORGANIZATION
            await _dispatch_one(session, user, mailbox)
            stored = private_schedule_store._read(mailbox, "synthetic-password", TEST_ORGANIZATION, job_id)
            assert stored["payload"]["groups"][0]["status"] == "failed"

        database.run(scenario)


def test_crash_after_claim_does_not_replay_the_same_group(monkeypatch):
    sends = []

    def accepted(**_kwargs):
        sends.append("sent")

    monkeypatch.setattr(private_campaigns, "send_email", accepted)
    provider = FakeIMAP()
    _install_provider(monkeypatch, provider)
    with temporary_database() as database:
        _seed(database)

        async def scenario(session):
            user = await session.get(User, "rep-private")
            user._forge_organization_id = TEST_ORGANIZATION
            mailbox = await session.get(Mailbox, "mailbox-private")
            job_id = str(uuid4())
            record = await private_campaigns.save_private_schedule(session, mailbox, user, job_id, _job_payload(), expected_revision=None)
            claimed = private_campaigns._change_group(record["payload"], 0, "attempted")
            await private_campaigns.save_private_schedule(session, mailbox, user, job_id, claimed, expected_revision=record["revision"])
            await session.commit()
            mailbox = await session.get(Mailbox, "mailbox-private")
            user = await session.get(User, "rep-private")
            user._forge_organization_id = TEST_ORGANIZATION
            await _dispatch_one(session, user, mailbox)
            stored = private_schedule_store._read(mailbox, "synthetic-password", TEST_ORGANIZATION, job_id)
            assert stored["payload"]["groups"][0]["status"] == "attempted"
            assert sends == []

        database.run(scenario)


def test_concurrent_dispatch_sends_a_due_group_once(monkeypatch):
    sends = []

    def accepted(**_kwargs):
        sends.append("sent")

    monkeypatch.setattr(private_campaigns, "send_email", accepted)
    monkeypatch.setattr(private_campaigns, "append_private_sent", lambda *_args, **_kwargs: True)
    provider = FakeIMAP()
    _install_provider(monkeypatch, provider)
    with temporary_database() as database:
        _seed(database)
        job_id = str(uuid4())

        async def schedule(session):
            user = await session.get(User, "rep-private")
            user._forge_organization_id = TEST_ORGANIZATION
            mailbox = await session.get(Mailbox, "mailbox-private")
            await private_campaigns.save_private_schedule(session, mailbox, user, job_id, _job_payload(), expected_revision=None)
            await session.commit()

        database.run(schedule)

        async def one():
            session_factory = database.dependency()
            session = await session_factory.__anext__()
            try:
                user = await session.get(User, "rep-private")
                user._forge_organization_id = TEST_ORGANIZATION
                mailbox = await private_campaigns.locked_private_mailbox(session, user, "mailbox-private")
                await _dispatch_one(session, user, mailbox)
                await session.commit()
            finally:
                await session.close()

        async def both():
            await asyncio.gather(one(), one())

        asyncio.run(both())

        async def read(session):
            mailbox = await session.get(Mailbox, "mailbox-private")
            return private_schedule_store._read(mailbox, "synthetic-password", TEST_ORGANIZATION, job_id)

        stored = database.run(read)
        assert stored["payload"]["groups"][0]["status"] in {"accepted", "attempted"}
        assert len(sends) <= 1


def test_revision_conflict_prevents_a_second_claim(monkeypatch):
    provider = FakeIMAP()
    _install_provider(monkeypatch, provider)
    with temporary_database() as database:
        _seed(database)

        async def scenario(session):
            user = await session.get(User, "rep-private")
            user._forge_organization_id = TEST_ORGANIZATION
            mailbox = await session.get(Mailbox, "mailbox-private")
            job_id = str(uuid4())
            record = await private_campaigns.save_private_schedule(session, mailbox, user, job_id, _job_payload(), expected_revision=None)
            claimed = private_campaigns._change_group(record["payload"], 0, "attempted")
            await private_campaigns.save_private_schedule(session, mailbox, user, job_id, claimed, expected_revision=record["revision"])
            with pytest.raises(HTTPException) as exc:
                await private_campaigns.save_private_schedule(session, mailbox, user, job_id, claimed, expected_revision=record["revision"])
            assert exc.value.status_code == 409

        database.run(scenario)


def test_private_schedule_api_pause_resume_stop_and_errors(monkeypatch):
    provider = FakeIMAP()
    _install_provider(monkeypatch, provider)
    with temporary_database() as database:
        _seed(database)
        from forge_backend.main import app

        async def actor():
            user = User(id="rep-private", username="rep-private", email="rep-private@example.test",
                        display_name="Private Rep", role="rep", active=True)
            user._forge_organization_id = TEST_ORGANIZATION
            return user

        app.dependency_overrides[current_user] = actor
        app.dependency_overrides[db_session] = database.dependency
        try:
            with TestClient(app) as client:
                created = client.post("/api/v1/mailboxes/mailbox-private/private-schedules", json={
                    "request_id": str(uuid4()),
                    "groups": [{"lead_id": "lead-private", "addresses": ["pat@example.test"]}],
                    "subject": "Synthetic subject",
                    "body": "Synthetic body",
                    "start_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
                    "interval_seconds": 0,
                })
                assert created.status_code == 200, created.text
                job_id = created.json()["id"]
                assert created.json()["state"] == "scheduled"
                paused = client.post(f"/api/v1/mailboxes/mailbox-private/private-schedules/{job_id}/state", json={"action": "pause"})
                assert paused.status_code == 200 and paused.json()["state"] == "paused"
                resumed = client.post(f"/api/v1/mailboxes/mailbox-private/private-schedules/{job_id}/state", json={"action": "resume"})
                assert resumed.status_code == 200 and resumed.json()["state"] == "scheduled"
                stopped = client.post(f"/api/v1/mailboxes/mailbox-private/private-schedules/{job_id}/state", json={"action": "stop"})
                assert stopped.status_code == 200 and stopped.json()["state"] == "cancelled"
                again = client.post(f"/api/v1/mailboxes/mailbox-private/private-schedules/{job_id}/state", json={"action": "resume"})
                assert again.status_code == 409
                missing = client.post("/api/v1/mailboxes/mailbox-private/private-schedules/00000000-0000-4000-8000-000000000099/state", json={"action": "pause"})
                assert missing.status_code == 404
                listed = client.get("/api/v1/mailboxes/mailbox-private/private-schedules")
                assert listed.status_code == 200
                assert listed.json()[0]["state"] == "cancelled"
                accounts = client.get("/api/v1/mailboxes/private-schedules/accounts")
                assert accounts.status_code == 200
                assert accounts.json()[0]["id"] == "mailbox-private"
        finally:
            app.dependency_overrides.clear()


def test_scheduled_view_counts_truthful_group_outcomes():
    view = scheduled_view({
        "id": "job",
        "payload": {"state": "complete", "groups": [
            {"status": "accepted", "due": "2030-01-01T00:00:00+00:00"},
            {"status": "uncertain", "due": "2030-01-01T00:00:00+00:00"},
            {"status": "failed", "due": "2030-01-01T00:00:00+00:00"},
        ]},
    })
    assert view["accepted"] == 1 and view["uncertain"] == 1 and view["failed"] == 1
    assert view["groups"] == 3


def test_private_campaign_cycle_filters_members_and_isolates_mailbox_failures(monkeypatch):
    """Only active consenting members' eligible private mailboxes are dispatched."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    visits = []
    with temporary_database() as database:
        _seed(database)

        def member(user_id, active=True):
            return User(id=user_id, username=user_id, email=f"{user_id}@example.test",
                        display_name=user_id, role="rep", active=active, password_hash="synthetic")

        for user_id in ("rep-second", "rep-no-consent", "rep-inactive", "rep-revoked"):
            database.seed_identity(member(user_id, active=user_id != "rep-inactive"))

        async def configure(session):
            for user_id in ("rep-second", "rep-inactive", "rep-revoked"):
                membership = await session.get(OrganizationMembership, (TEST_ORGANIZATION, user_id))
                membership.personal_email_allowed = True
                if user_id == "rep-revoked":
                    membership.active = False
            await session.commit()

        database.run(configure)

        def mailbox(mailbox_id, owner, **changes):
            row = _mailbox()
            row.id = mailbox_id
            row.owner_user_id = owner
            row.email_address = f"{mailbox_id}@example.test"
            for key, value in changes.items():
                setattr(row, key, value)
            return row

        database.seed(
            mailbox("second-ready", "rep-second"),
            mailbox("second-failing", "rep-second"),
            mailbox("no-consent", "rep-no-consent"),
            mailbox("inactive-user", "rep-inactive"),
            mailbox("revoked-membership", "rep-revoked"),
            mailbox("disabled", "rep-second", enabled=False),
            mailbox("not-scheduled", "rep-second", private_schedule_enabled=False),
            mailbox("send-only", "rep-second", send_only=True),
            mailbox("insecure-imap", "rep-second", imap_use_ssl=False),
            mailbox("insecure-smtp", "rep-second", smtp_use_tls=False),
            mailbox("no-imap", "rep-second", imap_host=""),
            mailbox("no-smtp", "rep-second", smtp_host=""),
            mailbox("company-mailbox", "rep-second", email_address="rep@scottdaleinvestments.com"),
        )
        engine = database._new_engine()
        monkeypatch.setattr(private_campaigns, "get_session_factory",
                            lambda: async_sessionmaker(engine, expire_on_commit=False))

        async def dispatch(session, actor, selected):
            assert session.info["organization_id"] == TEST_ORGANIZATION
            assert session.info["user_id"] == actor.id == selected.owner_user_id
            visits.append((actor.id, selected.id))
            selected.private_schedule_enabled = False
            if selected.id == "second-failing":
                await session.flush()
                raise HTTPException(502, "Synthetic provider failure")

        monkeypatch.setattr(private_campaigns, "_dispatch_one", dispatch)

        async def cycle():
            try:
                await private_campaigns.run_private_campaign_cycle(TEST_ORGANIZATION)
            finally:
                await engine.dispose()

        asyncio.run(cycle())
        assert sorted(visits) == [
            ("rep-private", "mailbox-private"),
            ("rep-second", "second-failing"),
            ("rep-second", "second-ready"),
        ]

        async def verify(session):
            for mailbox_id in ("mailbox-private", "second-ready"):
                assert not (await session.get(Mailbox, mailbox_id)).private_schedule_enabled
            # The failing mailbox rolls back independently; other units commit.
            assert (await session.get(Mailbox, "second-failing")).private_schedule_enabled
            assert (await session.get(Mailbox, "no-consent")).private_schedule_enabled

        database.run(verify)
