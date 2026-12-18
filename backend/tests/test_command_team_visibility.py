"""Command-center summaries must follow the same team lead/mailbox policy as detail routes."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, func, select, update
from sqlalchemy.orm import Session

from forge_backend.api import router, ui_router, reps_router
from forge_backend.models import (User, Organization, Role, OrganizationMembership, Lead,
    LeadContactIdentity, SmsTemplate, SmsCampaign, SmsCampaignRecipient, CallSession,
    PhoneClassification, ActivityEvent, Mailbox, MailFolder, MailMessage, EmailCampaign,
    EmailCampaignRecipient, MessageTemplate, SendLog, Presence, CallRecording)
from forge_backend.services.lead_access import campaign_scope, require_campaign_visibility


def principal(id, role='rep'):
    return SimpleNamespace(id=id, role=role, _forge_organization_id='org')


@pytest.fixture
def store():
    engine = create_engine('sqlite:///:memory:')
    models = (User, Organization, Role, OrganizationMembership, Lead, LeadContactIdentity,
        SmsTemplate, SmsCampaign, SmsCampaignRecipient, CallSession, PhoneClassification,
        ActivityEvent, Mailbox, MailFolder, MailMessage, EmailCampaign, EmailCampaignRecipient,
        MessageTemplate, SendLog, Presence, CallRecording)
    try:
        for model in models:
            model.__table__.create(engine)
        with Session(engine) as db:
            db.add(Organization(id='org', name='Synthetic', slug='synthetic', owner_leads_private=True))
            db.add_all([Role(id='owner-role', organization_id='org', name='Owner', system_name='owner'),
                Role(id='rep-role', organization_id='org', name='Rep', system_name='rep')])
            for id, role in [('owner','owner'), ('rep1','rep'), ('rep2','rep')]:
                db.add(User(id=id, username=id, email=id+'@example.test', display_name=id, role=role))
                db.add(OrganizationMembership(organization_id='org', user_id=id, role_id=role+'-role'))
            db.add_all([Lead(id='hidden', external_id='H', owner_user_id='owner'), Lead(id='shared', external_id='S', owner_user_id='rep1')])
            for id, number in [('hidden','+12125550101'),('shared','+12125550102')]:
                db.add(LeadContactIdentity(lead_id=id, kind='phone', normalized_value=number, display_value=number))
                db.add(PhoneClassification(phone_number=number, classification='mobile'))
                db.add(CallSession(id=id, user_id='owner', lead_id=id, device_id='device', remote_number=number))
                db.add(ActivityEvent(id=id, actor_user_id='owner', event_type='call_started', summary=id, lead_id=id))
            # An unlinked history entry must not expose the hidden phone either.
            db.add(CallSession(id='unmatched', user_id='rep1', device_id='device', remote_number='+12125550101'))
            for id in ('visible','mixed','protected','empty','mismatched'):
                db.add(SmsCampaign(id=id, name=id, owner_user_id='rep1', template_id='sms-template', state='running'))
            for id, campaign, lead, number in [('one','visible','S','+12125550102'),('two','mixed','H','+12125550101'),('three','mixed','S','+12125550102'),('four','protected','H','+12125550101')]:
                db.add(SmsCampaignRecipient(id=id,campaign_id=campaign,lead_id=lead,phone_number=number,rendered_message='Synthetic'))
            for id, owner, email in [('work','owner','owner@scottdaleinvestments.com'),('private','rep1','rep1@example.test')]:
                db.add(Mailbox(id=id, owner_user_id=owner,email_address=email,display_name=id))
                db.add(MailFolder(id=id,mailbox_id=id,remote_name='INBOX',display_name='Inbox'))
            for id, mailbox, lead in [('mail-visible','work','shared'),('mail-hidden','work','hidden'),('mail-private','private','shared')]:
                db.add(MailMessage(id=id, mailbox_id=mailbox,folder_id=mailbox,remote_uid=id,subject=id,lead_id=lead))
            db.add(ActivityEvent(id='private-event',actor_user_id='rep1',event_type='email_sent',summary='private',lead_id='shared',metadata_json={'mailbox_id':'private'}))
            for id, mailbox, lead in [('email-visible','work','shared'),('email-hidden','work','hidden'),('email-mixed','work','shared'),('email-private','private','shared')]:
                db.add(EmailCampaign(id=id,name=id,owner_user_id='rep1',sender_user_id='rep1',mailbox_id=mailbox,template_id='email-template'))
                db.add(EmailCampaignRecipient(id=id,campaign_id=id,lead_id=lead,email_address=id+'@example.test',rendered_subject='Test',rendered_body='Test'))
            db.add(EmailCampaignRecipient(id='email-mixed-hidden',campaign_id='email-mixed',lead_id='hidden',email_address='hidden@example.test',rendered_subject='Test',rendered_body='Test'))
            db.add(LeadContactIdentity(lead_id='hidden',kind='email',normalized_value='hidden@example.test',display_value='hidden@example.test'))
            db.add(EmailCampaignRecipient(id='email-mismatched',campaign_id='email-mixed',lead_id='shared',email_address='HIDDEN@example.test',rendered_subject='Test',rendered_body='Test'))
            db.add(SmsCampaignRecipient(id='five',campaign_id='mismatched',lead_id='S',phone_number='+12125550101',rendered_message='Synthetic'))
            db.commit()
            adapter=SimpleNamespace(**{name:AsyncMock(side_effect=getattr(db,name)) for name in ('scalar','scalars','execute','get','commit')})
            yield db,adapter
    finally:
        engine.dispose()


def test_campaign_scope_excludes_mixed_and_hidden_before_limit(store):
    db, adapter=store
    rep=principal('rep2')
    def ids(model, recipient):
        return set(db.scalars(select(model.id).where(campaign_scope(rep, model.id, recipient))))
    assert ids(SmsCampaign,SmsCampaignRecipient)=={'visible','empty'}
    assert ids(EmailCampaign,EmailCampaignRecipient)=={'email-visible','email-private'}
    asyncio.run(require_campaign_visibility(adapter, rep, 'visible', SmsCampaignRecipient))
    with pytest.raises(HTTPException) as error:
        asyncio.run(require_campaign_visibility(adapter, rep, 'mixed', SmsCampaignRecipient))
    assert error.value.status_code==404
    db.get(Organization,'org').owner_leads_private=False; db.commit()
    assert ids(SmsCampaign,SmsCampaignRecipient)=={'visible','mixed','protected','empty','mismatched'}
    db.get(Organization,'org').owner_leads_private=True; db.commit()
    assert ids(SmsCampaign,SmsCampaignRecipient)=={'visible','empty'}


def test_command_lists_and_counts_hide_protected_leads(store, monkeypatch):
    db, adapter=store
    monkeypatch.setattr(router,'get_phone_devices',AsyncMock(return_value=[]))
    rep=principal('rep2')
    assert {x['id'] for x in asyncio.run(router.command_calls(rep,adapter,100))}=={'shared'}
    assert {x['phone_number'] for x in asyncio.run(router.phone_classifications(rep,adapter,100))}=={'+12125550102'}
    assert {x['campaign_id'] for x in asyncio.run(router.command_sms_activity(rep,adapter,100))}=={'visible','mixed'}
    assert {x['subject'] for x in asyncio.run(router.command_email_activity(rep,adapter,100))}=={'mail-visible'}
    assert {x['lead_id'] for x in asyncio.run(router.command_lead_activity(rep,adapter,100))}=={'shared'}
    counts=asyncio.run(router.command_overview(rep,adapter))
    assert counts['calls']==1 and counts['campaigns']==3 and counts['running_campaigns']==3 and counts['mailboxes']==1
    assert asyncio.run(router.list_crm_call_sessions(rep,adapter,100,0))['rows'][0]['id']=='shared'
    db.get(Organization,'org').owner_leads_private=False;db.commit()
    assert len(asyncio.run(router.command_calls(rep,adapter,100)))==3
    assert {x['subject'] for x in asyncio.run(router.command_email_activity(rep,adapter,100))}=={'mail-visible','mail-hidden'}


def test_campaign_ui_hides_protected_and_private_campaigns(store):
    _, adapter=store
    rep=principal('rep2')
    summaries = {x['id']: x for x in asyncio.run(ui_router.campaigns(rep,adapter,100))}
    assert set(summaries)=={'visible','empty','mixed','email-visible','email-mixed'}
    assert summaries['mixed']['audienceCount']==1
    assert summaries['email-mixed']['audienceCount']==1
    assert summaries['empty']['audienceCount']==0
    events = asyncio.run(ui_router.campaign_events(rep,adapter,100))
    assert {x['id'] for x in events} == {'one','three','email-visible','email-mixed'}
    assert {x['campaignId'] for x in events} == {'visible','mixed','email-visible','email-mixed'}
    db = store[0]
    db.get(Organization,'org').owner_leads_private=False
    db.commit()
    assert {x['id'] for x in asyncio.run(ui_router.campaign_events(rep,adapter,100))} == {'one','two','three','four','five','email-visible','email-hidden','email-mixed','email-mixed-hidden','email-mismatched'}


def test_bulk_campaign_change_only_matches_visible_campaigns(store):
    db,_=store
    scope=campaign_scope(principal('rep2'),SmsCampaign.id,SmsCampaignRecipient)
    changed=db.execute(update(SmsCampaign).where(SmsCampaign.state=='running',scope).values(state='paused'))
    assert changed.rowcount==2
    db.commit()
    assert dict(db.execute(select(SmsCampaign.id,SmsCampaign.state)).all())=={'visible':'paused','empty':'paused','mixed':'running','protected':'running','mismatched':'running'}


def test_email_campaign_creator_cannot_be_spoofed(store, monkeypatch):
    from forge_backend.api import email_campaign_router as email
    db, adapter = store
    db.add(MessageTemplate(id='published', channel='email', name='Synthetic',
                           subject='Test', body='Test', published=True, created_by_user_id='rep2'))
    db.commit()
    adapter.add = db.add
    adapter.flush = AsyncMock(side_effect=db.flush)
    members = {key: principal(key, 'owner' if key == 'owner' else 'rep') for key in ('owner', 'rep1', 'rep2')}
    auth = AsyncMock(side_effect=lambda _, key: members[key])
    monkeypatch.setattr(email, 'refresh_member_authorization', auth)
    data = email.EmailCampaignIn(name='Synthetic', owner_user_id='owner', sender_user_id='rep1',
        mailbox_id='work', template_id='published', sender_pool=[{'sender_user_id':'rep1','mailbox_id':'work'}])
    result = asyncio.run(email.create_email_campaign(data, members['rep2'], adapter))
    row = db.get(EmailCampaign, result['id'])
    assert row.owner_user_id == 'rep2'
    assert row.sender_user_id == 'rep1'
    assert auth.await_args_list[0].args[1] == 'rep2'
    duplicate = asyncio.run(email.duplicate_email_campaign(row.id, members['rep1'], adapter))
    copied = db.get(EmailCampaign, duplicate['id'])
    assert copied.owner_user_id == 'rep1'
    assert copied.sender_pool_json == row.sender_pool_json
    row.mailbox_id = 'private'
    db.commit()
    with pytest.raises(HTTPException) as error:
        asyncio.run(email.sender_and_mailbox(adapter, row))
    assert error.value.status_code == 403


def test_stored_work_history_offset_respects_protected_leads(store):
    db, adapter = store
    from datetime import datetime, timezone
    moment = datetime.now(timezone.utc)
    for i in range(3):
        db.add(MailMessage(id=f'work-page-{i}', mailbox_id='work', folder_id='work', remote_uid=f'page-{i}',
            subject=f'page-{i}', lead_id='shared', received_at=moment, imported_at=moment))
    db.commit()
    rep = principal('rep2')
    async def read(offset):
        return await router.list_mail_messages('work', rep, adapter, limit=2, folder_id=None,
            search=None, sender=None, lead_id=None, matched_only=False, since=None, until=None, offset=offset)
    first = asyncio.run(read(0)); second = asyncio.run(read(2))
    ids = [x['id'] for x in first + second]
    assert ids == ['work-page-2', 'work-page-1', 'work-page-0', 'mail-visible']
    assert asyncio.run(read(4)) == []
