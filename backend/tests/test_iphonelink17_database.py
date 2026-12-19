"""Actual route/database checks for Chat F. The disposable DB fixture is mandatory."""
from uuid import uuid4

import pytest
from sqlalchemy import select
from forge_backend.models import Lead, LeadSheet, Mailbox, MailFolder, MailMessage, OrganizationMembership
from test_routes_against_database import api, owner, REP

BASE = '/api/v1'


def create_lead(client, company='Synthetic', **kwargs):
    response = client.post(BASE+'/leads',json={'request_id':str(uuid4()),'company':company,**kwargs})
    assert response.status_code == 200, response.text
    return response.json()['lead']


def test_sheet_lifecycle_never_duplicates_records(api):
    lead=create_lead(api.client)
    new=api.client.post(BASE+'/lead-sheets/action',json={'action':'create','name':'Synthetic sheet'})
    assert new.status_code==200,new.text
    sheet=new.json()['sheet']; base={'sheet_id':sheet['id'],'expected_name':sheet['name'],'expected_archived':False}
    moved=api.client.post(BASE+'/lead-sheets/action',json={**base,'action':'move','expected_revisions':{lead['external_id']:lead['revision']}})
    assert moved.status_code==200,moved.text
    current=api.scalar(select(Lead).where(Lead.external_id==lead['external_id']))
    assert current.sheet_name=='Synthetic sheet' and current.revision==lead['revision']+1
    stale=api.client.post(BASE+'/lead-sheets/action',json={**base,'action':'move','expected_revisions':{lead['external_id']:lead['revision']}})
    assert stale.status_code==409
    duplicate=api.client.post(BASE+'/lead-sheets/action',json={**base,'action':'duplicate','name':'Empty copy'})
    assert duplicate.status_code==200 and api.count(Lead)==1
    assert api.client.post(BASE+'/lead-sheets/action',json={**base,'action':'archive'}).status_code==200
    assert sheet['id'] not in {row['id'] for row in api.client.get(BASE+'/lead-sheets').json()['sheets']}
    assert sheet['id'] in {row['id'] for row in api.client.get(BASE+'/lead-sheets?include_archived=true').json()['sheets']}
    assert api.client.post(BASE+'/lead-sheets/action',json={**base,'expected_archived':True,'action':'restore'}).status_code==200


def test_atomic_import_preview_and_duplicate_rejection(api):
    items=[{'request_id':str(uuid4()),'company':'One','email':'one@example.test'},{'request_id':str(uuid4()),'company':'Two','email':'two@example.test'}]
    url=BASE+'/leads/import'
    preview=api.client.post(url,json={'rows':items})
    assert preview.status_code==200 and preview.json()['valid']==2 and api.count(Lead)==0
    commit=api.client.post(url,json={'rows':items,'preview':False})
    assert commit.status_code==200 and commit.json()['imported']==2
    assert len(commit.json()['leads']) == 2
    assert api.client.post(url,json={'rows':items,'preview':False}).status_code==409 and api.count(Lead)==2


def test_assignment_preview_then_confirm_stale(api):
    lead=create_lead(api.client,revenue_amount=0)
    body={'external_ids':[lead['external_id']],'mode':'revenue-balanced','assignee_ids':[REP], 'expected_revisions':{lead['external_id']:lead['revision']}}
    url=BASE+'/leads/assign'
    response=api.client.post(url,json={**body,'preview':True})
    assert response.status_code==200,response.text
    assert response.json()['totals'][0]['known_revenue']==0
    assert api.scalar(select(Lead).where(Lead.external_id==lead['external_id'])).owner_user_id==owner
    assert api.client.post(url,json=body).status_code==200
    assert api.client.post(url,json=body).status_code==409


@pytest.mark.parametrize('api',['rep'],indirect=True)
def test_workspace_preference_revision_and_owner_setting_denial(api):
    url=BASE+'/settings/workspace'
    before=api.client.get(url)
    assert before.status_code==200,before.text
    revision=before.json()['preferences']['revision']
    data={'expected_revision':revision,'scrollbar_mode':'hidden'}
    assert api.client.put(url,json=data).status_code==200
    assert api.client.get(url).json()['preferences']['scrollbar_mode']=='hidden'
    assert api.client.put(url,json=data).status_code==409
    assert api.client.put(BASE+'/settings/quick-search-sites',json={'expected_revision':0,'sites':[]}).status_code==200
    assert api.client.get(BASE+'/auth/representatives').status_code==403


def test_draft_update_does_not_duplicate(api):
    api.db.seed(Mailbox(id='mailbox',owner_user_id=owner,email_address='owner@scottdaleinvestments.com',display_name='Synthetic'),
                MailFolder(id='drafts',mailbox_id='mailbox',remote_name='Drafts',display_name='Drafts'))
    url=BASE+'/communications/email/drafts'
    draft=api.client.post(url,json={'mailbox_id':'mailbox','body':'First'}).json()
    response=api.client.post(url,json={'mailbox_id':'mailbox','body':'Second','draft_id':draft['id'],'expected_saved_at':draft['saved_at']})
    assert response.status_code==200,response.text
    assert api.count(MailMessage)==1
    assert api.scalar(select(MailMessage).where(MailMessage.id==draft['id'])).body_text=='Second'
    assert api.client.post(url,json={'mailbox_id':'mailbox','body':'Stale','draft_id':draft['id'],'expected_saved_at':draft['saved_at']}).status_code==409
