"""Success and error contracts against disposable migrated PostgreSQL."""
import os
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from forge_backend.core.database import db_session
from forge_backend.core.security import hash_password
from forge_backend.main import app
from forge_backend.models import Organization, OrganizationMembership, Role, User

pytestmark = pytest.mark.skipif(
    not os.environ.get("IPHONELINK_TEST_POSTGRES_URL"),
    reason="disposable migrated PostgreSQL required",
)

OWNER = "contract-owner"
PASSWORD = "synthetic-contract-password"
ORG = "contract-org"


def _matches(schema: dict, value) -> None:
    if not schema:
        return
    expected = schema.get("type")
    if isinstance(expected, list):
        if value is None and "null" in expected:
            return
        expected = next(item for item in expected if item != "null")
    if expected == "object":
        assert isinstance(value, dict)
        for key in schema.get("required", []):
            assert key in value, key
        for key, child in schema.get("properties", {}).items():
            if key in value:
                _matches(child, value[key])
    elif expected == "array":
        assert isinstance(value, list)
        item = schema.get("items") or {}
        for row in value:
            _matches(item, row)
    elif expected == "string":
        assert isinstance(value, str)
    elif expected == "integer":
        assert isinstance(value, int) and not isinstance(value, bool)
    elif expected == "boolean":
        assert isinstance(value, bool)
    elif expected == "number":
        assert isinstance(value, (int, float)) and not isinstance(value, bool)


def _runtime_url() -> str:
    raw = os.environ["IPHONELINK_TEST_POSTGRES_URL"]
    return raw.replace("postgresql://", "postgresql+asyncpg://", 1)


@pytest.fixture
def migrated_session():
    import asyncio

    engine = create_async_engine(_runtime_url(), poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False, info={"organization_id": ORG})

    async def prepare():
        async with factory() as session:
            if await session.get(Organization, ORG) is None:
                session.add(Organization(id=ORG, name="Contract Org", slug="contract-org", active=True))
                await session.flush()
            if await session.get(Role, "contract-owner-role") is None:
                session.add(Role(id="contract-owner-role", organization_id=ORG, name="owner", system_name="owner"))
                await session.flush()
            if await session.get(User, OWNER) is None:
                session.add(User(id=OWNER, username=OWNER, email="contract-owner@example.test",
                                 display_name="Contract Owner", role="owner", active=True,
                                 password_hash=hash_password(PASSWORD)))
                await session.flush()
            if await session.get(OrganizationMembership, (ORG, OWNER)) is None:
                session.add(OrganizationMembership(organization_id=ORG, user_id=OWNER,
                                                   role_id="contract-owner-role", active=True))
            await session.commit()

    asyncio.run(prepare())

    async def override():
        async with factory() as session:
            yield session

    previous = app.dependency_overrides.get(db_session)
    app.dependency_overrides[db_session] = override
    try:
        yield
    finally:
        if previous is None:
            app.dependency_overrides.pop(db_session, None)
        else:
            app.dependency_overrides[db_session] = previous
        asyncio.run(engine.dispose())


def test_documented_success_and_error_contracts_on_migrated_postgres(migrated_session):
    documented = app.openapi()["paths"]
    with TestClient(app) as client:
        denied = client.get("/api/v1/auth/me")
        assert denied.status_code == 401
        assert denied.json()["detail"]
        login = client.post("/api/v1/auth/login", json={"username": OWNER, "password": PASSWORD})
        assert login.status_code == 200, login.text
        _matches(documented["/api/v1/auth/login"]["post"]["responses"]["200"]["content"]["application/json"]["schema"], login.json())
        headers = {"Authorization": f"Bearer {login.json()['token']}"}
        for method, path in (
            ("get", "/api/v1/auth/me"),
            ("get", "/api/v1/current-user"),
            ("get", "/api/v1/users"),
            ("get", "/api/v1/templates"),
            ("get", "/api/v1/leads"),
            ("get", "/api/v1/notifications"),
            ("get", "/api/v1/ui/email/accounts"),
            ("get", "/api/v1/command/reps"),
        ):
            response = client.request(method, path, headers=headers)
            assert response.status_code == 200, (path, response.status_code, response.text)
            declared = documented[path][method]["responses"]["200"]["content"]["application/json"]["schema"]
            _matches(declared, response.json())
        missing = client.get("/api/v1/scanner/jobs/missing-job", headers=headers)
        assert missing.status_code in {403, 404}
        assert missing.json()["detail"]
        created = client.post("/api/v1/scanner/jobs", headers=headers, json={})
        assert created.status_code == 201, created.text
        _matches(documented["/api/v1/scanner/jobs"]["post"]["responses"]["201"]["content"]["application/json"]["schema"], created.json())
        job_id = created.json()["job"]["id"]
        listed = client.get(f"/api/v1/scanner/jobs/{job_id}", headers=headers)
        assert listed.status_code == 200
        _matches(documented["/api/v1/scanner/jobs/{job_id}"]["get"]["responses"]["200"]["content"]["application/json"]["schema"], listed.json())
        lead = client.post("/api/v1/leads", headers=headers, json={
            "request_id": str(uuid4()),
            "company": "Synthetic Contract Co", "name": "Casey",
            "email": f"casey-{uuid4().hex[:8]}@example.test",
        })
        assert lead.status_code in {200, 201}, lead.text
        _matches(documented["/api/v1/leads"]["post"]["responses"]["200"]["content"]["application/json"]["schema"], lead.json())
        assert "lead" in lead.json()
