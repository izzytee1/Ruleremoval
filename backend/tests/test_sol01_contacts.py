"""Contact mutations use real route authorization, SQL constraints and revision checks."""
import pytest
from sqlalchemy import select
from forge_backend.models import ActivityEvent, EmailOptOut, Lead, LeadContactIdentity, SmsOptOut
from test_routes_against_database import REP, owner, api  # noqa: F401


def lead_record(api, external_id="contacts"):
    api.db.seed(Lead(external_id=external_id, company_name="Merchant", owner_user_id=REP, revision=1))
    return f"/api/v1/leads/{external_id}/contacts"


def contact(revision=1, **changes):
    return {"expected_revision": revision, "kind": "phone", "value": "2125550123", "phone_type": "mobile", **changes}


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_add_multiple_contacts_and_primary_selection(api):
    url = lead_record(api)
    first = api.client.post(url, json=contact())
    assert first.status_code == 200, first.text
    row = first.json()["lead"]
    assert row["revision"] == 2
    assert row["contacts"][0]["is_primary"] is True
    assert row["contacts"][0]["value"] == "+12125550123"
    second = api.client.post(url, json=contact(2, value="(646) 555-0144", phone_type="landline", is_primary=True))
    assert second.status_code == 200, second.text
    values = {c["value"]: c for c in second.json()["lead"]["contacts"]}
    assert len(values) == 2 and values["+16465550144"]["is_primary"] is True
    assert values["+12125550123"]["is_primary"] is False
    third = api.client.post(url, json=contact(3, kind="email", value="JANE@Example.com", phone_type=""))
    assert third.status_code == 200, third.text
    assert third.json()["lead"]["contacts"][-1]["is_primary"] is True
    assert api.client.post(url, json=contact(4, value="12125550123")).status_code == 409
    assert api.client.post(url, json=contact(4, value="123")).status_code == 422
    assert api.client.post(url, json=contact(4, kind="email", value="bad", phone_type="")).status_code == 422
    assert api.client.post(url, json=contact(1, value="6465550155")).status_code == 409
    assert len(api.all(select(ActivityEvent).where(ActivityEvent.event_type == "lead_contact_added"))) == 3


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_edit_preserves_opt_outs_and_delete_reassigns_primary(api):
    url = lead_record(api)
    api.db.seed(SmsOptOut(phone_number="+12125550123", source="test"), EmailOptOut(email_address="jane@example.com", source="test"))
    first = api.client.post(url, json=contact()).json()["lead"]
    first_id = first["contacts"][0]["id"]
    second = api.client.post(url, json=contact(2, value="6465550144", phone_type="landline")).json()["lead"]
    second_id = second["contacts"][1]["id"]
    edited = api.client.put(f"{url}/{second_id}", json=contact(3, value="6465550155", phone_type="mobile", is_primary=True))
    assert edited.status_code == 200, edited.text
    assert edited.json()["lead"]["revision"] == 4
    assert api.client.put(f"{url}/{second_id}", json=contact(3, value="6465550156", is_primary=True)).status_code == 409
    assert api.client.put(f"{url}/{second_id}", json=contact(4, value="2125550123", is_primary=True)).status_code == 409
    deleted = api.client.request("DELETE", f"{url}/{second_id}", json={"expected_revision": 4})
    assert deleted.status_code == 200, deleted.text
    remaining = deleted.json()["lead"]["contacts"]
    assert len(remaining) == 1 and remaining[0]["id"] == first_id and remaining[0]["is_primary"]
    assert api.client.request("DELETE", f"{url}/{second_id}", json={"expected_revision": 5}).status_code == 404
    assert api.scalar(select(SmsOptOut).where(SmsOptOut.phone_number == "+12125550123"))
    assert api.scalar(select(EmailOptOut).where(EmailOptOut.email_address == "jane@example.com"))
    assert len(api.all(select(ActivityEvent).where(ActivityEvent.event_type == "lead_contact_updated"))) == 1
    assert len(api.all(select(ActivityEvent).where(ActivityEvent.event_type == "lead_contact_deleted"))) == 1


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_rep_cannot_mutate_other_lead_or_contact(api):
    url = lead_record(api)
    other = lead_record(api, "other")
    api.db.seed(LeadContactIdentity(id="other-contact", lead_id=api.scalar(select(Lead).where(Lead.external_id == "other")).id,
                                    kind="email", normalized_value="other@example.com", display_value="other@example.com"))
    from dbfixtures import TEST_ORGANIZATION
    from forge_backend.models import Organization
    api.db.seed(Lead(external_id="private", company_name="Private", owner_user_id=owner, revision=1))
    # Retained Rule 8 / Target 20: shared by default (200), hidden when owner_leads_private is ON (404).
    async def protect(session):
        org = await session.get(Organization, TEST_ORGANIZATION)
        org.owner_leads_private = True
        await session.commit()
    api.db.run(protect)
    assert api.client.post("/api/v1/leads/private/contacts", json=contact()).status_code == 404
    assert api.client.put(f"{url}/other-contact", json=contact()).status_code == 404
    assert api.client.request("DELETE", f"{url}/other-contact", json={"expected_revision": 1}).status_code == 404
    assert api.client.post(url, json=contact()).status_code == 200
    assert api.client.post(other, json=contact(1, value="2125550123")).status_code == 409


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_email_edit_and_delete_preserve_suppression(api):
    url = lead_record(api)
    api.db.seed(EmailOptOut(email_address="blocked@example.com", source="test"))
    added = api.client.post(url, json=contact(kind="email", value="blocked@example.com", phone_type=""))
    assert added.status_code == 200, added.text
    identity_id = added.json()["lead"]["contacts"][0]["id"]
    assert api.client.post(url, json=contact(2, kind="email", value="blocked@example.com", phone_type="")).status_code == 409
    edited = api.client.put(f"{url}/{identity_id}", json=contact(2, kind="email", value="new@example.com", phone_type="", is_primary=True))
    assert edited.status_code == 200, edited.text
    assert edited.json()["lead"]["contacts"][0]["value"] == "new@example.com"
    assert api.scalar(select(EmailOptOut).where(EmailOptOut.email_address == "blocked@example.com"))
    deleted = api.client.request("DELETE", f"{url}/{identity_id}", json={"expected_revision": 3})
    assert deleted.status_code == 200 and deleted.json()["lead"]["contacts"] == []
    assert api.scalar(select(EmailOptOut).where(EmailOptOut.email_address == "blocked@example.com"))


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_informational_invalid_flag_does_not_create_false_unsubscribe_on_contact_replacement(api):
    url = lead_record(api)
    created = api.client.post(url, json=contact(kind="email", value="bad@example.com", phone_type="")).json()["lead"]
    identity_id = created["contacts"][0]["id"]
    async def mark_invalid(session):
        identity = await session.get(LeadContactIdentity, identity_id)
        identity.invalid = True
        await session.commit()
    api.db.run(mark_invalid)
    updated = api.client.put(f"{url}/{identity_id}", json=contact(2, kind="email", value="good@example.com", phone_type="", is_primary=True))
    assert updated.status_code == 200, updated.text
    assert api.scalar(select(EmailOptOut).where(EmailOptOut.email_address == "bad@example.com")) is None
    added = api.client.post(url, json=contact(3, kind="email", value="bad@example.com", phone_type=""))
    assert added.status_code == 200
    assert api.scalar(select(EmailOptOut).where(EmailOptOut.email_address == "bad@example.com")) is None
