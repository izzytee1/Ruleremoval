"""Team visibility and owner-only controls: isolated SQLite logic and route contracts."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from forge_backend.models import User, Organization, Role, OrganizationMembership, Lead, Mailbox, ActivityEvent
from forge_backend.services.lead_access import lead_scope, lead_reference_scope
from forge_backend.services.mailbox_access import activity_mailbox_scope
from forge_backend.api import dependencies
from importlib.util import find_spec
from forge_backend.api.account_settings import account_owner, LeadVisibilityIn
from forge_backend.api.router import CampaignIn, CampaignDraftUpdateIn
from forge_backend.api.email_campaign_router import EmailCampaignIn
from forge_backend.main import app
from routeutil import method_paths


def principal(id, role='rep'):
    return SimpleNamespace(id=id, role=role, _forge_organization_id='org', _forge_session=object())


def test_team_visibility_changes_for_both_reps_and_references():
    engine = create_engine('sqlite:///:memory:')
    try:
        for model in (User, Organization, Role, OrganizationMembership, Lead, ActivityEvent):
            model.__table__.create(engine)
        with Session(engine) as db:
            db.add(Organization(id='org', name='Synthetic', slug='synthetic', owner_leads_private=True))
            db.add_all([Role(id='owner-role', organization_id='org', name='Owner', system_name='owner'), Role(id='rep-role', organization_id='org', name='Rep', system_name='rep')])
            db.add_all([OrganizationMembership(organization_id='org', user_id=u, role_id='owner-role' if u=='owner' else 'rep-role') for u in ('owner','rep1','rep2')])
            db.add_all([Lead(id=f'L{i}', external_id=f'E{i}', owner_user_id=u) for i,u in enumerate(('owner','rep1','rep2',None))])
            db.add_all([ActivityEvent(id=f'A{i}', actor_user_id='owner', event_type='call_started', summary='Test', lead_id=f'E{i}') for i in range(4)])
            db.commit()
            for rep in (principal('rep1'), principal('rep2')):
                assert set(db.scalars(select(Lead.id).where(lead_scope(rep)))) == {'L1','L2','L3'}
                assert set(db.scalars(select(ActivityEvent.id).where(lead_reference_scope(rep, ActivityEvent.lead_id)))) == {'A1','A2','A3'}
            assert len(list(db.scalars(select(Lead.id).where(lead_scope(principal('owner','owner')))))) == 4
            db.get(Organization,'org').owner_leads_private=False
            db.commit()
            assert len(list(db.scalars(select(Lead.id).where(lead_scope(principal('rep2')))))) == 4
            db.get(Organization,'org').owner_leads_private=True
            db.commit()
            assert len(list(db.scalars(select(Lead.id).where(lead_scope(principal('rep1')))))) == 3
    finally:
        engine.dispose()


def test_legacy_member_feature_gate_is_absent():
    assert find_spec('forge_backend.services.permissions') is None
    assert not hasattr(dependencies, 'require_permission_key')


def test_visibility_switch_owner_only_and_legacy_campaign_controls_absent(monkeypatch):
    from forge_backend.core.config import settings
    monkeypatch.setattr(settings, "auth_backend", "crm")
    owner=principal('owner','owner')
    assert asyncio.run(account_owner(owner)) is owner
    with pytest.raises(HTTPException) as error:
        asyncio.run(account_owner(principal('rep')))
    assert error.value.status_code == 403
    assert LeadVisibilityIn(owner_leads_private=True).owner_leads_private is True
    paths=method_paths(app)
    assert ('PUT','/api/v1/auth/lead-visibility') in paths
    assert not any('blast-approvals' in p or '/recipients/{recipient_id}/approve' in p for _,p in paths)
    for schema in (CampaignIn,CampaignDraftUpdateIn,EmailCampaignIn):
        assert not {'campaign_limit','allowed_weekdays','window_start','daily_limit_per_rep'} & schema.model_fields.keys()


def test_email_activity_scope_never_exposes_private_mail_even_to_connector():
    engine=create_engine('sqlite:///:memory:')
    try:
        for model in (User,Mailbox,ActivityEvent):
            model.__table__.create(engine)
        with Session(engine) as db:
            db.add_all([Mailbox(id='shared',owner_user_id='rep1',email_address='work@scottdaleinvestments.com',display_name='Work'),Mailbox(id='private',owner_user_id='rep2',email_address='personal@example.test',display_name='Private')])
            for id,kind,meta in [('shared','email_sent',{'mailbox_id':'shared'}),('private','email_sent',{'mailbox_id':'private'}),('unknown','email_sent',{}),('call','call_started',{})]:
                db.add(ActivityEvent(id=id,actor_user_id='rep2',event_type=kind,summary='Test',metadata_json=meta))
            db.commit()
            assert set(db.scalars(select(ActivityEvent.id).where(activity_mailbox_scope(principal('owner','owner'))))) == {'shared','call'}
            assert set(db.scalars(select(ActivityEvent.id).where(activity_mailbox_scope(principal('rep2'))))) == {'shared','call'}
    finally:
        engine.dispose()
