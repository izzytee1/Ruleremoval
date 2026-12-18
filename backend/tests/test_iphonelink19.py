"""Focused real SQL service and route regressions on disposable SQLite; not RLS qualification."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from forge_backend.core.database import Base
from forge_backend.models import Lead, LeadContactIdentity, User, CallSession, SmsOptOut, Organization, Role, OrganizationMembership
from forge_backend.services.campaign_audience import CampaignAudienceQuery, search_audience
from forge_backend.services.lead_filters import LeadFilters, filtered_leads, ordered_leads
from forge_backend.api import router as api
from test_scanner_manual_ocr import LocalSession

@pytest.fixture
def db():
    engine=create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine,expire_on_commit=False) as session:
        session.add(Organization(id='synthetic-org', name='Synthetic', slug='synthetic'))
        session.add_all([Role(id='owner-role', organization_id='synthetic-org', name='Owner', system_name='owner'), Role(id='rep-role', organization_id='synthetic-org', name='Rep', system_name='rep')])
        for id,role in [('owner','owner'),('rep','rep'),('other','rep')]:
            actor=User(id=id,username=id,email=id+'@example.test',display_name=id,role=role)
            actor._forge_organization_id='synthetic-org'
            session.add(actor)
            session.add(OrganizationMembership(organization_id='synthetic-org', user_id=id, role_id=role+'-role'))
        session.flush()
        # Keep principals in the identity map for the duration of the test.
        principals=list(session.scalars(select(User)))
        for actor in principals:
            actor._forge_organization_id='synthetic-org'
        session.commit()
        yield LocalSession(session)
    engine.dispose()

def add_lead(db, id, owner='rep', name='Example', **kw):
    row=Lead(id=id,external_id=id,company_name='Example '+id,contact_name=name,owner_user_id=owner,**kw)
    db.add(row);db.session.flush();return row

def contact(db,row,num):
    db.add(LeadContactIdentity(lead_id=row.id,kind='phone',normalized_value=num,display_value=num,phone_type='mobile'))

def test_audience_full_scope_and_suppression(db):
    owner=db.session.get(User,'owner');rep=db.session.get(User,'rep');other=db.session.get(User,'other')
    for id,who,num,opts in [('1','rep','+12125550101',{}),('2','rep','+12125550102',{'do_not_engage':True}),('3','other','+12125550103',{}),('4','rep','+12125550104',{}),('5','rep','+12125550105',{})]:
        contact(db,add_lead(db,id,who,**opts),num)
    db.add(SmsOptOut(phone_number='+12125550104',source='test'));db.session.commit()
    result=asyncio.run(search_audience(db,owner,rep,CampaignAudienceQuery(channel='sms',suppression=['2125550105'])))
    assert result['matching']==5 and {x['id'] for x in result['candidates']}=={'1','2','3'}
    assert {x['lead']['id'] for x in result['excluded']}=={'4','5'}
    assert asyncio.run(search_audience(db,rep,other,CampaignAudienceQuery(channel='sms')))['matching']==5
    assert asyncio.run(search_audience(db,rep,None,CampaignAudienceQuery(channel='sms',criteria=LeadFilters(owner_user_id='other'))))['matching']==1

def test_numeric_range_and_directory_sort(db):
    for id,name in [('10','Zelda'),('2','Alice'),('bad','Bob'),('12','Carl')]: add_lead(db,id,name=name)
    db.session.commit(); actor=db.session.get(User,'rep')
    criteria=LeadFilters(lead_number_min=2,lead_number_max=10,sort='contact_asc')
    assert [r.id for r in db.session.scalars(ordered_leads(filtered_leads(actor,criteria),criteria))]==['2','10']

def test_missing_field_filters_preserve_scope_and_zero(db):
    add_lead(db, '1', address='  ', revenue_amount=None)
    add_lead(db, '2', address='Main Street', revenue_amount=0)
    add_lead(db, '3', owner='other', address='', revenue_amount=None)
    db.session.commit()
    actor = db.session.get(User, 'rep')
    for field in ('address', 'revenue'):
        criteria = LeadFilters(missing_field=field)
        assert {row.id for row in db.session.scalars(filtered_leads(actor, criteria))} == {'1','3'}
    with pytest.raises(ValueError):
        LeadFilters(missing_field='ssn')

def test_lead_range_and_followup_filter_validation():
    with pytest.raises(ValueError):
        LeadFilters(lead_number_min=5, lead_number_max=2)
    with pytest.raises(ValueError):
        LeadFilters(followup_from=datetime(2026, 1, 1))

def test_audience_preview_paginates_beyond_old_cap(db):
    actor = db.session.get(User, 'owner')
    actor._forge_organization_id = 'synthetic-org'
    db.session.add_all([Lead(id=str(i), external_id=str(i), owner_user_id='rep') for i in range(1001)])
    db.session.commit()
    first = asyncio.run(search_audience(db, actor, None, CampaignAudienceQuery(channel='sms')))
    assert first['matching'] == 1001 and first['error'] is None
    assert first['next_offset'] == 1000
    second = asyncio.run(search_audience(db, actor, None, CampaignAudienceQuery(
        channel='sms', offset=first['next_offset'], expected_matching=first['matching'])))
    assert second['error'] is None and second['next_offset'] is None
    seen = [row['lead']['id'] for page in (first, second) for row in page['excluded']]
    assert len(seen) == len(set(seen)) == 1001
    db.session.add(Lead(id='new', external_id='new', owner_user_id='rep'))
    db.session.commit()
    changed = asyncio.run(search_audience(db, actor, None, CampaignAudienceQuery(
        channel='sms', offset=1000, expected_matching=1001)))
    assert changed['error'] and changed['next_offset'] is None


def test_callback_and_idempotency(db):
    lead=add_lead(db,'lead'); actor=db.session.get(User,'rep')
    call=CallSession(id='c',user_id='rep',device_id='fixture',remote_number='+12125550101',lead_id=lead.external_id,state='ended',ended_at=datetime.now(timezone.utc));db.add(call);db.session.commit()
    callback=datetime.now(timezone.utc)+timedelta(days=1)
    data=api.CallDispositionIn(disposition='callback',callback_at=callback)
    result=asyncio.run(api.communication_call_disposition('c',data,actor,db))
    assert result['state']=='completed' and result['callback_at'] and lead.revision==2
    assert asyncio.run(api.communication_call_disposition('c',data,actor,db))==result
    assert lead.revision==2
    with pytest.raises(HTTPException) as err: asyncio.run(api.communication_call_disposition('c',api.CallDispositionIn(disposition='answered'),actor,db))
    assert err.value.status_code==409

def test_active_call_disposition_denied_for_all_members(db,monkeypatch):
    actor=db.session.get(User,'rep');db.add(CallSession(id='c',user_id='rep',device_id='fixture',remote_number='+12125550101',state='active'));db.session.commit()
    data=api.CallDispositionIn(disposition='answered')
    with pytest.raises(HTTPException) as err: asyncio.run(api.communication_call_disposition('c',data,actor,db))
    assert err.value.status_code==409
    with pytest.raises(HTTPException) as err: asyncio.run(api.communication_call_disposition('c',data,db.session.get(User,'other'),db))
    assert err.value.status_code==409
    call=db.session.get(CallSession,'c');call.state='ended';db.session.commit()
    provider=AsyncMock(side_effect=AssertionError('No provider calls permitted'));monkeypatch.setattr(api,'phone_request',provider)
    assert asyncio.run(api.communication_call_end('c',actor,db))['engine']['already_ended']
    provider.assert_not_awaited()

def test_history_scope_and_page(db):
    for id,user in [('a','rep'),('b','rep'),('c','other')]: db.add(CallSession(id=id,user_id=user,device_id='fixture',remote_number='+12125550101'))
    db.session.commit();actor=db.session.get(User,'rep')
    first=asyncio.run(api.list_crm_call_sessions(actor,db,1,0)); second=asyncio.run(api.list_crm_call_sessions(actor,db,1,first['next_offset']))
    third=asyncio.run(api.list_crm_call_sessions(actor,db,1,second['next_offset']))
    assert {first['rows'][0]['id'],second['rows'][0]['id'],third['rows'][0]['id']}=={'a','b','c'} and third['next_offset'] is None
