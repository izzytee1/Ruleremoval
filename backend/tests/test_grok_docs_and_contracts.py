"""Docs CSP, health availability, OpenAPI security, and selected response contracts."""
from fastapi.testclient import TestClient

from forge_backend.core.config import Settings
from forge_backend.core.request_security import _hits
from forge_backend.main import app
from forge_backend.services.phone_history_identity import call_control_phone_key
from forge_backend.api.live_router import _phone_key
from forge_backend.api.router import _native_call_phone_key
from test_routes_against_database import api, owner  # noqa: F401


def test_health_and_docs_are_not_denied_by_api_quota():
    _hits.clear()
    client = TestClient(app)
    assert [client.get("/health").status_code for _ in range(121)] == [200] * 121
    docs = client.get("/docs")
    assert docs.status_code == 200
    _hits.clear()


def test_api_routes_remain_rate_limited():
    _hits.clear()
    client = TestClient(app)
    statuses = [client.get("/api/v1/auth/me").status_code for _ in range(121)]
    _hits.clear()
    assert 429 in statuses
    assert statuses[0] == 401


def test_docs_csp_allows_local_assets_and_nonced_bootstrap():
    _hits.clear()
    client = TestClient(app)
    response = client.get("/docs")
    assert response.status_code == 200
    assert "SwaggerUIBundle" in response.text
    assert "/docs/assets/swagger-ui-bundle.js" in response.text
    policy = response.headers["content-security-policy"]
    script_policy = next(part.strip() for part in policy.split(";") if part.strip().startswith("script-src "))
    assert "'nonce-" in script_policy
    assert "'unsafe-inline'" not in script_policy
    assert "cdn.jsdelivr.net" not in response.text
    nonce = script_policy.split("'nonce-", 1)[1].split("'", 1)[0]
    assert f'nonce="{nonce}"' in response.text
    js = client.get("/docs/assets/swagger-ui-bundle.js")
    css = client.get("/docs/assets/swagger-ui.css")
    assert js.status_code == 200 and css.status_code == 200
    api_policy = client.get("/health").headers["content-security-policy"]
    assert "script-src 'self'" in api_policy
    assert "nonce-" not in api_policy


def test_openapi_declares_auth_and_selected_response_schemas():
    schema = app.openapi()
    schemes = schema["components"]["securitySchemes"]
    assert "HTTPBearer" in schemes and "SessionCookie" in schemes
    me = schema["paths"]["/api/v1/auth/me"]["get"]
    assert me["security"]
    assert me["responses"]["200"]["content"]["application/json"]["schema"]
    devices = schema["paths"]["/api/v1/phone/devices"]["get"]
    assert devices["security"]
    assert devices["responses"]["200"]["content"]["application/json"]["schema"]
    health = schema["paths"]["/health"]["get"]
    assert "security" not in health
    private_create = schema["paths"]["/api/v1/mailboxes/{mailbox_id}/private-schedules"]["post"]
    assert private_create["responses"]["200"]["content"]["application/json"]["schema"]
    untyped = 0
    operations = 0
    for path in schema["paths"].values():
        for method, operation in path.items():
            if method not in {"get", "post", "put", "patch", "delete"}:
                continue
            operations += 1
            success = operation.get("responses", {}).get("200") or {}
            content = success.get("content") or {}
            json_schema = (content.get("application/json") or {}).get("schema")
            other_schema = any((entry or {}).get("schema") for media, entry in content.items() if media != "application/json")
            if success and not json_schema and not other_schema:
                untyped += 1
    assert operations >= 200
    assert untyped == 0
    for path, operations_for_path in schema["paths"].items():
        for method, documented in operations_for_path.items():
            if method not in {"get", "post", "put", "patch", "delete"}:
                continue
            responses = documented.get("responses", {})
            assert responses, (method, path)
            if path.startswith("/api/v1/") and path not in {
                "/api/v1/auth/login", "/api/v1/auth/logout",
                "/api/v1/auth/bridge/start", "/api/v1/auth/bridge/poll",
                "/api/v1/email/tracking/{token}.gif",
            }:
                assert documented.get("security"), (method, path)


def test_upload_budget_is_configurable_but_still_bounded():
    config = Settings(
        database_url="postgresql+asyncpg://postgres@127.0.0.1/forge_test",
        secret_key="synthetic-qualification-" + "x" * 32,
        max_upload_bytes=49 * 1024 * 1024,
        _env_file=None,
    )
    assert config.max_upload_bytes == 49 * 1024 * 1024
    try:
        Settings(
            database_url="postgresql+asyncpg://postgres@127.0.0.1/forge_test",
            secret_key="synthetic-qualification-" + "x" * 32,
            max_upload_bytes=256 * 1024 * 1024 + 1,
            _env_file=None,
        )
        raise AssertionError("uploads above the absolute ceiling must be rejected")
    except Exception as exc:
        assert "256" in str(exc) or "cannot exceed" in str(exc).lower() or "max_upload" in str(exc).lower()


def test_call_control_phone_key_is_shared_and_stable():
    samples = ["", "  ", "+1 (415) 555-0100", "4155550100", "14155550100", None, 12]
    for sample in samples:
        assert _phone_key(sample) == _native_call_phone_key(sample) == call_control_phone_key(sample)
    assert call_control_phone_key("+1 (415) 555-0100") == "4155550100"


def test_documented_response_wrappers_match_live_handlers(api):
    """Exercise real API handlers and a disposable database, not schema-only checks."""
    from forge_backend.models import CallSession, LeadDocument, LeadSheet
    from test_chatgpt_openapi_success_contracts import _matches
    from test_master22_lead_management import new_lead, profile

    lead = new_lead(api)
    api.db.seed(
        LeadSheet(id="contract-sheet", name="Contract Sheet", created_by_user_id=owner),
        CallSession(id="contract-call", user_id=owner, device_id="dev-1",
                    remote_number="2125550123", state="ended"),
        LeadDocument(id="contract-document", lead_id=lead["id"], uploaded_by_user_id=owner,
                     object_key="synthetic/contract.pdf", original_name="contract.pdf",
                     display_name="Contract PDF", sha256="a" * 64),
    )
    paths = app.openapi()["paths"]
    lead_path = f"/api/v1/leads/{lead['external_id']}"

    def check(method, template, actual=None, **kwargs):
        response = api.client.request(method, actual or template, **kwargs)
        assert response.status_code == 200, (template, response.text)
        schema = paths[template][method]["responses"]["200"]["content"]["application/json"]["schema"]
        _matches(schema, response.json())
        return response.json()

    assert check("get", "/api/v1/lead-sheets")["sheets"]
    assert check("get", "/api/v1/communications/calls/sessions")["rows"]
    assert check("post", "/api/v1/communications/calls/{call_id}/end",
                 "/api/v1/communications/calls/contract-call/end")["call_id"] == "contract-call"
    assert check("put", "/api/v1/leads/{external_id}/profile", lead_path + "/profile",
                 json=profile(lead))["lead"]["company"] == "Updated Merchant"
    assert check("get", "/api/v1/leads/{external_id}/documents", lead_path + "/documents")["documents"]
    assert check("delete", "/api/v1/documents/{document_id}",
                 "/api/v1/documents/contract-document") == {"deleted": True}
    assert check("get", "/api/v1/leads/{external_id}/documents", lead_path + "/documents")["documents"] == []
