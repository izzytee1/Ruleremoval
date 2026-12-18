"""Eight shared-workspace distribution methods, with real revision conflicts."""
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select
from forge_backend.models import ActivityEvent, Lead, User
from test_routes_against_database import REP, owner, api  # noqa: F401


SECOND_REP = "second-rep"


def seeded(api, count=7):
    api.db.seed_identity(User(id=SECOND_REP, username="secondrep", email="secondrep@example.test", display_name="Second Rep", role="rep", active=True))
    api.db.seed(*(Lead(external_id=f"D-{i}", company_name=f"Merchant {i}", owner_user_id=owner, revision=1)
                  for i in range(1, count + 1)))
    return [f"D-{i}" for i in range(1, count + 1)]


def payload(ids, mode, **extra):
    return {"external_ids": ids, "mode": mode, "expected_revisions": {key: 1 for key in ids}, **extra}


@pytest.mark.parametrize("mode,options,expected", [
    ("single-rep", {"assignee_id": REP}, [REP] * 7),
    ("round-robin", {"assignee_ids": [REP, SECOND_REP]}, [REP, SECOND_REP, REP, SECOND_REP, REP, SECOND_REP, REP]),
    ("even-split", {"assignee_ids": [REP, SECOND_REP]}, [REP] * 4 + [SECOND_REP] * 3),
    ("odd-even", {"assignee_ids": [REP, SECOND_REP]}, [REP, SECOND_REP, REP, SECOND_REP, REP, SECOND_REP, REP]),
    ("number-range", {"ranges": [{"start": 1, "end": 3, "assignee_id": REP},
                                   {"start": 4, "end": 7, "assignee_id": SECOND_REP}]}, [REP] * 3 + [SECOND_REP] * 4),
    ("fixed-quantity", {"quantities": {REP: 2, SECOND_REP: 5}}, [REP] * 2 + [SECOND_REP] * 5),
    ("percentage-split", {"percentages": {REP: 50, SECOND_REP: 50}}, [REP] * 4 + [SECOND_REP] * 3),
    ("manual-remainder", {"manual_assignments": {"D-2": SECOND_REP, "D-5": SECOND_REP}, "remainder_assignee_id": REP},
     [REP, SECOND_REP, REP, REP, SECOND_REP, REP, REP]),
])
def test_distribution_modes(api, mode, options, expected):
    ids = seeded(api)
    request = payload(ids, mode, **options)
    response = api.client.post("/api/v1/leads/assign", json=request)
    assert response.status_code == 200, response.text
    assert response.json() == {"updated": 7, "mode": mode}
    owners = {row.external_id: row for row in api.all(select(Lead))}
    assert [owners[key].owner_user_id for key in ids] == expected
    assert all(owners[key].revision == 2 for key in ids)
    assert api.client.post("/api/v1/leads/assign", json=request).status_code == 409
    event = api.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "lead_assignment_changed"))
    assert event.metadata_json == {"mode": mode, "count": 7, "changed": 7}


@pytest.mark.parametrize("mode,options", [
    ("round-robin", {"assignee_ids": [REP, REP]}),
    ("even-split", {"assignee_ids": []}),
    ("odd-even", {"assignee_ids": [REP]}),
    ("number-range", {"ranges": [{"start": 1, "end": 4, "assignee_id": REP},
                                   {"start": 4, "end": 7, "assignee_id": SECOND_REP}]}),
    ("number-range", {"ranges": [{"start": 1, "end": 6, "assignee_id": REP}]}),
    ("fixed-quantity", {"quantities": {REP: 3, SECOND_REP: 3}}),
    ("percentage-split", {"percentages": {REP: 60, SECOND_REP: 30}}),
    ("manual-remainder", {"manual_assignments": {"D-1": REP}}),
])
def test_invalid_distribution_rolls_back(api, mode, options):
    ids = seeded(api)
    assert api.client.post("/api/v1/leads/assign", json=payload(ids, mode, **options)).status_code == 422
    assert all(row.owner_user_id == owner and row.revision == 1 for row in api.all(select(Lead)))
    assert api.count(ActivityEvent) == 0


def test_duplicate_lead_and_unavailable_member_rejected(api):
    ids = seeded(api, 2)
    api.db.seed(User(id="outside", username="outside", email="outside@example.test", display_name="Outside", role="rep", active=True))
    assert api.client.post("/api/v1/leads/assign", json=payload([ids[0], ids[0]], "even-split", assignee_ids=[REP])).status_code == 422
    assert api.client.post("/api/v1/leads/assign", json=payload(ids, "even-split", assignee_ids=[REP, "outside"])).status_code == 404
    assert api.client.post("/api/v1/leads/assign", json=payload(ids, "single-rep", assignee_id=REP, expected_revisions=None)).status_code == 409
    assert api.client.post("/api/v1/leads/assign", json=payload(ids, "unassign", assignee_id=REP)).status_code == 422
    assert api.client.post("/api/v1/leads/assign", json=payload(ids, "round-robin", round_robin_names=["Rep One", "Rep One"])).status_code == 422
    assert all(row.owner_user_id == owner for row in api.all(select(Lead)))


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_rep_can_distribute_shared_leads(api):
    ids = seeded(api, 2)
    response = api.client.post("/api/v1/leads/assign", json=payload(ids, "even-split", assignee_ids=[REP, SECOND_REP]))
    assert response.status_code == 200, response.text
    assert {row.owner_user_id for row in api.all(select(Lead))} == {REP, SECOND_REP}
    assert all(row.revision == 2 for row in api.all(select(Lead)))


def test_concurrent_revisions_prevent_lost_assignment(api):
    ids = seeded(api, 2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda target: api.client.post("/api/v1/leads/assign", json=payload(ids, "single-rep", assignee_id=target)), [REP, SECOND_REP]))
    assert sorted(response.status_code for response in responses) == [200, 409]
    owners = {row.owner_user_id for row in api.all(select(Lead))}
    assert owners in ({REP}, {SECOND_REP})
    assert all(row.revision == 2 for row in api.all(select(Lead)))


def test_no_op_does_not_increment_revision(api):
    ids = seeded(api, 2)
    response = api.client.post("/api/v1/leads/assign", json=payload(ids, "single-rep", assignee_id=owner))
    assert response.status_code == 200
    assert all(row.revision == 1 for row in api.all(select(Lead)))
