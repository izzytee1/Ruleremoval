"""Manual lead creation uses the real route/database harness, with no provider sends."""
import pytest
from sqlalchemy import select
from forge_backend.models import Lead
from test_routes_against_database import REP, api  # noqa: F401


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_manual_lead_creation_is_owned_and_retry_never_overwrites(api):
    payload = {"request_id": "00000000-0000-4000-8000-000000000001",
               "company": "  New merchant  ", "name": "Jane Doe", "phone": "(212) 555-0100",
               "email": "JANE@EXAMPLE.COM", "bank_name": "Bank", "revenue_amount": 0}
    response = api.client.post("/api/v1/leads", json=payload)
    assert response.status_code == 200, response.text
    lead = response.json()["lead"]
    assert lead["external_id"] == "manual-" + payload["request_id"]
    assert lead["owner_user_id"] == REP and lead["company"] == "New merchant"
    assert lead["revenue_amount"] == 0 and lead["status"] == "new"
    assert {c["value"] for c in lead["contacts"]} == {"+12125550100", "jane@example.com"}
    assert all(c["phone_type"] != "mobile" for c in lead["contacts"])
    payload["company"] = "Do not overwrite"
    assert api.client.post("/api/v1/leads", json=payload).status_code == 409
    stored = api.scalar(select(Lead).where(Lead.external_id == lead["external_id"]))
    assert stored.company_name == "New merchant"
    payload["request_id"] = "00000000-0000-4000-8000-000000000002"
    assert api.client.post("/api/v1/leads", json=payload).status_code == 409
    assert api.scalar(select(Lead).where(Lead.external_id == "manual-" + payload["request_id"])) is None


@pytest.mark.parametrize("values", [{"company": "   "}, {"phone": "123"}, {"email": "bad email"}, {"revenue_amount": -1}])
def test_manual_lead_rejects_invalid_fields(api, values):
    payload = {"request_id": "00000000-0000-4000-8000-000000000003", "company": "Merchant", **values}
    assert api.client.post("/api/v1/leads", json=payload).status_code == 422
    assert api.scalar(select(Lead).where(Lead.external_id == "manual-" + payload["request_id"])) is None
