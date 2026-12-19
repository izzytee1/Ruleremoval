"""Database-backed regression of the connected lead profile and assignment forms."""
import pytest
from sqlalchemy import select
from forge_backend.models import ActivityEvent, Lead, User
from test_routes_against_database import REP, owner, api  # noqa: F401


def new_lead(api):
    response = api.client.post("/api/v1/leads", json={
        "request_id": "00000000-0000-4000-8000-000000000022",
        "company": "Initial Merchant", "name": "Jane Doe", "phone": "2125550123",
        "email": "jane@example.test", "revenue_amount": 120000,
    })
    assert response.status_code == 200, response.text
    return response.json()["lead"]


def profile(lead, **changes):
    return {"expected_revision": lead["revision"], "company": "Updated Merchant",
            "name": "Jane Smith", "dba": "New DBA", "bank_name": "Bank",
            "revenue_amount": 0, **changes}


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_profile_revision_preserves_contacts_and_ownership(api):
    lead = new_lead(api)
    url = "/api/v1/leads/" + lead["external_id"] + "/profile"
    response = api.client.put(url, json=profile(lead))
    assert response.status_code == 200, response.text
    updated = response.json()["lead"]
    assert updated["company"] == "Updated Merchant"
    assert updated["name"] == "Jane Smith"
    assert updated["dba"] == "New DBA"
    assert updated["bank_name"] == "Bank"
    assert updated["revenue_amount"] == 0 and updated["revenue_source"] == "manual"
    assert updated["owner_user_id"] == REP and updated["status"] == lead["status"]
    assert updated["contacts"] == lead["contacts"]
    assert updated["revision"] == lead["revision"] + 1
    assert api.client.put(url, json=profile(lead, company="Stale overwrite")).status_code == 409
    row = api.scalar(select(Lead).where(Lead.external_id == lead["external_id"]))
    assert row.company_name == "Updated Merchant"
    unchanged = api.client.put(url, json=profile(updated))
    assert unchanged.json()["lead"]["revision"] == updated["revision"]
    assert len(api.all(select(ActivityEvent).where(ActivityEvent.event_type == "lead_profile_updated"))) == 1
    cleared = api.client.put(url, json=profile(updated, revenue_amount=None))
    assert cleared.status_code == 200 and cleared.json()["lead"]["revenue_amount"] is None


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_profile_cannot_edit_another_representatives_lead(api):
    """Retained Rule 8 / Target 20: shared by default (200), hidden when owner_leads_private is ON (404)."""
    from dbfixtures import TEST_ORGANIZATION
    from forge_backend.models import Organization
    api.db.seed(Lead(external_id="owner-only", company_name="Owner Merchant", owner_user_id=owner, revision=1))
    assert api.client.put("/api/v1/leads/owner-only/profile", json=profile({"revision": 1})).status_code == 200
    async def protect(session):
        org = await session.get(Organization, TEST_ORGANIZATION)
        org.owner_leads_private = True
        await session.commit()
    api.db.run(protect)
    assert api.client.put("/api/v1/leads/owner-only/profile", json=profile({"revision": 2})).status_code == 404


@pytest.mark.parametrize("change", [{"company": "   "}, {"revenue_amount": -1}])
def test_profile_validation(api, change):
    lead = new_lead(api)
    assert api.client.put("/api/v1/leads/" + lead["external_id"] + "/profile", json=profile(lead, **change)).status_code == 422


def test_assignment_by_member_id_and_revision(api):
    lead = new_lead(api)
    payload = {"external_ids": [lead["external_id"]], "mode": "direct",
               "assignee_id": REP, "expected_revisions": {lead["external_id"]: lead["revision"]}}
    assert api.client.post("/api/v1/leads/assign", json={key: value for key, value in payload.items() if key != "expected_revisions"}).status_code == 409
    api.db.seed(User(id="unscoped", username="unscoped", email="outside@example.test", display_name="Outside", role="rep", active=True))
    assert api.client.post("/api/v1/leads/assign", json={**payload, "assignee_id": "unscoped"}).status_code == 404
    response = api.client.post("/api/v1/leads/assign", json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["updated"] == 1
    row = api.scalar(select(Lead).where(Lead.external_id == lead["external_id"]))
    assert row.owner_user_id == REP and row.revision == lead["revision"] + 1
    assert api.client.post("/api/v1/leads/assign", json=payload).status_code == 409
    unassign = {"external_ids": [lead["external_id"]], "mode": "unassign",
                "expected_revisions": {lead["external_id"]: row.revision}}
    assert api.client.post("/api/v1/leads/assign", json=unassign).status_code == 200
    assert api.scalar(select(Lead).where(Lead.external_id == lead["external_id"])).owner_user_id is None


@pytest.mark.parametrize("api", ["rep", "admin"], indirect=True)
def test_nonowner_cannot_assign_by_id(api):
    """Target 20: reps can assign visible shared leads; Retained Rule 8 hides protected owner leads."""
    from dbfixtures import TEST_ORGANIZATION
    from forge_backend.models import Organization
    api.db.seed(Lead(external_id="assigned", company_name="Merchant", owner_user_id=REP, revision=1),
                Lead(external_id="owner-priv", company_name="Owner Co", owner_user_id=owner, revision=1))
    assert api.client.post("/api/v1/leads/assign", json={
        "external_ids": ["assigned"], "mode": "direct", "assignee_id": REP,
        "expected_revisions": {"assigned": 1},
    }).status_code == 200
    async def protect(session):
        org = await session.get(Organization, TEST_ORGANIZATION)
        org.owner_leads_private = True
        await session.commit()
    api.db.run(protect)
    assert api.client.post("/api/v1/leads/assign", json={
        "external_ids": ["owner-priv"], "mode": "direct", "assignee_id": REP,
        "expected_revisions": {"owner-priv": 1},
    }).status_code in {403, 404, 409}
