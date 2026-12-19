"""Runtime success/error checks for documented auth contracts on migrated PostgreSQL."""
import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from forge_backend.core.database import get_session_factory, set_request_context
from forge_backend.main import app


pytestmark = pytest.mark.skipif(
    not os.environ.get("IPHONELINK_TEST_POSTGRES_URL"),
    reason="disposable migrated PostgreSQL required",
)


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_auth_me_requires_session_and_matches_documented_error():
    with TestClient(app) as client:
        response = client.get("/api/v1/auth/me")
        assert response.status_code == 401
        assert response.json()["detail"]
        schema = app.openapi()["paths"]["/api/v1/auth/me"]["get"]
        assert schema["responses"]["401"]["content"]["application/json"]["schema"]["$ref"].endswith("ErrorDetail")


def test_health_and_ready_match_documented_success_schema():
    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert set(health.json()) == {"status", "service", "version"}
        schema = app.openapi()
        assert schema["paths"]["/health"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
        assert schema["paths"]["/ready"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
