"""Regression for shared phones, scanner jobs and lead visibility. No real providers."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from forge_backend.api import phone_router
from forge_backend.models import (User, Organization, Role, OrganizationMembership, Lead,
    LeadContactIdentity, LeadDocument, ScanJob, ScanCompanyResult, ScanDocument)
from forge_backend.services import phone_engine, campaign_engine
from forge_backend.services.bridge_registry import phone_bridges
from forge_backend.services.lead_access import hidden_phone_numbers, phone_row_visible
from forge_backend.services.scanner_authorization import scanner_job_scope
from forge_backend.core.tenant_context import set_current_organization


def principal(id, role='rep'):
    return SimpleNamespace(id=id, role=role, _forge_organization_id='org')


def test_shared_scanner_jobs_follow_linked_and_unlinked_hidden_leads():
    engine = create_engine('sqlite:///:memory:')
    try:
        for model in (User, Organization, Role, OrganizationMembership, Lead, LeadDocument, ScanJob, ScanCompanyResult, ScanDocument):
            model.__table__.create(engine)
        with Session(engine) as db:
            db.add(Organization(id='org', name='Synthetic', slug='synthetic', owner_leads_private=True))
            db.add_all([Role(id='owner-role', organization_id='org', name='Owner', system_name='owner'), Role(id='rep-role', organization_id='org', name='Rep', system_name='rep')])
            db.add_all([OrganizationMembership(organization_id='org', user_id=u, role_id='owner-role' if u=='owner' else 'rep-role') for u in ('owner','rep1','rep2')])
            db.add_all([Lead(id='private', external_id='E0', company_name='Hidden Company', owner_user_id='owner'), Lead(id='shared', external_id='E1', company_name='Shared Company', owner_user_id='rep1')])
            db.add_all([ScanJob(id=id, created_by_user_id=creator) for id, creator in [('shared-job','rep1'),('linked-hidden','rep2'),('unlinked-hidden','rep1'),('empty-owner-job','owner')]])
            db.add_all([ScanCompanyResult(scan_job_id='shared-job', company_key='a', company_name='Shared Company', lead_id='shared'),ScanCompanyResult(scan_job_id='linked-hidden', company_key='b', lead_id='private'),ScanCompanyResult(scan_job_id='unlinked-hidden',company_key='c',company_name='HIDDEN COMPANY')])
            db.commit()
            for rep in (principal('rep1'), principal('rep2')):
                assert set(db.scalars(select(ScanJob.id).where(scanner_job_scope(rep)))) == {'shared-job','empty-owner-job'}
            assert len(list(db.scalars(select(ScanJob.id).where(scanner_job_scope(principal('owner','owner')))))) == 4
            db.get(Organization,'org').owner_leads_private=False
            db.commit()
            assert len(list(db.scalars(select(ScanJob.id).where(scanner_job_scope(principal('rep2')))))) == 4
            db.get(Organization,'org').owner_leads_private=True
            db.commit()
            assert set(db.scalars(select(ScanJob.id).where(scanner_job_scope(principal('rep2'))))) == {'shared-job','empty-owner-job'}
    finally:
        engine.dispose()


def test_hidden_phone_cache_filter(monkeypatch):
    hidden={'+12125550101'}
    assert not phone_row_visible({'from':'(212) 555-0101','to':'2125550102'},'messages',hidden)
    assert phone_row_visible({'from':'2125550102'},'messages',hidden)
    assert not phone_row_visible({'phone':'2125550101'},'calls',hidden)
    assert not phone_row_visible({'numbers':['2125550102','2125550101']},'contacts',hidden)
    assert phone_row_visible({'phones':['2125550102']},'contacts',hidden)
    source={'ok':True,'messages':[{'from':'2125550101','body':'hidden'},{'from':'2125550102','body':'shared'}],'count':2}
    monkeypatch.setattr(phone_router,'phone_request',AsyncMock(return_value=source))
    monkeypatch.setattr(phone_router,'hidden_phone_numbers',AsyncMock(return_value=hidden))
    result=asyncio.run(phone_router._history('GET','/messages','messages',principal('rep2'),object()))
    assert result=={'ok':True,'messages':[source['messages'][1]]}


def test_hidden_phone_numbers_toggle():
    engine=create_engine('sqlite:///:memory:')
    try:
        for model in (User, Organization, Role, OrganizationMembership, Lead, LeadContactIdentity):
            model.__table__.create(engine)
        with Session(engine) as db:
            db.add(Organization(id='org',name='Synthetic',slug='synthetic',owner_leads_private=True))
            db.add_all([Role(id='owner-role',organization_id='org',name='Owner',system_name='owner'),Role(id='rep-role',organization_id='org',name='Rep',system_name='rep')])
            db.add_all([OrganizationMembership(organization_id='org',user_id=u,role_id='owner-role' if u=='owner' else 'rep-role') for u in ('owner','rep1','rep2')])
            db.add_all([Lead(id='private',external_id='A',owner_user_id='owner'),Lead(id='shared',external_id='B',owner_user_id='rep1')])
            for id,number in [('private','+12125550101'),('shared','+12125550102')]:
                db.add(LeadContactIdentity(lead_id=id,kind='phone',normalized_value=number,display_value=number))
            db.commit()
            adapter=SimpleNamespace(scalars=AsyncMock(side_effect=db.scalars))
            assert asyncio.run(hidden_phone_numbers(adapter,principal('rep2')))=={'+12125550101'}
            db.get(Organization,'org').owner_leads_private=False;db.commit()
            assert asyncio.run(hidden_phone_numbers(adapter,principal('rep2')))==set()
    finally:
        engine.dispose()


def test_rep_uses_exact_connected_phone_from_other_rep(monkeypatch):
    relay=SimpleNamespace(owner_user_id='rep1', connection_id='pc-1', send_command=AsyncMock(return_value={'ok':True, 'deviceId':'fixture'}))
    monkeypatch.setattr(campaign_engine,'get_phone_devices',AsyncMock(return_value=[{'id':'fixture','connected':True,'owner_user_id':'rep1'}]))
    monkeypatch.setattr(phone_bridges,'relay_for_user',lambda *_:relay)
    result=asyncio.run(phone_engine.phone_request('POST','/call',{'deviceMode':'device:fixture','phone':'2125550100'},user_id='rep2',shared_device=True))
    assert result=={'ok':True, 'deviceId':'fixture', '_bridge_user_id':'rep1', '_bridge_connection_id':'pc-1'}
    relay.send_command.assert_awaited_once()


def test_unknown_exact_phone_cannot_fall_back(monkeypatch):
    monkeypatch.setattr(campaign_engine,'get_phone_devices',AsyncMock(return_value=[]))
    monkeypatch.setattr(phone_bridges,'relay_for_user',Mock(side_effect=AssertionError('wrong bridge')))
    with pytest.raises(phone_engine.PhoneEngineError,match='unavailable or ambiguous'):
        asyncio.run(phone_engine.phone_request('POST','/call',{'deviceMode':'device:missing'},user_id='rep2'))


def test_registry_does_not_share_devices_between_organizations(monkeypatch):
    from forge_backend.services.bridge_registry import BridgeRegistry
    registry=BridgeRegistry('phone')
    manager=registry.manager_for('rep1',organization_id='org1')
    manager._socket=object()
    assert registry.relay_for_user('rep1','org1') is manager
    assert registry.relay_for_user('rep1','org2') is None
