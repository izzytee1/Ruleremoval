"""Shared sheet and safe legacy import regression without external providers."""
import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from forge_backend.api.router import LeadSheetActionIn, LeadSheetsSyncIn, manage_lead_sheet, sync_lead_sheets, list_message_templates
from forge_backend.models import User, Organization, Role, OrganizationMembership, Lead, LeadSheet, ActivityEvent, MessageTemplate


@pytest.fixture
def workspace():
    engine = create_engine('sqlite:///:memory:')
    for model in (User, Organization, Role, OrganizationMembership, Lead, LeadSheet, ActivityEvent, MessageTemplate):
        model.__table__.create(engine)
    with Session(engine) as session:
        session.add(Organization(id='org', name='Synthetic', slug='synthetic'))
        session.add_all([Role(id='owner-role', organization_id='org', name='Owner', system_name='owner'), Role(id='rep-role', organization_id='org', name='Rep', system_name='rep')])
        session.add_all([OrganizationMembership(organization_id='org', user_id=u, role_id='owner-role' if u=='owner' else 'rep-role') for u in ('owner','rep1','rep2')])
        session.add_all([LeadSheet(id='source', name='Source', created_by_user_id='rep1'), LeadSheet(id='dest', name='Destination', created_by_user_id='rep2'), LeadSheet(id='unused', name='Unused', created_by_user_id='rep2')])
        session.add_all([Lead(id='hidden', external_id='E0', owner_user_id='owner', sheet_name='Source', revision=1), Lead(id='visible', external_id='E1', owner_user_id='rep1', sheet_name='Source', revision=1)])
        session.add_all([MessageTemplate(id='draft', name='Draft', channel='email', body='Synthetic', created_by_user_id='rep1', published=False), MessageTemplate(id='archived', name='Archived', channel='email', body='Synthetic', created_by_user_id='rep2', archived=True)])
        session.commit()
        # Run the real route and actual SQL expressions. Only the async adapter
        # is substituted because the optional SQLite driver is not installed.
        adapter = SimpleNamespace(get=AsyncMock(side_effect=session.get), scalar=AsyncMock(side_effect=session.scalar), scalars=AsyncMock(side_effect=session.scalars), add=session.add, flush=AsyncMock(side_effect=session.flush), commit=AsyncMock(side_effect=session.commit), rollback=AsyncMock(side_effect=session.rollback))
        yield session, adapter, SimpleNamespace(id='rep2', role='rep', _forge_organization_id='org')
    engine.dispose()


def test_move_only_visible_leads(workspace):
    session, adapter, rep = workspace
    session.get(Organization, 'org').owner_leads_private = True
    session.commit()
    base = dict(action='move', sheet_id='dest', expected_name='Destination', expected_archived=False)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(manage_lead_sheet(LeadSheetActionIn(**base, expected_revisions={'E0': 1, 'E1': 1}), rep, adapter))
    assert exc.value.status_code == 409
    assert session.get(Lead, 'hidden').sheet_name == 'Source'
    assert session.get(Lead, 'visible').sheet_name == 'Source'
    asyncio.run(manage_lead_sheet(LeadSheetActionIn(**base, expected_revisions={'E1': 1}), rep, adapter))
    assert session.get(Lead, 'visible').sheet_name == 'Destination'
    assert session.get(Lead, 'hidden').sheet_name == 'Source'


@pytest.mark.parametrize('action', ['rename', 'archive', 'restore'])
def test_sheet_wide_changes_respect_owner_visibility(workspace, action):
    session, adapter, rep = workspace
    data = LeadSheetActionIn(action=action, sheet_id='source', expected_name='Source', expected_archived=False, name='Renamed')
    with pytest.raises(HTTPException) as exc:
        asyncio.run(manage_lead_sheet(data, rep, adapter))
    assert exc.value.status_code == 404
    assert session.get(LeadSheet, 'source').name == 'Source'
    assert not session.get(LeadSheet, 'source').archived
    session.get(Organization, 'org').owner_leads_private = True
    session.commit()
    with pytest.raises(HTTPException) as private:
        asyncio.run(manage_lead_sheet(data, rep, adapter))
    assert private.value.status_code == 404
    # Rep sheets without owner leads remain available in either privacy state.
    other = LeadSheetActionIn(action=action, sheet_id='dest', expected_name='Destination', expected_archived=False, name='Renamed')
    assert asyncio.run(manage_lead_sheet(other, rep, adapter))['sheet']['id'] == 'dest'


def test_sheet_sync_protects_hidden_leads_and_manages_shared_sheets(workspace):
    session, adapter, rep = workspace
    asyncio.run(sync_lead_sheets(LeadSheetsSyncIn(names=['Destination']), rep, adapter))
    assert not session.get(LeadSheet, 'source').archived
    assert session.get(LeadSheet, 'unused').archived


def test_shared_template_listing(workspace):
    _, adapter, rep = workspace
    assert [x['id'] for x in asyncio.run(list_message_templates(rep, adapter, False))] == ['draft']
    assert {x['id'] for x in asyncio.run(list_message_templates(rep, adapter, True))} == {'draft', 'archived'}


@pytest.mark.parametrize('prefix', ['sms', 'email'])
def test_import_never_releases_held_work(prefix):
    path = Path(__file__).resolve().parents[2] / 'database/scripts/import_data.py'
    spec = importlib.util.spec_from_file_location('aurora_import_test', path)
    importer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(importer)
    held = {'status':'needs_approval'}
    assert importer.transform(prefix+'_campaign_recipients', 'status', 'needs_approval', held) == 'cancelled'
    assert importer.transform(prefix+'_campaign_recipients', 'failure_reason', None, held)
    assert importer.transform(prefix+'_campaigns', 'state', 'scheduled', {}) == 'paused'
    assert importer.transform(prefix+'_campaigns', 'state', 'running', {}) == 'paused'
    assert importer.transform(prefix+'_campaign_recipients', 'status', 'sent', {'status':'sent'}) == 'sent'
    assert importer.transform('organizations', 'owner_leads_private', False, {'share_owner_leads':False}) is True
    assert importer.transform('organizations', 'owner_leads_private', True, {'share_owner_leads':True}) is False
    assert importer.transform('organization_memberships', 'personal_email_allowed', True, {}) is False


def test_mixed_rep_sheet_can_be_listed_without_browsing_owner_rows(workspace):
    from forge_backend.api.router import list_lead_sheets
    from forge_backend.services.lead_filters import LeadFilters, filtered_leads
    session, adapter, rep = workspace
    session.add(LeadSheet(id='owner-sheet', name='Owner Sheet', created_by_user_id='owner'))
    for private in (False, True):
        session.get(Organization, 'org').owner_leads_private = private
        session.commit()
        assert {row['id'] for row in asyncio.run(list_lead_sheets(rep, adapter))['sheets']} == {'source', 'dest', 'unused'}
        for exporting in (False, True):
            rows = session.scalars(filtered_leads(rep, LeadFilters(sheet='Source'), export=exporting)).all()
            assert {row.id for row in rows} == {'visible'}
