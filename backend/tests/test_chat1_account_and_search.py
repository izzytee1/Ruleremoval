"""Real SQL expressions and account mutations in an isolated synchronous SQLite fixture.
The async adapter and RLS function are test-only; PostgreSQL qualification is separate.
"""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from fastapi import HTTPException, Response
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from forge_backend.api import account_settings as accounts
from forge_backend.services import account_management
from forge_backend.core.security import verify_password
from forge_backend.models import User, Role, Organization, OrganizationMembership, CrmSession, ActivityEvent, Lead, LeadContactIdentity
from forge_backend.services.lead_filters import LeadFilters, filtered_leads


@pytest.fixture
def workspace(monkeypatch):
    engine = create_engine('sqlite:///:memory:')
    for model in (User, Organization, Role, OrganizationMembership, CrmSession, ActivityEvent, Lead, LeadContactIdentity):
        model.__table__.create(engine)
    with Session(engine, expire_on_commit=False) as db:
        owner = User(id='ben', username='ben', email='ben@example.test', display_name='Ben', role='owner', active=True)
        db.add_all([owner, Organization(id='org',name='Team',slug='team'), Role(id='owner-role',organization_id='org',name='Owner',system_name='owner'), Role(id='rep-role',organization_id='org',name='Representative',system_name='rep')])
        db.add(OrganizationMembership(organization_id='org', user_id='ben',role_id='owner-role'))
        db.commit()
        owner._forge_organization_id='org'; owner._forge_session=object()
        adapter=SimpleNamespace(**{name:AsyncMock(side_effect=getattr(db,name)) for name in ('execute','scalar','scalars','flush','commit','rollback','get')}, add=db.add)
        context=AsyncMock()
        monkeypatch.setattr(accounts,'set_request_context',context)
        monkeypatch.setattr(account_management,'set_request_context',context)
        yield db,adapter,owner
    engine.dispose()


def test_direct_account_management_revokes_sessions_and_personal_permission(workspace,monkeypatch):
    db,adapter,owner=workspace
    revoke=AsyncMock()
    monkeypatch.setattr(accounts,'clear_personal_mailbox_credentials',revoke)
    data=accounts.UserCreateIn(username='REP',email='rep@example.test',display_name='Representative',password='rep-password-123')
    created=asyncio.run(accounts.create_user(data,Response(),owner,adapter))
    uid=created['id']; user=db.get(User,uid); membership=db.get(OrganizationMembership,('org',uid))
    assert user.role=='rep' and membership.role_id=='rep-role'
    assert verify_password('rep-password-123',user.password_hash)
    assert 'password' not in created and not membership.personal_email_allowed
    membership.personal_email_allowed=True
    db.add(CrmSession(id='old-session',user_id=uid,expires_at=datetime.now(timezone.utc)+timedelta(hours=1)))
    db.commit()
    asyncio.run(accounts.reset_user_password(uid,accounts.PasswordResetIn(password='replacement-password'),Response(),owner,adapter))
    assert verify_password('replacement-password',user.password_hash)
    assert not verify_password('rep-password-123',user.password_hash)
    assert user.token_version==1 and db.get(CrmSession,'old-session').revoked_at is not None
    assert not membership.personal_email_allowed
    revoke.assert_awaited_once_with(adapter,uid)
    assert all(event.actor_user_id=='ben' for event in db.scalars(select(ActivityEvent)))
    asyncio.run(accounts.set_account_state(uid,accounts.AccountStateIn(active=False),owner,adapter))
    assert not user.active
    asyncio.run(accounts.set_account_state(uid,accounts.AccountStateIn(active=True),owner,adapter))
    assert user.active
    with pytest.raises(HTTPException) as duplicate:
        asyncio.run(accounts.create_user(data,Response(),owner,adapter))
    assert duplicate.value.status_code==409


def test_representative_cannot_administer_accounts():
    with pytest.raises(HTTPException) as denied:
        asyncio.run(accounts.account_owner(SimpleNamespace(role='rep',_forge_session=object())))
    assert denied.value.status_code==403


def test_individual_shared_search_not_full_owner_sheet(workspace):
    db,_,owner=workspace
    rep=SimpleNamespace(id='rep',role='rep',_forge_organization_id='org')
    db.add_all([Lead(id='a',external_id='A',owner_user_id='ben',company_name='Acme Plumbing',sheet_name='Ben'), Lead(id='b',external_id='B',owner_user_id='ben',company_name='Acme Electric',sheet_name='Ben'),Lead(id='c',external_id='C',owner_user_id='rep',company_name='Acme Roofing',sheet_name='Rep')])
    db.commit()
    def ids(criteria,**kw): return {row.id for row in db.scalars(filtered_leads(rep,criteria,**kw))}
    assert ids(LeadFilters(q='Acme'))=={'c'}
    assert ids(LeadFilters(q='Acme Plumbing'))=={'a'}
    assert ids(LeadFilters(q='Acme Plumbing'),export=True)==set()
    assert ids(LeadFilters(q='Acme'),campaign=True)=={'a','b','c'}
    assert ids(LeadFilters(sheet='Ben'))==set()
    db.get(Organization,'org').owner_leads_private=True;db.commit()
    assert ids(LeadFilters(q='Acme Plumbing'))==set()
    assert ids(LeadFilters(q='Acme'),campaign=True)=={'c'}
