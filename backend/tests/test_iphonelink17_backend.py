"""Focused Chat F tests. SQLite here executes filter SQL only, not PostgreSQL RLS."""
import asyncio
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from forge_backend.api import router as api
from forge_backend.api.workspace_preferences import SearchSite, SearchSitesIn, WorkspacePreferencesIn
from forge_backend.models import Lead, LeadContactIdentity, SendLog, ActivityEvent, User, Mailbox, MailFolder, MailMessage, OrganizationMembership, Organization, Role, SmsCampaign, SmsCampaignRecipient, SmsTemplate, ScanJob, ScanDocument, LeadDocument
from forge_backend.services.lead_filters import LeadFilters, filtered_leads
from forge_backend.services.lead_assignment import revenue_balanced_plan, assignment_totals
from forge_backend.services.campaign_engine import sender_devices
from forge_backend.api import scanner_router as scanner

NOW = datetime(2026, 11, 30, tzinfo=timezone.utc)
owner = SimpleNamespace(role='owner', id='owner', _forge_organization_id='org', _forge_permissions={'leads.read'})
REP = SimpleNamespace(role='rep', id='rep', _forge_organization_id='org', _forge_permissions={'leads.read'})


def rows(items):
    return Mock(all=Mock(return_value=items))


@pytest.fixture
def sql_db():
    engine = create_engine('sqlite://')
    # Real SQL predicate execution only, without a production or async DB connection.
    for model in (User, Organization, Role, OrganizationMembership, Lead, LeadContactIdentity, SendLog, ActivityEvent):
        model.__table__.create(engine)
    with Session(engine) as session:
        session.add(Organization(id='org', name='Synthetic', slug='synthetic', owner_leads_private=False))
        session.add_all([Role(id='owner-role', organization_id='org', name='Owner', system_name='owner'), Role(id='rep-role', organization_id='org', name='Rep', system_name='rep')])
        session.add(OrganizationMembership(organization_id='org', user_id='owner', role_id='owner-role'))
        session.add_all([Lead(id='a', external_id='A', company_name='Acme 100%', owner_user_id='rep', revenue_amount=0, favorite=True),
            Lead(id='b', external_id='B', company_name='Acme 100X', owner_user_id='rep', revenue_amount=None),
            Lead(id='c', external_id='C', company_name='Other', owner_user_id='other', revenue_amount=100, favorite=True),
            Lead(id='d', external_id='D', company_name='Unassigned', revenue_amount=100)])
        session.add(LeadContactIdentity(lead_id='a', kind='phone', phone_type='mobile', normalized_value='+12125550100', display_value='+12125550100'))
        session.add(LeadContactIdentity(lead_id='b', kind='email', normalized_value='b@example.test', display_value='b@example.test'))
        session.add_all([SendLog(lead_id='a', channel='sms', user_id='rep', destination='synthetic', sent_at=NOW),
                         SendLog(lead_id='b', channel='sms', user_id='rep', destination='synthetic', sent_at=NOW),
                         ActivityEvent(actor_user_id='rep', lead_id='B', event_type='sms_reply_received', summary='Synthetic', occurred_at=NOW+timedelta(minutes=1))])
        session.commit()
        yield session
    engine.dispose()


@pytest.mark.parametrize('actor,criteria,expected', [
    (REP, {'revenue_min':0}, {'a','c','d'}), (owner, {'revenue_max':0}, {'a'}),
    (REP, {'q':'100%'}, {'a'}), (REP, {'favorite':False}, {'b','d'}),
    (REP, {'has_mobile':True}, {'a'}), (REP, {'has_email':False}, {'a','c','d'}),
    (REP, {'has_email':True}, {'b'}), (REP, {'owner_user_id':'other'}, {'c'}),
    (owner, {'ownership':'unassigned'}, {'d'}), (REP, {'unanswered':True,'contact_channel':'sms'}, {'a'}),
    (REP, {'unanswered':False,'contact_channel':'sms'}, {'b'}),
    (owner, {'contacted':False}, {'c','d'}), (REP, {'replied':True}, {'b'}),
    (owner, {'contacted':True,'last_contact_from':NOW+timedelta(seconds=1)}, set()),
])
def test_actual_filter_sql(sql_db, actor, criteria, expected):
    assert {row.id for row in sql_db.scalars(filtered_leads(actor, LeadFilters(**criteria)))} == expected


@pytest.mark.parametrize('criteria', [{'status':'bogus'}, {'revenue_min':5,'revenue_max':4}, {'approval_min':float('nan')}, {'last_activity_from':'2026-11-30'}, {'unknown':True}])
def test_invalid_filters(criteria):
    with pytest.raises(ValidationError): LeadFilters(**criteria)


def test_balance_counts_and_unknown_revenue():
    leads = [SimpleNamespace(revenue_amount=value) for value in (100, 80, 20, 0, None, None)]
    result = revenue_balanced_plan(leads, ['a','b'])
    assert result == revenue_balanced_plan(leads, ['a','b'])
    totals = {item['assignee_id']:item for item in assignment_totals(leads, result)}
    assert totals['a']['known_revenue'] == totals['b']['known_revenue'] == 100
    assert totals['a']['unknown_revenue_count'] == totals['b']['unknown_revenue_count'] == 1
    assert sum(item['count'] for item in totals.values()) == 6


@pytest.mark.parametrize('value', ['http://example.test/?q={query}', 'https://{query}.example.test/', 'https://a:b@example.test/?q={query}', 'https://example.test/#q={query}', 'https://example.test/?q={query}&x={query}', 'https://example.test/no-placeholder', 'https://example.test\\evil/?q={query}'])
def test_reject_unsafe_search_templates(value):
    with pytest.raises(ValidationError): SearchSite(name='Custom',template=value)


def test_settings_typed_and_unique():
    assert SearchSite(name='Custom',template='https://example.test/?q={query}').name == 'Custom'
    with pytest.raises(ValidationError): SearchSite(name='Google AI',template='https://example.test/?q={query}')
    with pytest.raises(ValidationError): WorkspacePreferencesIn(expected_revision=0, secret='no')
    with pytest.raises(ValidationError): WorkspacePreferencesIn(expected_revision=0,saved_lead_filters=[{'name':'X','criteria':{}},{'name':'x','criteria':{}}])


def test_settings_revision_and_scope():
    db=Mock(); member=OrganizationMembership(organization_id='org',user_id='rep',active=True,workspace_preferences={})
    db.get=AsyncMock(return_value=member); db.commit=AsyncMock()
    result=asyncio.run(api.save_workspace_preferences(WorkspacePreferencesIn(expected_revision=0,scrollbar_mode='hidden'),REP,db))
    assert result['revision']==1 and result['scrollbar_mode']=='hidden'
    assert db.get.await_args.args == (OrganizationMembership,('org','rep'))
    with pytest.raises(HTTPException) as error:
        asyncio.run(api.save_workspace_preferences(WorkspacePreferencesIn(expected_revision=0),REP,db))
    assert error.value.status_code==409 and db.commit.await_count==1


def test_sender_scope_and_fixed_route(monkeypatch):
    devices=[{'id':'house','connected':True,'owner_user_id':None},{'id':'own','connected':True,'owner_user_id':'rep'},{'id':'foreign','connected':True,'owner_user_id':'other'}]
    assert [d['id'] for d in sender_devices(devices,'rep')] == ['own']
    assert [d['id'] for d in sender_devices(devices,'owner')] == []
    monkeypatch.setattr(api,'get_phone_devices',AsyncMock(return_value=devices))
    asyncio.run(api.validate_campaign_routing('fixed','own','sms',REP))
    for mode, device, channel in [('fixed','foreign','sms'),('fixed','house','sms'),('fixed',None,'sms'),('fixed','own','whatsapp'),('round_robin','own','sms')]:
        with pytest.raises(HTTPException) as error: asyncio.run(api.validate_campaign_routing(mode,device,channel,REP))
        assert error.value.status_code==422


def test_assignment_preview_no_mutation(monkeypatch):
    leads=[Lead(external_id='a',revision=1,revenue_amount=100,owner_user_id='owner'),Lead(external_id='b',revision=1,revenue_amount=None,owner_user_id='owner')]
    db=Mock(); db.scalars=AsyncMock(return_value=rows(leads)); db.commit=AsyncMock()
    monkeypatch.setattr(api,'require_active_member',AsyncMock())
    data=api.LeadAssignmentIn(external_ids=['a','b'],mode='revenue-balanced',assignee_ids=['rep','other'],expected_revisions={'a':1,'b':1},preview=True)
    result=asyncio.run(api.assign_leads(data,owner,db))
    assert result['preview'] and result['count']==2
    assert [lead.owner_user_id for lead in leads]==['owner','owner']
    db.commit.assert_not_awaited(); db.add.assert_not_called()


def test_import_preview_detects_duplicate_rows_without_writes():
    db=Mock(); db.scalars=AsyncMock(return_value=rows([])); db.execute=AsyncMock(return_value=rows([])); db.commit=AsyncMock()
    raw={'request_id':str(uuid4()),'company':'Synthetic','email':'test@example.test'}
    result=asyncio.run(api.import_leads(api.LeadImportIn(rows=[raw,raw,{'company':'Missing ID'}]),owner,db))
    assert result['valid']==0 and [error['row'] for error in result['errors']]==[1,2,3]
    db.commit.assert_not_awaited(); db.add.assert_not_called()


def test_mail_draft_update_revision_and_mailbox_isolation():
    from forge_backend.core.database import Base
    from test_scanner_manual_ocr import LocalSession
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        session.add_all([Mailbox(id='m', owner_user_id='rep', email_address='rep@scottdaleinvestments.com', display_name='Work'),
                         Mailbox(id='foreign', owner_user_id='other', email_address='other@example.test', display_name='Private'),
                         MailFolder(id='f', mailbox_id='m', remote_name='Drafts', display_name='Drafts'),
                         MailMessage(id='d', mailbox_id='m', folder_id='f', remote_uid='local-draft-uuid', imported_at=NOW)])
        session.commit()
        db = LocalSession(session)
        result = asyncio.run(api.create_email_draft(api.MailDraftIn(mailbox_id='m',draft_id='d',expected_saved_at=NOW,body='updated'),REP,db))
        draft = session.get(MailMessage, 'd')
        assert result['id']=='d' and draft.body_text=='updated' and result['saved_at']!=NOW.isoformat()
        with pytest.raises(HTTPException) as error:
            asyncio.run(api.create_email_draft(api.MailDraftIn(mailbox_id='m',draft_id='d',expected_saved_at=NOW,body='stale'),REP,db))
        assert error.value.status_code==409 and draft.body_text=='updated'
        with pytest.raises(HTTPException) as error:
            asyncio.run(api.create_email_draft(api.MailDraftIn(mailbox_id='foreign'),REP,db))
        assert error.value.status_code==404
    engine.dispose()


def test_scanner_retained_path_requires_matching_hash_and_access(monkeypatch):
    job=ScanJob(id='j',created_by_user_id='rep')
    doc=ScanDocument(id='d',scan_job_id='j',source_id='source',original_filename='test.pdf',sha256='a'*64,lead_document_id='linked')
    retained=LeadDocument(id='linked',sha256='a'*64,object_key='synthetic/path')
    monkeypatch.setattr(scanner,'owned_job',AsyncMock(return_value=job))
    db=Mock(); db.scalars=AsyncMock(side_effect=[rows([]),rows([doc]),rows([retained])])
    result=asyncio.run(scanner.get_scan_job('j',REP,db))
    assert result['documents'][0]['original_content_path']=='/api/v1/documents/linked/content'
    retained.sha256='b'*64
    db.scalars=AsyncMock(side_effect=[rows([]),rows([doc]),rows([retained])])
    result=asyncio.run(scanner.get_scan_job('j',REP,db))
    assert result['documents'][0]['original_availability']=='unavailable'


def test_star_mutations_disabled():
    for action in ('star','unstar'):
        with pytest.raises(ValidationError): api.MailMessageActionIn(action=action)


def test_g_assignment_plan_conflict(monkeypatch):
    leads=[Lead(external_id='a',revision=1,revenue_amount=100,owner_user_id='owner')]
    db=Mock(); db.scalars=AsyncMock(return_value=rows(leads)); db.commit=AsyncMock()
    monkeypatch.setattr(api,'require_active_member',AsyncMock())
    payload=dict(external_ids=['a'],mode='single-rep',assignee_id='rep',expected_revisions={'a':1})
    review=asyncio.run(api.assign_leads(api.LeadAssignmentIn(**payload,preview=True),owner,db))
    with pytest.raises(HTTPException) as error:
        asyncio.run(api.assign_leads(api.LeadAssignmentIn(**payload,expected_plan=[{'external_id':'a','assignee_id':'wrong','revision':1}]),owner,db))
    assert error.value.status_code==409 and leads[0].owner_user_id=='owner'
    db.commit.assert_not_awaited()
    result=asyncio.run(api.assign_leads(api.LeadAssignmentIn(**payload,expected_plan=review['assignments']),owner,db))
    assert result['updated']==1 and leads[0].owner_user_id=='rep' and leads[0].revision==2
    db.commit.assert_awaited_once()


def test_g_favorite_only_preserves_financials(monkeypatch):
    lead=Lead(external_id='a',revision=1,revenue_amount=123.45,revenue_text='original',revenue_source='scanner',favorite=False,company_name='Original')
    db=Mock(); db.commit=AsyncMock()
    monkeypatch.setattr(api,'require_lead_access',AsyncMock(return_value=lead))
    monkeypatch.setattr(api,'hydrated_lead_states',AsyncMock(return_value=[{'favorite':True,'revision':2}]))
    result=asyncio.run(api.update_lead_profile('a',api.LeadFavoriteIn(expected_revision=1,favorite=True),REP,db))
    assert result['lead']['favorite'] and lead.favorite and lead.revision==2
    assert lead.company_name=='Original' and lead.revenue_amount==123.45 and lead.revenue_source=='scanner' and lead.revenue_text=='original'
    with pytest.raises(ValidationError): api.LeadFavoriteIn(expected_revision=1,favorite=True,revenue_amount=0)
    with pytest.raises(HTTPException) as error:
        asyncio.run(api.update_lead_profile('a',api.LeadFavoriteIn(expected_revision=1,favorite=False),REP,db))
    assert error.value.status_code==409 and lead.favorite
