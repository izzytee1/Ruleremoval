"""Exercise the review service and actual SQL queries on an isolated local database.
This does not substitute for the PostgreSQL RLS integration gate.
"""
import asyncio
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from forge_backend.api import scanner_router
from forge_backend.models import McaLearningEvent, Organization, User
from forge_backend.services.mca_learning import LearningDecision, active_rules


class LocalSession:
    def __init__(self, session): self.session = session
    async def scalar(self, query): return self.session.scalar(query)
    async def scalars(self, query): return self.session.scalars(query)
    def add(self, obj): self.session.add(obj)
    async def commit(self): self.session.commit()
    async def rollback(self): self.session.rollback()


@pytest.fixture
def local_db(tmp_path):
    engine = create_engine(f'sqlite:///{tmp_path / "learning.sqlite"}')
    for table in (Organization.__table__, User.__table__, McaLearningEvent.__table__): table.create(engine)
    with Session(engine, expire_on_commit=False) as session:
        yield LocalSession(session)
    engine.dispose()


def decision(**changes):
    return LearningDecision(**dict({'originator_name':'Test ACH Company','originator_id':'882653807 A','decision':'confirmed_mca','funder_name':'Test Funding','reviewed':True}, **changes))


@pytest.mark.parametrize('changes', [{'reviewed':False},{'originator_id':'12345'},{'originator_id':'XXXXXXXXXX'},{'originator_id':'12345678901'},{'originator_name':'12345'},{'funder_name':''},{'decision':'revoked'},{'decision':'automatic'}])
def test_invalid_decisions_rejected(changes):
    with pytest.raises(ValidationError): decision(**changes)


def test_durable_revision_history_tenant_isolation_and_revoke(local_db):
    a=SimpleNamespace(id='reviewer-a',_forge_organization_id='org-a')
    b=SimpleNamespace(id='reviewer-b',_forge_organization_id='org-b')
    async def flow():
        saved=await scanner_router.save_mca_learning(decision(),a,local_db)
        assert saved['revision']==1 and saved['originator_id']=='882653807A'
        assert saved['originator_name']=='test ach company'
        assert await active_rules(local_db,'org-b')==[]
        await scanner_router.save_mca_learning(decision(decision='rejected_mca'),b,local_db)
        assert (await active_rules(local_db,'org-b'))[0]['decision']=='rejected_mca'
        with pytest.raises(HTTPException) as exc: await scanner_router.save_mca_learning(decision(),a,local_db)
        assert exc.value.status_code==409
        await scanner_router.save_mca_learning(decision(decision='rejected_mca',expected_revision=1),a,local_db)
        assert (await active_rules(local_db,'org-a'))[0]['decision']=='rejected_mca'
        await scanner_router.save_mca_learning(decision(decision='revoked',expected_revision=2),a,local_db)
        assert await active_rules(local_db,'org-a')==[]
        snapshot=await scanner_router.list_mca_learning(a,local_db)
        assert len(snapshot['history'])==3 and snapshot['revoked'][0]['revision']==3
        assert all(x['reviewed_by']=='reviewer-a' for x in snapshot['history'])
        await scanner_router.save_mca_learning(decision(expected_revision=3),a,local_db)
        assert (await active_rules(local_db,'org-a'))[0]['revision']==4
        assert len(local_db.session.scalars(select(McaLearningEvent)).all())==5
        local_db.session.expire_all()
        assert (await active_rules(local_db,'org-a'))[0]['decision']=='confirmed_mca'
    asyncio.run(flow())


def test_revoked_learning_list_has_no_old_fixed_cap(local_db):
    actor = SimpleNamespace(id="reviewer-a", _forge_organization_id="org-a")
    local_db.session.add_all([
        McaLearningEvent(organization_id="org-a", originator_name=f"revoked company {i:04d}",
                         originator_id=f"R{i:09d}", revision=1, decision="revoked",
                         funder_name="", reviewed_by_user_id=actor.id)
        for i in range(2001)
    ])
    local_db.session.commit()
    snapshot = asyncio.run(scanner_router.list_mca_learning(actor, local_db))
    assert len(snapshot["revoked"]) == 2001
    assert snapshot["rules"] == []


def test_review_routes_require_current_authenticated_member():
    from forge_backend.api.dependencies import current_user
    routes = [route for route in scanner_router.router.routes if route.path.endswith("/mca-learning")]
    assert len(routes) == 2
    assert all(current_user in {dependency.call for dependency in route.dependant.dependencies} for route in routes)


def test_learning_does_not_stop_at_previous_fixed_limit(local_db):
    actor = SimpleNamespace(id="reviewer-a", _forge_organization_id="org-a")
    local_db.session.add_all([
        McaLearningEvent(organization_id="org-a", originator_name=f"verified company {i:04d}",
                         originator_id=f"A{i:09d}", revision=1, decision="rejected_mca",
                         funder_name="", reviewed_by_user_id=actor.id)
        for i in range(2000)
    ])
    local_db.session.commit()

    async def flow():
        saved = await scanner_router.save_mca_learning(decision(), actor, local_db)
        rules = await active_rules(local_db, "org-a")
        assert len(rules) == 2001
        assert any(rule["originator_id"] == saved["originator_id"] for rule in rules)
        assert await active_rules(local_db, "org-b") == []
        await scanner_router.save_mca_learning(decision(decision="revoked", expected_revision=1), actor, local_db)
        assert len(await active_rules(local_db, "org-a")) == 2000
    asyncio.run(flow())
