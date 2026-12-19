"""Targeted tests for continuous email sync resilience, automatic startup/shutdown, and headless launcher."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dbfixtures import temporary_database
from forge_backend import main
from forge_backend.core.config import settings
from forge_backend.core.crypto import encrypt_secret
from forge_backend.models import Mailbox, User
from forge_backend.services import inbound_sync

REPO_ROOT = Path(__file__).resolve().parents[2]


def _seed_user(database):
    database.seed(
        User(
            id="rep-1",
            username="rep1",
            email="rep1@scottdaleinvestments.com",
            display_name="Rep One",
            role="rep",
            active=True,
        )
    )


def test_sync_inbound_email_isolates_unexpected_errors_and_recovers(monkeypatch):
    state = {"fail_first": True}

    async def flaky_sync(_db, mailbox, _password, **_kwargs):
        if mailbox.id == "mb-a" and state["fail_first"]:
            raise RuntimeError("simulated transient db/driver failure with secret-details")
        return {"folders_synced": 1, "messages_imported": 0}

    monkeypatch.setattr(inbound_sync, "sync_mailbox", flaky_sync)

    with temporary_database() as database:
        _seed_user(database)
        database.seed(
            Mailbox(
                id="mb-a",
                owner_user_id="rep-1",
                email_address="a@scottdaleinvestments.com",
                display_name="A",
                imap_host="imap.example.com",
                password_encrypted=encrypt_secret("pw-a"),
            ),
            Mailbox(
                id="mb-b",
                owner_user_id="rep-1",
                email_address="b@scottdaleinvestments.com",
                display_name="B",
                imap_host="imap.example.com",
                password_encrypted=encrypt_secret("pw-b"),
            ),
        )

        async def tick(session):
            res = await inbound_sync.sync_inbound_email(session)
            await session.commit()
            return res

        first = database.run(tick)
        assert first["mailboxes_synced"] == 1
        assert first["mailboxes_failed"] == 1
        mb_a = database.run(lambda s: s.get(Mailbox, "mb-a"))
        assert mb_a.sync_state == "error"
        assert mb_a.last_sync_error == "Unexpected mailbox sync error"
        assert "secret-details" not in (mb_a.last_sync_error or "")

        # Subsequent tick recovers cleanly and clears the error state.
        state["fail_first"] = False
        second = database.run(tick)
        assert second["mailboxes_synced"] == 2
        assert second["mailboxes_failed"] == 0
        mb_a_recovered = database.run(lambda s: s.get(Mailbox, "mb-a"))
        assert mb_a_recovered.sync_state == "ok"
        assert mb_a_recovered.last_sync_error is None


def test_sync_inbound_email_times_out_hung_mailbox_without_blocking_others(monkeypatch):
    async def slow_sync(_db, mailbox, _password, **_kwargs):
        if mailbox.id == "mb-slow":
            await asyncio.sleep(5)
        return {"folders_synced": 1, "messages_imported": 0}

    monkeypatch.setattr(inbound_sync, "sync_mailbox", slow_sync)
    monkeypatch.setattr(inbound_sync, "MAIL_SYNC_TIMEOUT_SECONDS", 0.05)

    with temporary_database() as database:
        _seed_user(database)
        database.seed(
            Mailbox(
                id="mb-slow",
                owner_user_id="rep-1",
                email_address="slow@scottdaleinvestments.com",
                display_name="Slow",
                imap_host="imap.example.com",
                password_encrypted=encrypt_secret("pw"),
            ),
            Mailbox(
                id="mb-fast",
                owner_user_id="rep-1",
                email_address="fast@scottdaleinvestments.com",
                display_name="Fast",
                imap_host="imap.example.com",
                password_encrypted=encrypt_secret("pw"),
            ),
        )

        async def tick(session):
            res = await inbound_sync.sync_inbound_email(session)
            await session.commit()
            return res

        result = database.run(tick)
        assert result["mailboxes_synced"] == 1
        assert result["mailboxes_failed"] == 1
        slow_mb = database.run(lambda s: s.get(Mailbox, "mb-slow"))
        assert slow_mb.sync_state == "error"
        assert slow_mb.last_sync_error == "Mailbox sync timed out"


def test_sync_inbound_email_timeout_rolls_back_partial_mailbox_writes(monkeypatch):
    from forge_backend.models import MailFolder

    async def hanging_sync(db, mailbox, _password, **_kwargs):
        if mailbox.id == "mb-slow":
            db.add(MailFolder(id="partial-folder", mailbox_id=mailbox.id, remote_name="INBOX", display_name="INBOX"))
            await db.flush()
            await asyncio.sleep(5)
        return {"folders_synced": 1, "messages_imported": 0}

    monkeypatch.setattr(inbound_sync, "sync_mailbox", hanging_sync)
    monkeypatch.setattr(inbound_sync, "MAIL_SYNC_TIMEOUT_SECONDS", 0.05)

    with temporary_database() as database:
        _seed_user(database)
        database.seed(
            Mailbox(
                id="mb-slow",
                owner_user_id="rep-1",
                email_address="slow@scottdaleinvestments.com",
                display_name="Slow",
                imap_host="imap.example.com",
                password_encrypted=encrypt_secret("pw"),
            ),
            Mailbox(
                id="mb-fast",
                owner_user_id="rep-1",
                email_address="fast@scottdaleinvestments.com",
                display_name="Fast",
                imap_host="imap.example.com",
                password_encrypted=encrypt_secret("pw"),
            ),
        )

        async def tick(session):
            res = await inbound_sync.sync_inbound_email(session)
            await session.commit()
            return res

        result = database.run(tick)
        assert result["mailboxes_synced"] == 1
        assert result["mailboxes_failed"] == 1
        assert database.run(lambda s: s.get(MailFolder, "partial-folder")) is None


def test_sync_inbound_email_skips_overlapping_mailbox_sync(monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def blocking_sync(_db, mailbox, _password, **_kwargs):
        calls.append(mailbox.id)
        entered.set()
        await release.wait()
        return {"folders_synced": 1, "messages_imported": 0}

    monkeypatch.setattr(inbound_sync, "sync_mailbox", blocking_sync)

    with temporary_database() as database:
        _seed_user(database)
        database.seed(
            Mailbox(
                id="mb-overlap",
                owner_user_id="rep-1",
                email_address="overlap@scottdaleinvestments.com",
                display_name="Overlap",
                imap_host="imap.example.com",
                password_encrypted=encrypt_secret("pw"),
            )
        )

        from sqlalchemy.ext.asyncio import async_sessionmaker
        from dbfixtures import TEST_ORGANIZATION
        from forge_backend.core.database import set_request_context

        async def scenario(s1):
            factory = async_sessionmaker(s1.bind, expire_on_commit=False)
            async with factory() as s2:
                await set_request_context(s2, organization_id=TEST_ORGANIZATION)
                first_task = asyncio.create_task(inbound_sync.sync_inbound_email(s1))
                await entered.wait()
                second_result = await inbound_sync.sync_inbound_email(s2)
                release.set()
                first_result = await first_task
                await s1.commit()
                await s2.commit()
                return first_result, second_result

        first_res, second_res = database.run(scenario)
        assert first_res["mailboxes_synced"] == 1
        assert second_res["mailboxes_synced"] == 0
        assert second_res["mailboxes_skipped"] == 1
        assert calls == ["mb-overlap"]


def test_lifespan_starts_named_workers_and_shuts_down_even_on_task_error(monkeypatch):
    events: list[str] = []

    async def clean_worker(label: str):
        events.append(f"start:{label}")
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            events.append(f"stop:{label}")
            raise

    async def buggy_teardown_worker():
        events.append("start:cascade")
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            events.append("stop:cascade")
            raise RuntimeError("teardown error")

    monkeypatch.setattr(settings, "background_tasks_enabled", True)
    monkeypatch.setattr(main.aurora_phone_inventory, "enabled", lambda: False)
    monkeypatch.setattr(main, "campaign_scheduler", lambda: clean_worker("campaign"))
    monkeypatch.setattr(main, "inbound_scheduler", lambda: clean_worker("inbound"))
    monkeypatch.setattr(main, "cascade_scheduler", buggy_teardown_worker)

    with TestClient(main.app) as client:
        assert client.get("/health").status_code == 200
        assert main.app.state.background_task_names == [
            "campaign-scheduler",
            "inbound-scheduler",
            "cascade-scheduler",
        ]

    assert main.app.state.background_task_names == []
    assert {"stop:campaign", "stop:inbound", "stop:cascade"}.issubset(set(events))


def test_lifespan_starts_email_autosync_only_when_background_tasks_disabled(monkeypatch):
    started = {"mail": False, "stopped": False}

    async def fake_mail_scheduler():
        started["mail"] = True
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            started["stopped"] = True
            raise

    monkeypatch.setattr(settings, "background_tasks_enabled", False)
    monkeypatch.setattr(settings, "aurora_email_campaigns_enabled", False)
    monkeypatch.setattr(settings, "aurora_email_autosync_enabled", True)
    monkeypatch.setattr(main, "aurora_mail_scheduler", fake_mail_scheduler)

    with TestClient(main.app) as client:
        assert client.get("/health").status_code == 200
        assert main.app.state.background_task_names == ["aurora-email-only"]

    assert started == {"mail": True, "stopped": True}


def test_aurora_mail_scheduler_isolates_failures_per_organization(monkeypatch):
    synced_orgs: list[str] = []

    class FakeSession:
        def __init__(self):
            self.org = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def commit(self):
            return None

    async def fake_orgs():
        return ["org-fail", "org-ok"]

    async def fake_ctx(session, *, organization_id=None, **_kwargs):
        session.org = organization_id

    async def fake_sync(session):
        if session.org == "org-fail":
            raise RuntimeError("org-fail exploded")
        synced_orgs.append(session.org)
        return {"mailboxes_synced": 1, "mailboxes_failed": 0}

    async def stop_after_one(_seconds):
        raise asyncio.CancelledError()

    monkeypatch.setattr(main, "active_organization_ids", fake_orgs)
    monkeypatch.setattr(main, "get_session_factory", lambda: FakeSession)
    monkeypatch.setattr(main, "set_request_context", fake_ctx)
    monkeypatch.setattr(main, "sync_inbound_email", fake_sync)
    monkeypatch.setattr(main.asyncio, "sleep", stop_after_one)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main.aurora_mail_scheduler())

    assert synced_orgs == ["org-ok"]


def test_inbound_scheduler_runs_private_campaigns_after_whatsapp_sweep_failure(monkeypatch):
    private_orgs: list[str] = []

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def commit(self):
            return None

        async def rollback(self):
            return None

    async def fake_orgs():
        return ["org-1"]

    async def fake_ctx(*_args, **_kwargs):
        return None

    async def fake_cycle(_session):
        return {}

    async def failing_enrich(_session):
        raise RuntimeError("sweep failed")

    async def fake_private(organization_id):
        private_orgs.append(organization_id)

    async def stop_after_one(_seconds):
        raise asyncio.CancelledError()

    monkeypatch.setattr(main, "active_organization_ids", fake_orgs)
    monkeypatch.setattr(main, "get_session_factory", lambda: FakeSession)
    monkeypatch.setattr(main, "set_request_context", fake_ctx)
    monkeypatch.setattr(main, "run_inbound_cycle", fake_cycle)
    monkeypatch.setattr(main, "enrich_pending_whatsapp_leads", failing_enrich)
    monkeypatch.setattr(main, "run_private_campaign_cycle", fake_private)
    monkeypatch.setattr(main.asyncio, "sleep", stop_after_one)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main.inbound_scheduler())

    assert private_orgs == ["org-1"]


def test_desktop_launcher_supports_headless_backend_only_startup(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("aurora_launch", REPO_ROOT / "desktop-launcher" / "launch.py")
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)

    monkeypatch.setattr(launcher, "ROOT", tmp_path)
    monkeypatch.setenv("FORGE_DATABASE_URL", "postgresql+asyncpg://crm_user:pw@127.0.0.1:5432/aurora_test")
    monkeypatch.setenv("FORGE_SECRET_KEY", "x" * 40)
    monkeypatch.delenv("AURORA_BACKEND_ONLY", raising=False)
    # Even without node or frontend/node_modules/vite, backend-only validation succeeds.
    monkeypatch.setattr(launcher.shutil, "which", lambda _cmd: None)

    assert launcher.frontend_available() is False
    assert launcher.validate_config() == "postgresql://crm_user:pw@127.0.0.1:5432/aurora_test"


def test_desktop_launcher_backend_only_flag_skips_installed_frontend(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("aurora_launch", REPO_ROOT / "desktop-launcher" / "launch.py")
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)

    vite = tmp_path / "frontend" / "node_modules" / "vite"
    vite.mkdir(parents=True)
    monkeypatch.setattr(launcher, "ROOT", tmp_path)
    monkeypatch.setenv("FORGE_DATABASE_URL", "postgresql+asyncpg://crm_user:pw@127.0.0.1:5432/aurora_test")
    monkeypatch.setenv("FORGE_SECRET_KEY", "x" * 40)
    monkeypatch.setenv("AURORA_BACKEND_ONLY", "1")
    monkeypatch.setattr(launcher.shutil, "which", lambda _cmd: None)

    assert launcher.frontend_available() is False
    assert launcher.validate_config() == "postgresql://crm_user:pw@127.0.0.1:5432/aurora_test"


def test_sync_inbound_sms_scopes_message_fetch_per_connected_handset(monkeypatch):
    from types import SimpleNamespace
    from forge_backend.services.bridge_registry import phone_bridges

    relay = SimpleNamespace(owner_user_id="rep-1", connection_id="bridge-1")
    monkeypatch.setattr(phone_bridges, "connected_relays", lambda *args, **kwargs: [relay])

    message_queries = []

    async def fake_phone_request(method, path, payload=None, query=None, **_routing):
        if path == "/devices":
            return {
                "ok": True,
                "devices": [
                    {"id": "phone-a", "bluetoothConnectionStatus": "Connected"},
                    {"id": "phone-b", "bluetoothConnectionStatus": "Connected"},
                ],
            }
        if path == "/refresh-inbox":
            return {"ok": True}
        if path == "/messages":
            message_queries.append(dict(query or {}))
            if query and query.get("device") == "device:phone-a":
                return {
                    "ok": True,
                    "messages": [
                        {"deviceId": "phone-a", "handle": "h-a1", "folder": "Inbox", "from": "+12125550101", "body": "from A"},
                        # Cross-device row must be filtered out when reading phone-a
                        {"deviceId": "phone-b", "handle": "h-bleed", "folder": "Inbox", "from": "+12125550102", "body": "bleed"},
                    ],
                }
            if query and query.get("device") == "device:phone-b":
                return {
                    "ok": True,
                    "messages": [
                        {"deviceId": "phone-b", "handle": "h-b1", "folder": "Inbox", "from": "+12125550102", "body": "from B"},
                    ],
                }
        return {"ok": True}

    monkeypatch.setattr(inbound_sync, "phone_request", fake_phone_request)

    with temporary_database() as database:
        _seed_user(database)

        async def run_sync(session):
            res = await inbound_sync.sync_inbound_sms(session, limit=25)
            await session.commit()
            return res

        result = database.run(run_sync)

    assert message_queries == [
        {"limit": 25, "device": "device:phone-a"},
        {"limit": 25, "device": "device:phone-b"},
    ]
    assert result["ok"] is True
    assert result["stored"] == 2


def test_sync_inbound_sms_stamps_missing_device_id_from_queried_handset(monkeypatch):
    from types import SimpleNamespace
    from sqlalchemy import select
    from forge_backend.models import PhoneMessage
    from forge_backend.services.bridge_registry import phone_bridges

    relay = SimpleNamespace(owner_user_id="rep-1", connection_id="bridge-1")
    monkeypatch.setattr(phone_bridges, "connected_relays", lambda *args, **kwargs: [relay])

    async def fake_phone_request(method, path, payload=None, query=None, **_routing):
        if path == "/devices":
            return {"ok": True, "devices": [{"id": "phone-a", "bluetoothConnectionStatus": "Connected"}]}
        if path == "/refresh-inbox":
            return {"ok": True}
        if path == "/messages":
            return {
                "ok": True,
                "messages": [
                    {"handle": "h-missing", "folder": "Inbox", "from": "+12125550101", "body": "no device id"},
                ],
            }
        return {"ok": True}

    monkeypatch.setattr(inbound_sync, "phone_request", fake_phone_request)

    with temporary_database() as database:
        _seed_user(database)

        async def run_sync(session):
            res = await inbound_sync.sync_inbound_sms(session, limit=25)
            await session.commit()
            rows = list((await session.scalars(select(PhoneMessage))).all())
            return res, rows

        result, rows = database.run(run_sync)

    assert result["ok"] is True
    assert result["stored"] == 1
    assert len(rows) == 1
    assert rows[0].device_id == "phone-a"
    assert rows[0].remote_handle == "h-missing"


def test_campaign_scheduler_isolates_failures_per_organization(monkeypatch):
    synced_orgs: list[str] = []

    class FakeSession:
        def __init__(self):
            self.org = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def commit(self):
            return None

        async def scalars(self, _query):
            if self.org == "org-fail":
                raise RuntimeError("org-fail exploded")

            class _Result:
                def all(self_inner):
                    return []

            return _Result()

    async def fake_orgs():
        return ["org-fail", "org-ok"]

    async def fake_ctx(session, *, organization_id=None, **_kwargs):
        session.org = organization_id
        if organization_id == "org-ok":
            synced_orgs.append(organization_id)

    async def stop_after_one(_seconds):
        raise asyncio.CancelledError()

    monkeypatch.setattr(main, "active_organization_ids", fake_orgs)
    monkeypatch.setattr(main, "get_session_factory", lambda: FakeSession)
    monkeypatch.setattr(main, "set_request_context", fake_ctx)
    monkeypatch.setattr(main.asyncio, "sleep", stop_after_one)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main.campaign_scheduler())

    assert synced_orgs == ["org-ok"]


def test_cascade_scheduler_isolates_failures_per_organization(monkeypatch):
    synced_orgs: list[str] = []

    class FakeSession:
        def __init__(self):
            self.org = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def commit(self):
            return None

        async def scalars(self, _query):
            if self.org == "org-fail":
                raise RuntimeError("org-fail exploded")

            class _Result:
                def all(self_inner):
                    return []

            return _Result()

    async def fake_orgs():
        return ["org-fail", "org-ok"]

    async def fake_ctx(session, *, organization_id=None, **_kwargs):
        session.org = organization_id
        if organization_id == "org-ok":
            synced_orgs.append(organization_id)

    async def stop_after_one(_seconds):
        raise asyncio.CancelledError()

    monkeypatch.setattr(main, "active_organization_ids", fake_orgs)
    monkeypatch.setattr(main, "get_session_factory", lambda: FakeSession)
    monkeypatch.setattr(main, "set_request_context", fake_ctx)
    monkeypatch.setattr(main.asyncio, "sleep", stop_after_one)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main.cascade_scheduler())

    assert synced_orgs == ["org-ok"]
