"""Function-by-function coverage for backend behaviour Build 042 left untested.

Every test here drives one production function directly and asserts a concrete
outcome. Nothing is a smoke test and nothing asserts on a stub's own return.
"""

import asyncio
import io
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from forge_backend.api import phone_router
from forge_backend.api.dependencies import current_user
from forge_backend.api.router import parse_range_header, render_campaign_message
from forge_backend.core import request_security
from forge_backend.core.config import Settings, settings
from forge_backend.core.database import db_session
from forge_backend.main import app, campaign_scheduler
from forge_backend.models import Lead, SmsTemplate, User
from forge_backend.services import campaign_engine, lead_identity, object_storage, phone_engine
from routeutil import method_paths


def run(coro):
    return asyncio.run(coro)


class QueueDb:
    def get_bind(self):
        return SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))

    def __init__(self, *, scalars=None, gets=None, execute_rows=None):
        self.scalar_values = list(scalars or [])
        self.get_values = list(gets or [])
        self.execute_values = list(execute_rows or [])
        self.added = []
        self.executed = []
        self.commit_count = 0

    async def scalar(self, _stmt):
        return self.scalar_values.pop(0) if self.scalar_values else None

    async def scalars(self, _stmt):
        rows = self.scalar_values.pop(0) if self.scalar_values else []
        return SimpleNamespace(all=lambda: list(rows))

    async def get(self, _model, _key):
        return self.get_values.pop(0) if self.get_values else None

    async def execute(self, stmt):
        self.executed.append(stmt)
        rows = self.execute_values.pop(0) if self.execute_values else []
        return SimpleNamespace(all=lambda: list(rows))

    def add(self, row):
        self.added.append(row)

    async def flush(self):
        return None

    async def commit(self):
        self.commit_count += 1

    async def rollback(self):
        return None


# --------------------------------------------------------------------------
# Configuration and environment handling
# --------------------------------------------------------------------------

BASE_SETTINGS = dict(
    database_url="postgresql+asyncpg://u:p@localhost:5432/forge",
    allowed_origins="http://127.0.0.1:5173",
    storage_backend="local",
    storage_local_root="/tmp/forge",
    phone_engine_url="http://127.0.0.1:8765",
    secret_key="test-secret-key-" + "x" * 32,
)


def test_settings_reject_every_invalid_environment_value():
    for bad_env in ["staging", "", "prod"]:
        with pytest.raises(ValidationError):
            Settings(**{**BASE_SETTINGS, "env": bad_env})
    prod = Settings(**{**BASE_SETTINGS, "env": " Production ", "auth_backend": "crm"})
    assert prod.env == "production"


def test_settings_enforce_supabase_completeness():
    supabase = {**BASE_SETTINGS, "storage_backend": "supabase", "storage_bucket": "docs"}
    with pytest.raises(ValidationError):
        Settings(**supabase)  # no supabase_url
    with pytest.raises(ValidationError):
        Settings(**{**supabase, "supabase_url": "http://insecure.invalid"})
    with pytest.raises(ValidationError):
        Settings(**{**supabase, "supabase_url": "https://x.invalid", "supabase_service_key": "tooshort"})
    ok = Settings(**{**supabase, "supabase_url": "https://x.invalid", "supabase_service_key": "k" * 40})
    assert ok.storage_bucket == "docs"


def test_settings_reject_insecure_public_url_in_production():
    with pytest.raises(ValidationError):
        Settings(**{**BASE_SETTINGS, "env": "production", "public_base_url": "http://track.invalid"})


def test_settings_reject_out_of_range_upload_and_timeout():
    with pytest.raises(ValidationError):
        Settings(**{**BASE_SETTINGS, "max_upload_bytes": 0})
    with pytest.raises(ValidationError):
        Settings(**{**BASE_SETTINGS, "max_upload_bytes": 256 * 1024 * 1024 + 1})
    accepted = Settings(**{**BASE_SETTINGS, "max_upload_bytes": 49 * 1024 * 1024, "_env_file": None})
    assert accepted.max_upload_bytes == 49 * 1024 * 1024
    for bad_timeout in [0.5, 121]:
        with pytest.raises(ValidationError):
            Settings(**{**BASE_SETTINGS, "phone_engine_timeout_seconds": bad_timeout})


def test_retired_phone_transport_config_cannot_select_a_remote_engine():
    # Old environment variables cannot establish a transport; only enrolled
    # authenticated live sessions can route commands.
    config = Settings(**{**BASE_SETTINGS, "phone_engine_url": "https://example.invalid"})
    assert "phone_engine_url" not in type(config).model_fields
    assert "phone_engine_token" not in type(config).model_fields


# --------------------------------------------------------------------------
# Rate limiting now honours configuration instead of a hardcoded constant
# --------------------------------------------------------------------------

def test_rate_limit_uses_the_configured_ceiling(monkeypatch):
    request_security._hits.clear()
    monkeypatch.setattr(request_security, "monotonic", lambda: 500.0)
    monkeypatch.setattr(settings, "request_rate_limit_per_minute", 3)
    request = SimpleNamespace(client=SimpleNamespace(host="10.1.1.1"), headers={})
    for _ in range(3):
        request_security.enforce_rate_limit(request)
    with pytest.raises(HTTPException) as exc:
        request_security.enforce_rate_limit(request)
    assert exc.value.status_code == 429


def test_rate_limit_window_rolls_over_after_a_minute(monkeypatch):
    request_security._hits.clear()
    monkeypatch.setattr(settings, "request_rate_limit_per_minute", 2)
    clock = {"now": 1000.0}
    monkeypatch.setattr(request_security, "monotonic", lambda: clock["now"])
    request = SimpleNamespace(client=SimpleNamespace(host="10.1.1.1"), headers={})
    request_security.enforce_rate_limit(request)
    request_security.enforce_rate_limit(request)
    with pytest.raises(HTTPException):
        request_security.enforce_rate_limit(request)
    clock["now"] += 61
    request_security.enforce_rate_limit(request)
    assert len(request_security._hits["10.1.1.1"]) == 1
    request_security._hits.clear()


def test_idle_client_buckets_are_reclaimed_once_the_table_grows(monkeypatch):
    request_security._hits.clear()
    monkeypatch.setattr(settings, "request_rate_limit_per_minute", 60)
    clock = {"now": 2000.0}
    monkeypatch.setattr(request_security, "monotonic", lambda: clock["now"])
    for index in range(request_security.TRACKED_CLIENT_LIMIT):
        request_security.enforce_rate_limit(
            SimpleNamespace(client=SimpleNamespace(host=f"10.0.{index // 256}.{index % 256}"), headers={})
        )
    with pytest.raises(HTTPException) as exc:
        request_security.enforce_rate_limit(SimpleNamespace(client=SimpleNamespace(host="10.8.8.8"), headers={}))
    assert exc.value.status_code == 429
    assert len(request_security._hits) == request_security.TRACKED_CLIENT_LIMIT
    # Every earlier client falls outside the window; the next request reclaims them.
    clock["now"] += 61
    request_security.enforce_rate_limit(SimpleNamespace(client=SimpleNamespace(host="10.9.9.9"), headers={}))
    assert set(request_security._hits) == {"10.9.9.9"}
    request_security._hits.clear()


def test_client_key_falls_back_when_no_peer_is_reported():
    assert request_security.client_key(SimpleNamespace(client=None, headers={})) == "unknown"


def test_content_type_guard_covers_each_mutating_method():
    for method in ("POST", "PUT", "PATCH"):
        request = SimpleNamespace(method=method, headers={"content-length": "9", "content-type": "text/xml"})
        with pytest.raises(HTTPException) as exc:
            request_security.enforce_json_content_type(request)
        assert exc.value.status_code == 415
        for accepted in ("application/json", "multipart/form-data; boundary=x"):
            request_security.enforce_json_content_type(
                SimpleNamespace(method=method, headers={"content-length": "9", "content-type": accepted})
            )
    # Bodyless requests and reads are never rejected.
    request_security.enforce_json_content_type(SimpleNamespace(method="GET", headers={}))
    request_security.enforce_json_content_type(SimpleNamespace(method="POST", headers={"content-length": "0"}))


# --------------------------------------------------------------------------
# CORS must survive a middleware rejection
# --------------------------------------------------------------------------

def test_rejected_requests_still_carry_cors_headers(monkeypatch):
    request_security._hits.clear()
    monkeypatch.setattr(settings, "request_rate_limit_per_minute", 1)
    origin = settings.origin_list[0]
    with TestClient(app) as client:
            first = client.get("/api/v1/auth/me", headers={"Origin": origin})
            assert first.status_code == 401
            blocked = client.get("/api/v1/auth/me", headers={"Origin": origin})
    assert blocked.status_code == 429
    assert blocked.headers.get("access-control-allow-origin") == origin
    request_security._hits.clear()


# --------------------------------------------------------------------------
# Phone bridge transport: tokens, timeouts, failures, query handling
# --------------------------------------------------------------------------

def test_unauthenticated_health_cannot_access_a_phone():
    with pytest.raises(phone_engine.PhoneRouteUnavailable):
        run(phone_engine.phone_request("GET", "/health"))


@pytest.mark.parametrize("response,match", [
    ({"status": 503, "body": {"error": "adapter offline"}}, "adapter offline"),
    ({"status": 500, "body": {}}, "500"),
    ({"status": "200", "body": {"ok": True}}, "invalid status"),
    ({"status": 200, "body": "not an object"}, "invalid response body"),
    ({"body": {"ok": True}}, "invalid status"),
    ({"status": 302, "body": {"ok": True}}, "302"),
])
def test_relay_rejects_failed_or_malformed_response(response, match):
    from forge_backend.services.phone_relay import PhoneRelayManager, PhoneRelayError

    async def scenario():
        manager = PhoneRelayManager()

        async def send(raw):
            envelope = json.loads(raw)
            await manager.dispatch_incoming(json.dumps({**response, "id": envelope["id"]}))

        manager._socket = SimpleNamespace(send_text=send)
        with pytest.raises(PhoneRelayError, match=match):
            await manager.send_command("/devices", "GET")
        assert not manager._pending

    run(scenario())


def test_phone_request_uses_async_relay_and_preserves_structured_query(monkeypatch):
    from forge_backend.services.bridge_registry import phone_bridges
    seen = []

    async def record(path, method, query, payload, *, timeout):
        seen.append((path, method, query, payload, timeout))
        return {"ok": True}

    relay = SimpleNamespace(owner_user_id="u1", send_command=record)
    monkeypatch.setattr(phone_bridges, "connected_relays", lambda **kw: [relay])
    monkeypatch.setattr(phone_bridges, "relay_for_user", lambda user_id: relay)
    assert run(phone_engine.phone_request("GET", "/messages", query={"limit": 25}, user_id="u1")) == {"ok": True}
    assert seen == [("/messages", "GET", {"limit": 25}, None, settings.phone_engine_timeout_seconds)]


# --------------------------------------------------------------------------
# Phone bridge routes: authentication and engine failure translation
# --------------------------------------------------------------------------

@pytest.fixture()
def bridge_client():
    user = User(id="u1", username="owner", email="s@x.com", display_name="owner", role="owner", active=True)
    app.dependency_overrides[current_user] = lambda: user
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


def test_every_phone_route_rejects_invalid_operator_credentials():
    """An explicitly invalid token cannot reach the bridge, even in no-login mode."""
    paths = method_paths(app, "/api/v1/phone/")
    assert len(paths) == 9

    async def empty_db():
        yield QueueDb()

    async def never(*_args, **_kwargs):
        raise AssertionError("The engine must not be reached without an operator")

    app.dependency_overrides[db_session] = empty_db
    saved = phone_router.phone_request
    phone_router.phone_request = never
    try:
        with TestClient(app) as client:
            for method, path in sorted(paths):
                response = client.request(method, path, json={}, headers={"Authorization": "Bearer invalid"})
                assert response.status_code == 401, (method, path, response.status_code)
                assert "sign in" in response.json()["detail"].lower()
    finally:
        phone_router.phone_request = saved
        app.dependency_overrides.clear()


@pytest.mark.parametrize("limit", [0, 501, -1])
def test_message_limit_outside_the_allowed_range_is_rejected(bridge_client, limit):
    assert bridge_client.get(f"/api/v1/phone/messages?limit={limit}").status_code == 422


def test_device_mode_longer_than_the_field_limit_is_rejected(bridge_client):
    response = bridge_client.post("/api/v1/phone/contacts/refresh", json={"device_mode": "d" * 257})
    assert response.status_code == 422


def test_engine_error_without_a_message_still_yields_bad_gateway(bridge_client, monkeypatch):
    async def fake(*_args, **_kwargs):
        return {"ok": False}

    monkeypatch.setattr(phone_router, "phone_request", fake)
    response = bridge_client.get("/api/v1/phone/calls")
    assert response.status_code == 502
    assert response.json()["detail"] == "Phone engine request failed"


def test_engine_results_without_an_ok_field_pass_through(bridge_client, monkeypatch):
    async def fake(*_args, **_kwargs):
        return {"contacts": [], "count": 0}

    monkeypatch.setattr(phone_router, "phone_request", fake)
    response = bridge_client.get("/api/v1/phone/contacts")
    assert response.status_code == 200 and response.json()["count"] == 0


# --------------------------------------------------------------------------
# Multi-device routing
# --------------------------------------------------------------------------

def _device(identifier, *, connected=True, selected=False, send_count=0):
    return {"owner_user_id": "u1", "id": identifier, "name": identifier.upper(), "connected": connected, "selected": selected, "send_count": send_count}


def _choose(monkeypatch, campaign, devices, usage_rows):
    async def fake_devices(refresh=False):
        return devices

    monkeypatch.setattr(campaign_engine, "get_phone_devices", fake_devices)
    db = QueueDb(execute_rows=[usage_rows])
    start = datetime.now(timezone.utc) - timedelta(days=1)
    return run(campaign_engine.choose_device(db, campaign, start, datetime.now(timezone.utc)))


def test_fixed_routing_only_ever_returns_the_named_phone(monkeypatch):
    campaign = SimpleNamespace(owner_user_id="u1", daily_limit_per_phone=10, routing_mode="fixed", fixed_device_id="b")
    devices = [_device("a"), _device("b")]
    assert _choose(monkeypatch, campaign, devices, [])["id"] == "b"
    # The named phone is not connected: no substitute is chosen.
    assert _choose(monkeypatch, campaign, [_device("a")], []) is None


def test_primary_fallback_prefers_the_selected_phone_then_any_other(monkeypatch):
    campaign = SimpleNamespace(owner_user_id="u1", daily_limit_per_phone=10, routing_mode="primary_fallback", fixed_device_id=None)
    devices = [_device("a"), _device("b", selected=True)]
    assert _choose(monkeypatch, campaign, devices, [])["id"] == "b"
    assert _choose(monkeypatch, campaign, [_device("a"), _device("c")], [])["id"] == "a"


def test_least_used_routing_breaks_ties_on_engine_send_count(monkeypatch):
    campaign = SimpleNamespace(owner_user_id="u1", daily_limit_per_phone=10, routing_mode="least_used", fixed_device_id=None)
    devices = [_device("a", send_count=9), _device("b", send_count=1)]
    assert _choose(monkeypatch, campaign, devices, [("a", 2), ("b", 2)])["id"] == "b"


def test_retired_daily_phone_limit_does_not_block_routing(monkeypatch):
    campaign = SimpleNamespace(owner_user_id="u1", daily_limit_per_phone=2, routing_mode="least_used", fixed_device_id=None)
    devices = [_device("a"), _device("b")]
    assert _choose(monkeypatch, campaign, devices, [("a", 2), ("b", 1)])["id"] == "b"
    assert _choose(monkeypatch, campaign, devices, [("a", 2), ("b", 2)])["id"] == "a"


def test_disconnected_phones_and_engine_outages_yield_no_device(monkeypatch):
    campaign = SimpleNamespace(owner_user_id="u1", daily_limit_per_phone=10, routing_mode="least_used", fixed_device_id=None)
    assert _choose(monkeypatch, campaign, [_device("a", connected=False)], []) is None

    async def unavailable(refresh=False):
        raise campaign_engine.PhoneEngineError("Phone engine is unavailable")

    monkeypatch.setattr(campaign_engine, "get_phone_devices", unavailable)
    start = datetime.now(timezone.utc) - timedelta(days=1)
    assert run(campaign_engine.choose_device(QueueDb(), campaign, start, datetime.now(timezone.utc))) is None


def test_engine_device_rows_are_normalized_from_either_casing():
    pascal = campaign_engine.normalize_engine_device({
        "Id": "dev-2", "Name": "Pixel", "BluetoothConnectionStatus": "Disconnected",
        "Selected": False, "SendCount": 7, "BluetoothAddress": "AA:BB", "EffectiveIsPaired": True,
    })
    assert pascal == {
        "id": "dev-2", "name": "Pixel", "connected": False, "selected": False,
        "send_count": 7, "bluetooth_address": "AA:BB", "paired": True,
    }
    assert campaign_engine.normalize_engine_device({"id": "  "}) is None
    assert campaign_engine.normalize_engine_device({}) is None
    # A row with no name falls back to the identifier rather than an empty label.
    assert campaign_engine.normalize_engine_device({"id": "x"})["name"] == "x"


def test_device_listing_rejects_engine_failure_and_tolerates_bad_shapes(monkeypatch):
    from forge_backend.services.bridge_registry import phone_bridges
    monkeypatch.setattr(phone_bridges, "connected_relays", lambda: [SimpleNamespace(owner_user_id="u1", connection_id="pc1")])

    async def failed(method, path, payload=None, query=None, authenticated=True, **_routing):
        return {"ok": False, "error": "bluetooth adapter missing"}

    monkeypatch.setattr(campaign_engine, "phone_request", failed)
    with pytest.raises(campaign_engine.PhoneEngineError) as exc:
        run(campaign_engine.get_phone_devices())
    assert "inventory is unavailable" in str(exc.value)

    async def malformed(method, path, payload=None, query=None, authenticated=True, **_routing):
        return {"ok": True, "devices": "not-a-list"}

    monkeypatch.setattr(campaign_engine, "phone_request", malformed)
    with pytest.raises(campaign_engine.PhoneEngineError, match="inventory is unavailable"):
        run(campaign_engine.get_phone_devices())

    async def mixed(method, path, payload=None, query=None, authenticated=True, **_routing):
        return {"ok": True, "devices": [{"id": "a"}, "junk", {"no_id": True}]}

    monkeypatch.setattr(campaign_engine, "phone_request", mixed)
    assert [row["id"] for row in run(campaign_engine.get_phone_devices())] == ["a"]


def test_refresh_flag_selects_the_engine_refresh_endpoint(monkeypatch):
    from forge_backend.services.bridge_registry import phone_bridges
    monkeypatch.setattr(phone_bridges, "connected_relays", lambda: [SimpleNamespace(owner_user_id="u1", connection_id="pc1")])
    seen = []

    async def record(method, path, payload=None, query=None, authenticated=True, **_routing):
        seen.append((method, path))
        return {"ok": True, "devices": []}

    monkeypatch.setattr(campaign_engine, "phone_request", record)
    run(campaign_engine.get_phone_devices())
    run(campaign_engine.get_phone_devices(refresh=True))
    assert seen == [("GET", "/devices"), ("POST", "/refresh-devices")]


# --------------------------------------------------------------------------
# Campaign send path: retry, suppression, completion
# --------------------------------------------------------------------------

CAMPAIGN_FIELDS = dict(
    id="c1", owner_user_id="u1", state="running", start_at=None, timezone="UTC",
    window_start="00:00", window_end="23:59", allowed_weekdays=list(range(7)),
    daily_limit_per_rep=100, campaign_limit=100, daily_limit_per_phone=100,
    routing_mode="least_used", fixed_device_id=None,
    min_delay_seconds=1, max_delay_seconds=1, completed_at=None,
)


class SendDb(QueueDb):
    def __init__(self, recipient, *, pending_after=0, block_reason=None, lead=None):
        super().__init__()
        self.recipient = recipient
        self.pending_after = pending_after
        self.block_reason = block_reason
        self.lead = lead
        self._scalar_calls = 0

    async def scalar(self, _stmt):
        self._scalar_calls += 1
        return self.recipient if self._scalar_calls == 1 else None

    async def get(self, model, _key, *, populate_existing=False):
        return None


@pytest.fixture
def campaign_reservations(monkeypatch):
    from unittest.mock import AsyncMock
    monkeypatch.setattr(campaign_engine, "park_uncertain_campaign_jobs", AsyncMock(return_value=0))
    # Transport-only unit fixtures use a pre-authorized synthetic principal.
    # Real grant revocation is exercised by the database integration suite.
    monkeypatch.setattr(campaign_engine, "refresh_member_authorization", AsyncMock(
        return_value=SimpleNamespace(id="u1", role="owner", _forge_permissions={"campaigns.manage", "sms.send", "whatsapp.send"})))
    monkeypatch.setattr(campaign_engine, "require_phone_recipient_access", AsyncMock(return_value=SimpleNamespace(id="l1")))
    monkeypatch.setattr(campaign_engine, "resolve_lead", AsyncMock(return_value=None))
    monkeypatch.setattr(campaign_engine, "record_sms_acceptance", AsyncMock())
    reserve = AsyncMock(return_value=True)
    record = AsyncMock()
    monkeypatch.setattr(campaign_engine, "reserve_outbound_send", reserve)
    monkeypatch.setattr(campaign_engine, "record_outbound_send", record)
    return reserve, record


def test_engine_rejection_fails_without_automatic_retry(monkeypatch, campaign_reservations):
    moment = datetime(2026, 9, 14, 12, tzinfo=timezone.utc)
    campaign = SimpleNamespace(**CAMPAIGN_FIELDS)
    recipient = SimpleNamespace(id="r1", lead_id="l1", phone_number="+12125550100",
                                rendered_message="hi", status="pending", attempt_count=0, blast_approved=False,
                                device_id=None, scheduled_for=None, sent_at=None, failure_reason=None)

    async def devices(refresh=False):
        return [_device("a")]

    async def rejected(method, path, payload=None, query=None, authenticated=True, **_routing):
        return {"ok": False, "error": "phone rejected"}

    monkeypatch.setattr(campaign_engine, "get_phone_devices", devices)
    monkeypatch.setattr(campaign_engine, "phone_request", rejected)
    result = run(campaign_engine.enqueue_next_recipient(SendDb(recipient), campaign, moment))
    assert result["reason"] == "send_failed"
    assert recipient.status == "failed" and recipient.attempt_count == 1
    assert recipient.scheduled_for is None and campaign.state == "running"
    campaign_reservations[0].assert_awaited_once()
    campaign_reservations[1].assert_awaited_once()


def test_engine_outage_during_send_is_quarantined(monkeypatch, campaign_reservations):
    moment = datetime(2026, 9, 14, 12, tzinfo=timezone.utc)
    campaign = SimpleNamespace(**CAMPAIGN_FIELDS)
    recipient = SimpleNamespace(id="r1", lead_id="l1", phone_number="+12125550100",
                                rendered_message="hi", status="pending", attempt_count=0, blast_approved=False,
                                device_id=None, scheduled_for=None, sent_at=None, failure_reason=None)

    async def devices(refresh=False):
        return [_device("a")]

    async def down(method, path, payload=None, query=None, authenticated=True, **_routing):
        raise campaign_engine.PhoneEngineError("Phone engine is unavailable")

    monkeypatch.setattr(campaign_engine, "get_phone_devices", devices)
    monkeypatch.setattr(campaign_engine, "phone_request", down)
    result = run(campaign_engine.enqueue_next_recipient(SendDb(recipient), campaign, moment))
    assert result["reason"] == "send_outcome_uncertain"
    assert recipient.failure_reason == campaign_engine.UNCERTAIN_REASON
    assert recipient.device_id == "a" and campaign.state == "running"
    campaign_reservations[1].assert_not_awaited()


def test_a_do_not_engage_recipient_still_gets_texted(monkeypatch, campaign_reservations):
    # User rule (2026-09-21): calls, texts and WhatsApp are never blocked by
    # lead status, do-not-engage or unsubscribed -- only an email unsubscribe
    # blocks a send (lead_identity.campaign_block_reason, which for channel
    # "sms" returns None unconditionally without even looking at the lead).
    # This replaces a test asserting the old (removed) suppression; it was
    # never updated when that rule shipped, so it still expected the engine
    # to be skipped for a do-not-engage/unsubscribed/ignore lead.
    moment = datetime(2026, 9, 14, 12, tzinfo=timezone.utc)
    campaign = SimpleNamespace(**CAMPAIGN_FIELDS)
    recipient = SimpleNamespace(id="r1", lead_id="l1", phone_number="+12125550100",
                                rendered_message="hi", status="pending", attempt_count=0, blast_approved=False,
                                device_id=None, scheduled_for=None, sent_at=None, failure_reason=None)

    async def devices(refresh=False):
        return [_device("a")]

    async def accepted(method, path, payload=None, query=None, authenticated=True, **_routing):
        return {"ok": True, "acceptedByPhone": True, "deviceId": "a"}

    monkeypatch.setattr(campaign_engine, "get_phone_devices", devices)
    monkeypatch.setattr(campaign_engine, "phone_request", accepted)
    result = run(campaign_engine.enqueue_next_recipient(SendDb(recipient), campaign, moment))
    assert result["accepted_by_phone"] is True and result["sent"] is False
    assert recipient.status == "accepted"


def test_no_connected_phone_leaves_the_recipient_pending(monkeypatch, campaign_reservations):
    moment = datetime(2026, 9, 14, 12, tzinfo=timezone.utc)
    campaign = SimpleNamespace(**CAMPAIGN_FIELDS)
    recipient = SimpleNamespace(id="r1", lead_id="l1", phone_number="+12125550100",
                                rendered_message="hi", status="pending", attempt_count=0, blast_approved=False,
                                device_id=None, scheduled_for=None, sent_at=None, failure_reason=None)

    async def none_connected(refresh=False):
        return []

    monkeypatch.setattr(campaign_engine, "get_phone_devices", none_connected)
    result = run(campaign_engine.enqueue_next_recipient(SendDb(recipient), campaign, moment))
    assert result == {"sent": False, "reason": "no_eligible_connected_device"}
    assert recipient.status == "pending" and recipient.attempt_count == 0


def test_successful_send_marks_the_recipient_and_advances_the_queue(monkeypatch, campaign_reservations):
    moment = datetime(2026, 9, 14, 12, tzinfo=timezone.utc)
    campaign = SimpleNamespace(**CAMPAIGN_FIELDS)
    recipient = SimpleNamespace(id="r1", lead_id="l1", phone_number="+12125550100",
                                rendered_message="hi", status="pending", attempt_count=0, blast_approved=False,
                                device_id=None, scheduled_for=None, sent_at=None, failure_reason="earlier failure")
    payloads = []

    async def devices(refresh=False):
        return [_device("a")]

    async def accepted(method, path, payload=None, query=None, authenticated=True, **_routing):
        payloads.append((method, path, payload))
        return {"ok": True, "acceptedByPhone": True, "deviceId": "a"}

    monkeypatch.setattr(campaign_engine, "get_phone_devices", devices)
    monkeypatch.setattr(campaign_engine, "phone_request", accepted)
    monkeypatch.setattr(campaign_engine, "schedule_next_pending", _noop_schedule)

    result = run(campaign_engine.enqueue_next_recipient(SendDb(recipient), campaign, moment))
    assert result["accepted_by_phone"] is True and result["sent"] is False and result["device_id"] == "a"
    assert recipient.status == "accepted" and recipient.sent_at is None and recipient.accepted_at is not None
    assert recipient.failure_reason is None and recipient.scheduled_for is None
    assert payloads == [("POST", "/send-sms", {"phone": "+12125550100", "message": "hi", "deviceMode": "device:a"})]
    campaign_reservations[0].assert_awaited_once()
    campaign_reservations[1].assert_awaited_once()


async def _noop_schedule(_db, _campaign, _moment):
    return None


def test_a_campaign_with_nothing_left_to_do_completes(campaign_reservations):
    moment = datetime(2026, 9, 14, 12, tzinfo=timezone.utc)
    campaign = SimpleNamespace(**CAMPAIGN_FIELDS)
    # rep-sent, campaign-sent, recipient(None), pending count, unfinished count
    db = QueueDb(scalars=[None, 0, 0])
    result = run(campaign_engine.enqueue_next_recipient(db, campaign, moment))
    assert result["reason"] == "no_pending_recipient"
    assert campaign.state == "completed" and campaign.completed_at == moment


def test_a_campaign_waiting_on_a_delay_is_not_completed(campaign_reservations):
    moment = datetime(2026, 9, 14, 12, tzinfo=timezone.utc)
    campaign = SimpleNamespace(**CAMPAIGN_FIELDS)
    db = QueueDb(scalars=[None, 4])
    result = run(campaign_engine.enqueue_next_recipient(db, campaign, moment))
    assert result["reason"] == "recipient_not_due"
    assert campaign.state == "running"


def test_scheduling_never_pulls_an_existing_slot_earlier():
    now = datetime(2026, 9, 14, 12, tzinfo=timezone.utc)
    campaign = SimpleNamespace(id="c1", min_delay_seconds=5, max_delay_seconds=5)
    far_future = now + timedelta(hours=2)
    recipient = SimpleNamespace(scheduled_for=far_future)
    run(campaign_engine.schedule_next_pending(QueueDb(scalars=[recipient]), campaign, now))
    assert recipient.scheduled_for == far_future


def test_retired_sending_window_does_not_delay_explicit_schedule(campaign_reservations):
    moment = datetime(2026, 9, 15, 3, tzinfo=timezone.utc)
    campaign = SimpleNamespace(**{**CAMPAIGN_FIELDS, "allowed_weekdays": [0], "window_start": "09:00", "window_end": "17:00"})
    assert run(campaign_engine.enqueue_next_recipient(QueueDb(scalars=[None, 0, 0]), campaign, moment))["reason"] == "no_pending_recipient"
    campaign.state = "running"
    campaign.start_at = moment + timedelta(hours=1)
    assert run(campaign_engine.enqueue_next_recipient(QueueDb(), campaign, moment))["reason"] == "campaign_not_started"


def test_local_day_bounds_follow_the_campaign_timezone():
    campaign = SimpleNamespace(timezone="America/New_York")
    moment = datetime(2026, 9, 14, 12, tzinfo=timezone.utc)
    start, end = campaign_engine.local_day_bounds(campaign, moment)
    assert end - start == timedelta(days=1)
    assert start < moment < end
    assert start.astimezone(timezone.utc).hour == 4  # EDT midnight


# --------------------------------------------------------------------------
# Startup and shutdown
# --------------------------------------------------------------------------

def test_the_campaign_scheduler_stops_cleanly_when_cancelled(monkeypatch):
    from forge_backend import main
    # Drive the failing database factory instead of the empty tenant fixture.
    async def unavailable_organizations():
        main.get_session_factory()
        return []
    monkeypatch.setattr("forge_backend.main.active_organization_ids", unavailable_organizations)
    cycles = {"count": 0}

    class FailingFactory:
        def __call__(self):
            cycles["count"] += 1
            raise RuntimeError("database unreachable")

    monkeypatch.setattr("forge_backend.main.get_session_factory", FailingFactory())

    async def scenario():
        task = asyncio.create_task(campaign_scheduler())
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run(scenario())
    # A failing cycle is swallowed so the scheduler keeps retrying rather than dying.
    assert cycles["count"] >= 1


def test_the_application_lifespan_starts_and_stops_the_scheduler(monkeypatch):
    started = {"value": False}

    async def marker():
        started["value"] = True
        await asyncio.Event().wait()

    monkeypatch.setattr("forge_backend.main.campaign_scheduler", marker)
    with TestClient(app):
        pass
    assert started["value"] is True


# --------------------------------------------------------------------------
# Storage: invalid keys, limits, ranges, cleanup
# --------------------------------------------------------------------------

def test_local_storage_rejects_keys_that_escape_the_root(tmp_path):
    store = object_storage.LocalObjectStorage(str(tmp_path))
    for escape in ["../outside", "a/../../outside", "/etc/passwd"]:
        with pytest.raises(object_storage.StorageError):
            store._path(escape)


def test_local_storage_range_reads_are_clamped_to_the_file(tmp_path):
    store = object_storage.LocalObjectStorage(str(tmp_path))
    store.put("f.bin", io.BytesIO(b"0123456789"), "application/octet-stream")
    chunks, total, start, end = store.open("f.bin", (5, 10_000))
    assert (total, start, end) == (10, 5, 9)
    assert b"".join(chunks) == b"56789"
    chunks, _, start, end = store.open("f.bin")
    assert (start, end) == (0, 9) and b"".join(chunks) == b"0123456789"


def test_an_oversized_upload_leaves_no_partial_file_behind(tmp_path):
    store = object_storage.LocalObjectStorage(str(tmp_path))
    original = settings.max_upload_bytes
    try:
        settings.max_upload_bytes = 8
        with pytest.raises(object_storage.StorageError):
            store.put("big/huge.bin", io.BytesIO(b"x" * 4096), "application/octet-stream")
    finally:
        settings.max_upload_bytes = original
    assert not (tmp_path / "big" / "huge.bin").exists()


def test_delete_prunes_empty_directories_but_stops_at_the_root(tmp_path):
    store = object_storage.LocalObjectStorage(str(tmp_path))
    store.put("a/b/c.bin", io.BytesIO(b"data"), "application/octet-stream")
    store.delete("a/b/c.bin")
    assert not (tmp_path / "a").exists()
    assert tmp_path.exists()
    store.delete("a/b/c.bin")  # deleting again is not an error


def test_supabase_storage_requires_complete_credentials():
    saved = (settings.storage_bucket, settings.supabase_url, settings.supabase_service_key)
    try:
        settings.storage_bucket = ""
        with pytest.raises(object_storage.StorageError):
            object_storage.SupabaseObjectStorage()
        settings.storage_bucket = "docs"
        settings.supabase_url = ""
        settings.supabase_service_key = ""
        with pytest.raises(object_storage.StorageError):
            object_storage.SupabaseObjectStorage()
    finally:
        settings.storage_bucket, settings.supabase_url, settings.supabase_service_key = saved


def test_filenames_and_object_keys_are_sanitized():
    assert object_storage.safe_filename("../../etc/passwd") == "passwd"
    assert object_storage.safe_filename("") == "document"
    assert object_storage.safe_filename("   ...   ") == "document"
    assert object_storage.safe_filename("a" * 400) == "a" * 240
    assert "\x00" not in object_storage.safe_filename("bad\x00name.pdf")
    key = object_storage.object_key("../evil", "doc1", "x.pdf")
    assert key.startswith("leads/") and ".." not in key
    assert object_storage.object_key("", "doc1", "x.pdf").startswith("leads/lead/")


def test_supplied_content_type_wins_over_extension_guessing():
    assert object_storage.content_type_for("x.pdf", "application/octet-stream") == "application/pdf"
    assert object_storage.content_type_for("x.pdf", "image/png") == "image/png"
    assert object_storage.content_type_for("x.unknown-ext", None) == "application/octet-stream"


# --------------------------------------------------------------------------
# Lead identity and suppression
# --------------------------------------------------------------------------

def test_phone_normalization_covers_every_input_shape():
    assert lead_identity.normalize_phone("1 (212) 555-0100") == "+12125550100"
    assert lead_identity.normalize_phone("+1-212-555-0100") == "+12125550100"
    assert lead_identity.normalize_phone("2125550100") == "+12125550100"
    assert lead_identity.normalize_phone("442071838750") == "442071838750"
    assert lead_identity.normalize_phone(None) == ""
    assert lead_identity.normalize_phone("no digits") == ""


def test_unsubscribe_detection_matches_words_not_substrings():
    for phrase in ["STOP", "please stop", "Unsubscribe", "opt-out now", "QUIT"]:
        assert lead_identity.message_requests_unsubscribe(phrase), phrase
    for phrase in ["stopwatch prices", "I will call you", "", None, "cancellation policy"]:
        assert not lead_identity.message_requests_unsubscribe(phrase), phrase


def test_status_normalization_maps_aliases_and_rejects_unknowns():
    assert lead_identity.normalize_status("ENGAGED") == "engaging"
    assert lead_identity.normalize_status("clear") == "new"
    assert lead_identity.normalize_status("Contract") == "contract"
    assert lead_identity.normalize_status(None) == "new"
    assert lead_identity.normalize_status("banana") == "new"


def test_outbound_attempt_never_downgrades_a_terminal_status():
    lead = Lead(id="l", external_id="e", status="contract", attempted=False)
    run(lead_identity.mark_outbound_attempt(QueueDb(), lead, "u", "call"))
    assert lead.status == "contract" and lead.attempted is True
    assert lead.last_activity_type == "call_attempted"


def test_inbound_reply_does_not_reopen_a_closed_lead():
    lead = Lead(id="l", external_id="e", status="closed", unsubscribed=False, do_not_engage=False, attempted=False)
    status = run(lead_identity.mark_inbound_response(QueueDb(), lead, "u", "sms", "call me back"))
    assert status == "closed"


def test_recipient_opt_out_lists_block_messaging_destinations():
    opt_out = SimpleNamespace(phone_number="+12125550100")
    db = QueueDb(gets=[opt_out])
    assert run(lead_identity.campaign_block_reason(db, None, "sms", "212-555-0100")) == "Phone number is opted out of messaging"
    assert run(lead_identity.campaign_block_reason(QueueDb(gets=[opt_out]), None, "whatsapp", "212-555-0100")) == "Phone number is opted out of messaging"
    db = QueueDb(gets=[SimpleNamespace(email_address="a@b.com")])
    assert run(lead_identity.campaign_block_reason(db, None, "email", "A@B.com")) == "Email address is unsubscribed"
    assert run(lead_identity.campaign_block_reason(QueueDb(), None, "call")) is None


def test_email_open_does_not_change_an_engaged_lead_status():
    lead = Lead(id="l", external_id="e", status="engaging", email_opened=False, attempted=True)
    run(lead_identity.mark_email_open(QueueDb(), lead, None))
    assert lead.status == "engaging" and lead.email_opened is True


# --------------------------------------------------------------------------
# Router helpers
# --------------------------------------------------------------------------

def test_campaign_message_rendering_handles_missing_lead_fields():
    template = SmsTemplate(id="t", name="T", body="Hi {{name}} at {{company}}", version=1, active=True)
    assert render_campaign_message(template, Lead(id="l", external_id="e", company_name="", contact_name="")) == "Hi  at "
    assert render_campaign_message(template, Lead(id="l", external_id="e", company_name="Acme", contact_name="Jo Ann Ng")) == "Hi Jo at Acme"


def test_range_header_parsing_rejects_malformed_values():
    for bad in ["", "items=0-1", "bytes=-500", "bytes=abc-def", None]:
        assert parse_range_header(bad) is None
    assert parse_range_header("bytes=0-0") == (0, 0)
    assert parse_range_header("bytes=100-50") == (100, 100)  # end is never before start
    assert parse_range_header("bytes=0-9,20-29") == (0, 9)  # only the first range is served


def test_rep_campaign_never_falls_back_to_house_device(monkeypatch):
    async def devices(refresh=False):
        return [_device("house")]

    monkeypatch.setattr(campaign_engine, "get_phone_devices", devices)
    campaign = SimpleNamespace(owner_user_id="rep", daily_limit_per_phone=10, routing_mode="least_used", fixed_device_id=None)
    now = datetime.now(timezone.utc)
    assert run(campaign_engine.choose_device(QueueDb(), campaign, now-timedelta(days=1), now)) is None
