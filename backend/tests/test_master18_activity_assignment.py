"""Master 18 contracts: real SQL expressions and locked service behavior; no live database."""
import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql

from forge_backend.api import ui_router as ui
from forge_backend.models import Lead, User
from forge_backend.services.lead_identity import (
    LeadRegistryAccessError, LeadRegistryOwnerError, resolve_owner_id, upsert_lead_registry,
)


def database(row=None):
    db = Mock(info={"organization_id": "tenant"})
    db.scalar = AsyncMock(return_value=row)
    db.execute = AsyncMock(return_value=Mock(all=Mock(return_value=[])))
    db.flush = AsyncMock()
    return db


def compile_sql(query):
    return query.compile(dialect=postgresql.dialect())


@pytest.mark.parametrize('role', ['rep', 'admin'])
def test_non_owner_cannot_filter_other_actors(role):
    db = database()
    with pytest.raises(HTTPException) as err:
        asyncio.run(ui.activity(User(id='rep',role=role), db, 100, actor='Other'))
    assert err.value.status_code == 403
    db.execute.assert_not_awaited()


def test_owner_filters_and_stable_pagination():
    db = database()
    start = datetime(2026,11,26,tzinfo=timezone.utc)
    end = datetime(2026,11,27,tzinfo=timezone.utc)
    assert asyncio.run(ui.activity(User(id='owner', role='owner'),db,101,100,'100%_done',start,end,'sms','lead','Rep')) == []
    compiled = compile_sql(db.execute.await_args.args[0]); sql = str(compiled)
    assert 'activity_events.occurred_at >=' in sql and 'activity_events.occurred_at <' in sql
    assert 'activity_events.id DESC' in sql and 'OFFSET' in sql and 'LIMIT' in sql
    assert 'ESCAPE' in sql and 'CASE' in sql and 'users.display_name' in sql
    assert '100/%/_done' in compiled.params.values() and 'sms' in compiled.params.values()
    assert start in compiled.params.values() and end in compiled.params.values()


@pytest.mark.parametrize('start,end', [(datetime(2026,11,26),None),(datetime(2026,11,27,tzinfo=timezone.utc),datetime(2026,11,26,tzinfo=timezone.utc))])
def test_invalid_dates_rejected_before_db(start,end):
    db = database()
    with pytest.raises(HTTPException) as err:
        asyncio.run(ui.activity(User(id='rep',role='rep'),db,100,start=start,end=end))
    assert err.value.status_code == 422
    db.execute.assert_not_awaited()


def test_owner_lookup_requires_unique_active_membership():
    db = database('rep-id')
    assert asyncio.run(resolve_owner_id(db,'Rep')) == 'rep-id'
    compiled=compile_sql(db.scalar.await_args.args[0]); sql=str(compiled)
    assert 'organization_memberships.organization_id' in sql and 'organization_memberships.active IS true' in sql
    assert 'HAVING count' in sql and 'tenant' in compiled.params.values()


def test_locked_registry_write_rejects_reassignment():
    lead=Lead(external_id='L', owner_user_id='other', company_name='Original')
    db=database(lead)
    with pytest.raises(LeadRegistryAccessError):
        asyncio.run(upsert_lead_registry(db,[{'external_id':'L','company':'Changed'}],'rep',owner_user_id_override='rep'))
    assert lead.company_name == 'Original' and lead.owner_user_id == 'other'
    assert 'FOR UPDATE' in str(compile_sql(db.scalar.await_args.args[0]))
    db.flush.assert_not_awaited()


def test_unresolved_import_owner_does_not_unassign_existing_lead():
    lead=Lead(external_id='L',owner_user_id='rep',status='new')
    db=database(); db.scalar.side_effect=[lead,None]
    with pytest.raises(LeadRegistryOwnerError):
        asyncio.run(upsert_lead_registry(db,[{'external_id':'L','owner':'Unknown'}],'owner'))
    assert lead.owner_user_id == 'rep'


def test_registry_preserves_original_contact_and_response_order():
    a = Lead(external_id='A', owner_user_id='rep', status='new', revision=2)
    z = Lead(external_id='Z', owner_user_id='rep', status='new', revision=2)
    db = database(); db.scalar.side_effect=[z,a]
    result = asyncio.run(upsert_lead_registry(db,[{'external_id':'Z'},{'external_id':'A'}],'rep',owner_user_id_override='rep'))
    assert result == [z,a]
    calls = db.scalar.await_args_list
    assert 'Z' in compile_sql(calls[0].args[0]).params.values()
    assert 'A' in compile_sql(calls[1].args[0]).params.values()


def test_registry_denial_rolls_back_batch(monkeypatch):
    from forge_backend.api import router
    db = database(); db.rollback=AsyncMock(); db.commit=AsyncMock(); db.scalars=AsyncMock()
    monkeypatch.setattr(router,'upsert_lead_registry',AsyncMock(side_effect=LeadRegistryAccessError('Denied')))
    with pytest.raises(HTTPException) as err:
        asyncio.run(router.lead_registry_sync(router.LeadRegistrySyncIn(leads=[{'external_id':'L'}]),User(id='rep',role='rep'),db))
    assert err.value.status_code==403
    db.rollback.assert_awaited_once(); db.commit.assert_not_awaited()
    assert "ORDER BY leads.id FOR UPDATE" in str(compile_sql(db.scalars.await_args.args[0]))


def test_sending_policy_stale_write_denied_under_lock():
    from forge_backend.api import router
    from forge_backend.models import SendingPolicy
    policy=SendingPolicy(id='default',sms_daily_limit_per_device=100,updated_at=datetime(2026,11,27,tzinfo=timezone.utc))
    db=database(); db.get=AsyncMock(return_value=policy); db.commit=AsyncMock()
    with pytest.raises(HTTPException) as err:
        asyncio.run(router.update_sending_policy(router.SendingPolicyIn(sms_daily_limit_per_device=25,expected_updated_at=datetime(2026,11,26,tzinfo=timezone.utc)),User(id='owner',role='owner'),db))
    assert err.value.status_code==409 and policy.sms_daily_limit_per_device==100
    assert db.get.await_args.kwargs == {'with_for_update':True,'populate_existing':True}
    db.commit.assert_not_awaited(); db.add.assert_not_called()


def test_sending_policy_only_changes_requested_fields_and_audits():
    from forge_backend.api import router
    from forge_backend.models import SendingPolicy
    stamp=datetime(2026,11,26,tzinfo=timezone.utc)
    policy=SendingPolicy(id='default',sms_daily_limit_per_device=100,email_daily_limit_per_mailbox=200,lead_cooldown_hours=0,blast_repeat_hours=0,sms_blast_approval_required=True,email_blast_approval_required=True,updated_at=stamp)
    db=database(); db.get=AsyncMock(return_value=policy); db.commit=AsyncMock()
    result=asyncio.run(router.update_sending_policy(router.SendingPolicyIn(sms_daily_limit_per_device=25,expected_updated_at=stamp),User(id='owner',role='owner'),db))
    assert result['sms_daily_limit_per_device']==25 and result['email_daily_limit_per_mailbox']==200
    assert db.add.call_args.args[0].metadata_json=={'sms_daily_limit_per_device':25}
    db.commit.assert_awaited_once()


def test_sending_policy_noop_does_not_change_revision_or_audit():
    from forge_backend.api import router
    from forge_backend.models import SendingPolicy
    stamp=datetime(2026,11,26,tzinfo=timezone.utc)
    policy=SendingPolicy(id='default',sms_daily_limit_per_device=100,updated_at=stamp)
    db=database(); db.get=AsyncMock(return_value=policy); db.commit=AsyncMock()
    result=asyncio.run(router.update_sending_policy(router.SendingPolicyIn(sms_daily_limit_per_device=100,expected_updated_at=stamp),User(id='owner',role='owner'),db))
    assert result['updated_at']==stamp.isoformat(); db.add.assert_not_called(); db.commit.assert_awaited_once()
