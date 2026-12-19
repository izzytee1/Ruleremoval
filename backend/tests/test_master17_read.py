"""Read-side contracts exercised with real SQL construction and isolated database doubles."""
from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock
import asyncio

import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql
from forge_backend.api import ui_router as ui
from forge_backend.models import Lead, User, PhoneMessage, PhoneCallLog, Mailbox, MailFolder, MailMessage, EmailTracking, ScanCompanyResult, SmsCampaign, SmsCampaignRecipient, ActivityEvent, Notification

NOW = datetime(2026, 11, 27, tzinfo=timezone.utc)
REP = User(id='rep', role='rep')


def rows(values):
    return Mock(all=Mock(return_value=values))


def db_double(*, lead=None, values=(), executions=()):
    db = Mock()
    db.scalar = AsyncMock(return_value=lead)
    db.scalars = AsyncMock(side_effect=[rows(v) for v in values])
    db.execute = AsyncMock(side_effect=[rows(v) for v in executions])
    return db


def sql(statement):
    return str(statement.compile(dialect=postgresql.dialect()))


@pytest.mark.parametrize('endpoint', [ui.lead_messages, ui.lead_calls])
def test_history_denies_foreign_lead_without_querying_messages(endpoint, monkeypatch):
    """Retained Rule 8: hidden lead denied via lead_accessible without querying messages/calls."""
    monkeypatch.setattr(ui, 'lead_accessible', AsyncMock(return_value=False))
    db = db_double(lead=Lead(id='id', external_id='L', owner_user_id='other'))
    with pytest.raises(HTTPException) as err:
        asyncio.run(endpoint('L', REP, db))
    assert err.value.status_code == 404
    db.scalars.assert_not_awaited()


def test_messages_use_actual_channel_and_number_and_latest_first_query():
    lead = Lead(id='db-L', external_id='L', owner_user_id='rep')
    items = [PhoneMessage(id='sms', device_id='phone-1', phone_number='123', body='text', direction='inbound', folder='Inbox', occurred_at=NOW),
             PhoneMessage(id='wa', device_id='whatsapp', phone_number='456', body='chat', direction='outbound', folder='WhatsApp', occurred_at=NOW)]
    db = db_double(lead=lead, values=[items])
    result = asyncio.run(ui.lead_messages('L', REP, db))
    assert [(r['channel'],r['phone'],r['direction']) for r in result] == [('sms','123','inbound'),('whatsapp','456','outbound')]
    query = sql(db.scalars.await_args.args[0])
    assert 'phone_messages.lead_id =' in query and 'coalesce' in query and 'DESC' in query and 'LIMIT' in query


def test_calls_preserve_missed_or_unknown_direction():
    lead = Lead(id='db-L', external_id='L', owner_user_id='rep')
    items = [PhoneCallLog(id='missed', direction='missed', phone_number='123', remote_name='', imported_at=NOW), PhoneCallLog(id='unknown', direction='unknown', phone_number='456', remote_name='', imported_at=NOW)]
    db = db_double(lead=lead, values=[items])
    assert [r['direction'] for r in asyncio.run(ui.lead_calls('L', REP, db))] == ['missed','unknown']


@pytest.mark.parametrize('name,special,expected', [('INBOX',None,'inbox'),('[Gmail]/Sent Mail',None,'sent'),('Junk E-mail',None,'spam'),('Deleted Items',None,'trash'),('Custom',r'\Junk','spam'),('Invoices sent for review',None,'archive'),('Drafts',None,'drafts')])
def test_mail_folder_mapping(name,special,expected):
    assert ui.folder_kind(MailFolder(display_name=name, remote_name=name, special_use=special)) == expected


def test_scanner_typed_and_legacy_contacts_preserve_zero_and_missing():
    company = ScanCompanyResult(id='row', company_name='Example', staged_data_json={'revenue_amount':0}, contacts_json=[{'phones':[{'value':'123','type':'mobile'},'456',{'value':'123'}, {'type':'landline'}], 'emails':[{'value':'a@example.test'},'a@example.test',None]}], statements_json=[{'label':'NOV','deposits':0,'ending':None}], committed=False, needs_review=True, review_reasons_json=['Missing balance'])
    row = ui.scanner_record(company)
    assert row['phones'] == ['123','456'] and row['emails'] == ['a@example.test']
    assert row['revenue'] == 0 and row['statements'][0]['ending'] is None
    assert row['status'] == 'issue' and row['issue'] == 'Missing balance'


def test_mail_thread_per_message_metadata_and_tracking_scope(monkeypatch):
    # Retained Rules 16 & 17: company mail is exact @scottdaleinvestments.com; external-domain mail is private.
    owner = Mailbox(id='owned', owner_user_id='rep', email_address='me@scottdaleinvestments.com', display_name='Mine')
    granted = Mailbox(id='granted', owner_user_id='other', email_address='other@example.test', display_name='Private')
    monkeypatch.setattr(ui, 'accessible_mailboxes', AsyncMock(return_value=[owner,granted]))
    folders = [MailFolder(id='in', mailbox_id='owned', display_name='Inbox', remote_name='Inbox'), MailFolder(id='sent', mailbox_id='owned', display_name='Sent', remote_name='Sent')]
    messages = [MailMessage(id='2', mailbox_id='owned', folder_id='sent', message_id='same-id', references_json=['root'], sender_json={'name':'Me','address':'me@example.test'}, recipients_json={'to':[{'name':'Customer','address':'customer@example.test'}], 'cc':[{'address':'cc@example.test'}]}, subject='Re: Hello', body_text='Reply', sent_at=NOW, flags_json=[r'\Flagged'], attachments_json=[{'name':'bad.pdf','size':'invalid'}], lead_id='lead'),
                MailMessage(id='1', mailbox_id='owned', folder_id='in', message_id='root', references_json=[], sender_json={'name':'Customer','address':'customer@example.test'}, recipients_json={'to':[{'address':'me@example.test'}]}, subject='Hello', body_text='Question', sent_at=NOW, flags_json=[], attachments_json=[], lead_id='lead')]
    tracks = [EmailTracking(message_id='same-id',lead_id='other-lead',recipient_email='customer@example.test',first_opened_at=NOW), EmailTracking(message_id='same-id',lead_id='lead',recipient_email='different@example.test',first_opened_at=NOW)]
    db = db_double(values=[folders,messages,tracks])
    result = asyncio.run(ui.email_threads(REP,db))
    first,last = result[0]['messages']
    assert first['folder'] == 'inbox' and first['unread'] and first['from'] == 'customer@example.test'
    assert last['folder'] == 'sent' and last['starred'] and last['to'] == ['customer@example.test'] and last['cc'] == ['cc@example.test']
    assert last['attachments'][0]['size'] == 0 and last['openedAt'] == []
    statement = db.scalars.await_args_list[1].args[0].compile(dialect=postgresql.dialect())
    assert any(v == ['owned'] for v in statement.params.values()) and not any(v == ['granted'] for v in statement.params.values())


def test_campaign_counts_use_one_grouped_query_and_scope():
    campaigns = [SmsCampaign(id='C1', name='One', state='paused', channel='whatsapp', created_at=NOW),SmsCampaign(id='C2',name='Two',state='custom',channel='custom',created_at=NOW)]
    # Target 20: shared tenant campaigns use campaign_scope; Retained Rule 13 separates accepted from sent/delivered (7-tuple).
    db = db_double(values=[campaigns, []], executions=[[('C1',150000,2,5,1,3,4)]])
    result = asyncio.run(ui.campaigns(REP, db, 100))
    assert result[0]['audienceCount'] == 150000 and result[0]['sentCount'] == 2 and result[0]['deliveredCount'] == 1
    assert result[0]['failedCount'] == 3 and result[0]['uncertainCount'] == 4
    assert result[1]['audienceCount'] == 0 and result[1]['sourceStatus'] == 'custom' and result[1]['sourceChannel'] == 'custom'
    assert db.scalars.await_count == 2 and db.execute.await_count == 1
    query = sql(db.execute.await_args.args[0]); assert 'GROUP BY' in query and 'FILTER' in query


def test_campaign_recipient_schedule_is_not_delivery():
    recipient = SmsCampaignRecipient(id='R',campaign_id='C',phone_number='123',status='pending',scheduled_for=NOW)
    campaign = SmsCampaign(id='C',channel='sms',created_at=NOW)
    db = db_double(executions=[[(recipient,campaign)], []])
    row = asyncio.run(ui.campaign_events(REP,db,500))[0]
    assert row['sentAt'] is None and row['scheduledFor'] == NOW.isoformat()
    assert 'sms_campaign_recipients' in sql(db.execute.await_args_list[0].args[0])


def test_activity_legacy_admin_remains_own_only():
    """Target 06 / Retained Rule 8: legacy admin without owner/rep role gets fail-closed lead_reference_scope."""
    db = db_double(executions=[[]])
    assert asyncio.run(ui.activity(User(id='legacy',role='admin'),db,100)) == []
    query = sql(db.execute.await_args.args[0])
    assert 'activity_events.lead_id IS NULL' in query


def test_notification_query_is_personal_and_bounded():
    db = db_double(values=[[Notification(id='n',title='Alert',body='',created_at=NOW,metadata_json={})]])
    assert asyncio.run(ui.notifications(REP,db,100))[0]['readAt'] is None
    query = sql(db.scalars.await_args.args[0]); assert 'notifications.user_id =' in query and 'LIMIT' in query
