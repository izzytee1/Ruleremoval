import asyncio
import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError, URLError

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from forge_backend.api.dependencies import current_user, owner_only
from forge_backend.core.security import create_token
from forge_backend.api.router import document_state, lead_state, parse_range_header
from forge_backend.core.config import Settings, settings
from forge_backend.core.database import Base
from forge_backend.core import request_security
from forge_backend.models import Lead, LeadContactIdentity, MailFolder, MailMessage, Mailbox, SmsCampaign, SmsCampaignRecipient, User
from forge_backend.services import campaign_engine, email_transport, lead_identity, lead_quality, mail_sync, object_storage, phone_engine


def run(coro):
    return asyncio.run(coro)


class ScalarList:
    def __init__(self, rows): self.rows = list(rows)
    def all(self): return list(self.rows)


class ExecuteRows:
    def __init__(self, rows): self.rows = list(rows)
    def all(self): return list(self.rows)


class QueueDb:
    def get_bind(self):
        return SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))

    def __init__(self, *, scalars=None, gets=None, execute_rows=None):
        self.scalar_values = list(scalars or [])
        self.get_values = list(gets or [])
        self.execute_values = list(execute_rows or [])
        self.added = []
        self.executed = []
        self.flush_count = 0
        self.commit_count = 0
    async def scalar(self, _stmt): return self.scalar_values.pop(0) if self.scalar_values else None
    async def scalars(self, _stmt): return ScalarList(self.scalar_values.pop(0) if self.scalar_values else [])
    async def get(self, _model, _key): return self.get_values.pop(0) if self.get_values else None
    async def execute(self, stmt):
        self.executed.append(stmt)
        rows = self.execute_values.pop(0) if self.execute_values else []
        return ExecuteRows(rows)
    def add(self, row): self.added.append(row)
    async def flush(self): self.flush_count += 1
    async def commit(self): self.commit_count += 1


def test_settings_validators_and_origins():
    base = dict(
        database_url='postgresql+asyncpg://u:p@localhost:5432/forge',
        allowed_origins='http://127.0.0.1:5173,http://localhost:5173',
        storage_backend='local', storage_local_root='/tmp/forge',
        phone_engine_url='http://127.0.0.1:8765',
    )
    s = Settings(**base)
    assert s.origin_list == ['http://127.0.0.1:5173', 'http://localhost:5173']
    for bad in ['mysql://x/y', 'postgresql+asyncpg://localhost']:
        with pytest.raises(ValidationError): Settings(**{**base, 'database_url': bad})
    with pytest.raises(ValidationError): Settings(**{**base, 'allowed_origins': '*'})
    with pytest.raises(ValidationError): Settings(**{**base, 'phone_engine_url': 'http://192.168.1.2:8765'})
    with pytest.raises(ValidationError): Settings(**{**base, 'request_rate_limit_per_minute': 0})


def test_sqlalchemy_models_compile_for_postgresql():
    dialect = postgresql.dialect()
    assert len(Base.metadata.tables) >= 20
    for table in Base.metadata.sorted_tables:
        sql = str(CreateTable(table).compile(dialect=dialect))
        assert 'CREATE TABLE' in sql


def test_dependency_roles_and_current_user():
    owner = User(id='1', username='s', email='s@x.com', display_name='owner', role='owner', active=True)
    admin = User(id='2', username='a', email='a@x.com', display_name='Admin', role='admin', active=True)
    rep = User(id='3', username='r', email='r@x.com', display_name='Rep', role='rep', active=True)
    assert run(owner_only(owner)) is owner
    for non_owner in (rep, admin):
        with pytest.raises(HTTPException) as exc:
            run(owner_only(non_owner))
        assert exc.value.status_code == 403
    with pytest.raises(HTTPException) as exc:
        run(owner_only(rep))
    assert exc.value.status_code == 403
    from dbfixtures import temporary_database
    from forge_backend.services.crm_sessions import issue_session
    with temporary_database() as database:
        database.seed_identity(owner)
        async def issue(session):
            user = await session.get(User, owner.id)
            token = issue_session(session, user)
            await session.commit()
            return token
        token = database.run(issue)
        result = database.run(lambda session: current_user(f"Bearer {token}", session, session_cookie=None, organization_id=None))
        assert result.id == owner.id and result.role == "owner"
        with pytest.raises(HTTPException) as exc:
            database.run(lambda session: current_user(None, session, session_cookie=None, organization_id=None))
        assert exc.value.status_code == 401
        missing = create_token("missing-user", settings.secret_key, ttl_seconds=3600)
        with pytest.raises(HTTPException) as exc:
            database.run(lambda session: current_user(f"Bearer {missing}", session, session_cookie=None, organization_id=None))
        assert exc.value.status_code == 401


def test_request_security_content_type_and_rate_limit(monkeypatch):
    request_security._hits.clear()
    req = SimpleNamespace(method='POST', headers={'content-length':'1','content-type':'text/plain'}, client=SimpleNamespace(host='127.0.0.1'))
    with pytest.raises(HTTPException) as exc: request_security.enforce_json_content_type(req)
    assert exc.value.status_code == 415
    req.headers['content-type'] = 'application/json'
    request_security.enforce_json_content_type(req)
    monkeypatch.setattr(request_security, 'monotonic', lambda: 100.0)
    request_security._hits.clear()
    for _ in range(120): request_security.enforce_rate_limit(req)
    with pytest.raises(HTTPException) as exc: request_security.enforce_rate_limit(req)
    assert exc.value.status_code == 429
    request_security._hits.clear()


def test_lead_quality_every_helper_and_smart_paste():
    assert lead_quality._text('  A   B ') == 'A B'
    assert lead_quality._normalized_text('A-B!') == 'ab'
    assert lead_quality._present('$1')
    assert not lead_quality._present('unknown')
    assert lead_quality._money('$12,345.99') == 12345
    assert lead_quality._money('bad') == 0
    leads = [
        {'company':'Acme LLC','phones':['(212) 555-0100'],'emails':['a@x.com'],'ein':'12-3456789','address':'1 Main St','approval':'$50,000','revenue':'$100,000','statements':'ok'},
        {'company':'Acme LLC','phones':['2125550100'],'emails':['b@x.com'],'ein':'98-7654321','address':'2 Main St','approval':'$25,000','revenue':'$75,000','statements':'ok'},
        {'company':'','phones':[],'emails':[],'approval':'0','revenue':'','statements':'','confidence':50},
    ]
    groups = lead_quality.duplicate_groups(leads)
    assert groups and 'phone' in groups[0]['reasons']
    report = lead_quality.data_doctor(leads)
    assert report['issue_count'] >= 6
    parsed = lead_quality.parse_smart_paste('Company: Blue Sky LLC\nOwner: Jane Doe\n(917) 555-0199 jane@example.com EIN 12-3456789 Approval: $150,000 Revenue: $900,000\n123 Main Street, New York, NY')
    assert parsed['company'] == 'Blue Sky LLC'
    assert parsed['name'] == 'Jane Doe'
    assert parsed['phones'] == ['9175550199']
    assert parsed['emails'] == ['jane@example.com']
    assert parsed['ein'] == '12-3456789'


def test_mail_helpers_folder_and_message_upsert():
    assert mail_sync.parse_mail_timestamp('bad') is None
    mailbox = Mailbox(id='mb', owner_user_id='u', email_address='a@scottdaleinvestments.com', display_name='A')
    db = QueueDb(scalars=[None])
    folder = run(mail_sync.upsert_folder(db, mailbox, 'INBOX/Sub', '10', '\\Inbox'))
    assert folder.display_name == 'Sub' and db.added[-1] is folder
    existing = MailFolder(id='f', mailbox_id='mb', remote_name='INBOX', display_name='INBOX')
    db = QueueDb(scalars=[existing])
    assert run(mail_sync.upsert_folder(db, mailbox, 'INBOX', '11', None)) is existing
    assert existing.uid_validity == '11'
    folder.id = 'f1'
    payload = {'remote_uid':'7','body_html':'<img src="https://x/p">Safe','message_id':'mid','references':['r'], 'sender':{'email':'x@y.com'}, 'recipients':{}, 'subject':'S','body_text':'T','flags':['seen'],'attachments':[],'sent_at':'Mon, 03 Aug 2026 12:00:00 +0000','received_at':None}
    db = QueueDb(scalars=[None])
    msg, created = run(mail_sync.upsert_message(db, mailbox, folder, payload))
    assert created and isinstance(msg, MailMessage) and msg.tracking_pixels_blocked == 1
    db = QueueDb(scalars=[msg])
    msg2, created2 = run(mail_sync.upsert_message(db, mailbox, folder, {**payload,'subject':'Changed'}))
    assert not created2 and msg2.subject == 'Changed'


def test_mail_sync_keeps_copies_in_separate_folders():
    mailbox = Mailbox(id='mb', owner_user_id='u', email_address='a@scottdaleinvestments.com', display_name='A')
    first_folder = MailFolder(id='inbox', mailbox_id='mb', remote_name='INBOX', display_name='Inbox')
    second_folder = MailFolder(id='archive', mailbox_id='mb', remote_name='Archive', display_name='Archive')
    payload = {'remote_uid': '7', 'message_id': '<same@example.test>', 'subject': 'Hello'}
    first, created = run(mail_sync.upsert_message(QueueDb(), mailbox, first_folder, payload))
    assert created and first.inbound_processed_at is None
    copy, created = run(mail_sync.upsert_message(QueueDb(scalars=[None, first]), mailbox, second_folder, {**payload, 'remote_uid': '42'}))
    assert created and copy is not first
    assert (first.folder_id, first.remote_uid) == ('inbox', '7')
    assert (copy.folder_id, copy.remote_uid) == ('archive', '42')
    assert copy.inbound_processed_at is not None
    again, created = run(mail_sync.upsert_message(QueueDb(scalars=[first]), mailbox, first_folder, payload))
    assert not created and again is first


def test_local_object_storage_full_lifecycle(tmp_path, monkeypatch):
    store = object_storage.LocalObjectStorage(str(tmp_path))
    name = object_storage.safe_filename('../ bad<>name.pdf')
    assert '<' not in name and '>' not in name and '/' not in name
    assert object_storage.content_type_for('x.pdf', None) == 'application/pdf'
    key = object_storage.object_key('lead/../../1', 'doc1', '../statement.pdf')
    assert key.startswith('leads/') and '..' not in key
    content = b'0123456789'
    saved = store.put(key, io.BytesIO(content), 'application/pdf')
    assert saved.size_bytes == len(content) and saved.backend == 'local'
    chunks, total, start, end = store.open(key, (2, 5))
    assert (total, start, end) == (10, 2, 5)
    assert b''.join(chunks) == b'2345'
    with pytest.raises(object_storage.StorageError): store.open('missing')
    with pytest.raises(object_storage.StorageError): store._path('../escape')
    original = settings.max_upload_bytes
    try:
        settings.max_upload_bytes = 4
        with pytest.raises(object_storage.StorageError): store.put('big.bin', io.BytesIO(b'12345'), 'application/octet-stream')
    finally:
        settings.max_upload_bytes = original
    store.delete(key)
    assert not (tmp_path / key).exists()


def test_storage_factory_local(tmp_path):
    old_backend, old_root = settings.storage_backend, settings.storage_local_root
    try:
        settings.storage_backend = 'local'; settings.storage_local_root = str(tmp_path)
        assert isinstance(object_storage.get_object_storage(), object_storage.LocalObjectStorage)
        assert not hasattr(object_storage, 'get_team_object_storage')
    finally:
        settings.storage_backend, settings.storage_local_root = old_backend, old_root


def test_email_transport_success_failure_and_recipients(monkeypatch):
    transport = dict(smtp_host='smtp.test', smtp_port=587, smtp_use_tls=True, smtp_username='u', smtp_password='p')
    events = []
    class SMTP:
        def __init__(self, host, port, timeout): events.append(('init',host,port,timeout))
        def __enter__(self): return self
        def __exit__(self,*a): pass
        def starttls(self, *, context): events.append(('tls',))
        def login(self,u,p): events.append(('login',u,p))
        def send_message(self,msg,from_addr,to_addrs): events.append(('send',from_addr,tuple(to_addrs),msg['Subject']))
    monkeypatch.setattr(email_transport.smtplib, 'SMTP', SMTP)
    mid = email_transport.send_email(sender_name='owner', sender_address='owner@example.com', to='a@example.com', cc='b@example.com', bcc='c@example.com', subject='Hi', body='Text', html='<b>Text</b>', attachments=[('../x.txt','text/plain',b'abc')], **transport)
    assert mid and any(e[0]=='send' for e in events)
    with pytest.raises(email_transport.EmailTransportError): email_transport.send_email(sender_name='owner', sender_address='owner@example.com', to='', cc=None, bcc=None, subject='Hi', body='Text', **transport)


def test_phone_token_loading_and_request_errors(tmp_path, monkeypatch):
    old = (settings.phone_engine_token, settings.phone_engine_token_file)
    try:
        settings.phone_engine_token = 'x'*64
        assert phone_engine.load_phone_engine_token() == 'x'*64
        settings.phone_engine_token = ''
        token_file = tmp_path/'token.txt'; token_file.write_text('y'*64)
        settings.phone_engine_token_file = str(token_file)
        assert phone_engine.default_token_path() == token_file
        assert phone_engine.load_phone_engine_token() == 'y'*64
        token_file.write_text('short')
        with pytest.raises(phone_engine.PhoneEngineError): phone_engine.load_phone_engine_token()
        token_file.unlink()
        with pytest.raises(phone_engine.PhoneEngineError): phone_engine.load_phone_engine_token()
    finally:
        settings.phone_engine_token, settings.phone_engine_token_file = old

    class Resp:
        def __init__(self, body): self.body=body
        def __enter__(self): return self
        def __exit__(self,*a): pass
        def read(self): return self.body
    monkeypatch.setattr(phone_engine, 'urlopen', lambda *a, **k: Resp(b'[]'))
    with pytest.raises(phone_engine.PhoneEngineError): phone_engine._request_sync('GET','/health',authenticated=False)
    monkeypatch.setattr(phone_engine, 'urlopen', lambda *a, **k: Resp(b'not-json'))
    with pytest.raises(phone_engine.PhoneEngineError): phone_engine._request_sync('GET','/health',authenticated=False)
    monkeypatch.setattr(phone_engine, 'urlopen', lambda *a, **k: (_ for _ in ()).throw(URLError('down')))
    with pytest.raises(phone_engine.PhoneEngineError): phone_engine._request_sync('GET','/health',authenticated=False)


def test_lead_identity_core_db_paths():
    assert lead_identity.normalize_phone('(212) 555-0100') == '+12125550100'
    assert lead_identity.normalize_phone('123') == '123'
    assert lead_identity.normalize_status('nonsense') == 'new'
    lead = Lead(id='lead1', external_id='ext1', status='new', unsubscribed=False, do_not_engage=False, attempted=False)
    db = QueueDb(gets=[lead])
    assert run(lead_identity.resolve_lead(db, 'lead1')) is lead
    assert run(lead_identity.resolve_lead(db, None)) is None
    db = QueueDb(gets=[None], scalars=[lead])
    assert run(lead_identity.resolve_lead(db, 'ext1')) is lead
    run(lead_identity.mark_outbound_attempt(db, lead, 'u', 'sms'))
    assert lead.status == 'attempted' and lead.attempted and db.added
    run(lead_identity.mark_email_open(db, lead, 'u'))
    assert lead.email_opened and lead.last_activity_type == 'email_opened'
    db2 = QueueDb(gets=[None])
    assert run(lead_identity.campaign_block_reason(db2, None, 'sms', '(212)555-0100')) is None


def test_campaign_engine_device_and_failure_paths(monkeypatch):
    campaign = SimpleNamespace(daily_limit_per_phone=2, routing_mode='round_robin', fixed_device_id=None, rotation_device_id='a')
    devices = [
        {'id':'a','connected':True,'selected':True,'send_count':5},
        {'id':'b','connected':True,'selected':False,'send_count':1},
    ]
    async def fake_devices(refresh=False): return devices
    monkeypatch.setattr(campaign_engine, 'get_phone_devices', fake_devices)
    db = QueueDb(execute_rows=[[('a',1),('b',0)]])
    chosen = run(campaign_engine.choose_device(db, campaign, datetime.now(timezone.utc)-timedelta(days=1), datetime.now(timezone.utc), allow_house=True))
    assert chosen['id'] == 'b'
    r = SimpleNamespace(id='r', attempt_count=0, failure_reason=None, status='pending', scheduled_for=None)
    c = SimpleNamespace(id='c', state='running', min_delay_seconds=1, max_delay_seconds=1)
    next_recipient = SimpleNamespace(scheduled_for=None)
    moment = datetime.now(timezone.utc)
    result = run(campaign_engine._record_failure(QueueDb(scalars=[next_recipient]), c, r, 'x'*600, moment))
    assert result['reason'] == 'send_failed' and r.status == 'failed'
    assert r.attempt_count == 1 and len(r.failure_reason) == 500 and r.scheduled_for is None
    assert next_recipient.scheduled_for == moment + timedelta(seconds=1)


def test_campaign_enqueue_early_branches(monkeypatch):
    from unittest.mock import AsyncMock
    park = AsyncMock(return_value=0)
    monkeypatch.setattr(campaign_engine, 'park_uncertain_campaign_jobs', park)
    now = datetime(2026, 9, 14, 12, tzinfo=timezone.utc)
    base = dict(id='c', owner_user_id='u', state='running', start_at=None, timezone='UTC', routing_mode='round_robin', fixed_device_id=None, min_delay_seconds=1, max_delay_seconds=1, completed_at=None)
    c = SimpleNamespace(**{**base,'state':'paused'})
    assert run(campaign_engine.enqueue_next_recipient(QueueDb(), c, now))['reason']=='campaign_not_running'
    park.assert_not_awaited()
    c = SimpleNamespace(**{**base,'start_at':now+timedelta(hours=1)})
    assert run(campaign_engine.enqueue_next_recipient(QueueDb(), c, now))['reason']=='campaign_not_started'
    c = SimpleNamespace(**base)
    assert run(campaign_engine.enqueue_next_recipient(QueueDb(scalars=[None,1]), c, now))['reason']=='recipient_not_due'
    assert c.state=='running'
    c = SimpleNamespace(**base)
    assert run(campaign_engine.enqueue_next_recipient(QueueDb(scalars=[None,0,0]), c, now))['reason']=='no_pending_recipient'
    assert c.state=='completed' and c.completed_at==now
    park.return_value=1
    schedule=AsyncMock()
    monkeypatch.setattr(campaign_engine,'schedule_next_pending',schedule)
    c=SimpleNamespace(**base)
    assert run(campaign_engine.enqueue_next_recipient(QueueDb(), c, now))['reason']=='send_outcome_uncertain'
    assert c.state=='running'
    schedule.assert_awaited_once()


def test_router_state_and_range_helpers():
    doc = SimpleNamespace(id='d', lead_id='l', display_name='x.pdf', original_name='x.pdf', category='statement', statement_month='SEP', mime_type='application/pdf', size_bytes=10, sha256='a', page_count=1, source_name='upload', storage_backend='local', created_at=datetime.now(timezone.utc))
    ds = document_state(doc)
    assert ds['id']=='d' and ds['size_bytes']==10
    lead = Lead(id='l', external_id='e', company_name='Acme', contact_name='Jane', status='new', revision=1, favorite=False, imported=False, attempted=False, unsubscribed=False, do_not_engage=False, email_opened=False, quality_issues=[], duplicate_candidates=[], statements_json=[], updated_at=datetime.now(timezone.utc))
    state = lead_state(lead, owner_name='owner', identities=[], documents=[])
    assert state['external_id']=='e' and state['owner']=='owner'
    assert parse_range_header(None) is None
    assert parse_range_header('bytes=10-20') == (10,20)
    assert parse_range_header('bytes=10-') == (10, 10 + 8 * 1024 * 1024 - 1)
    assert parse_range_header('bad') is None


def test_remaining_service_functions_and_ready(monkeypatch):
    from forge_backend.api.router import render_campaign_message
    from forge_backend.main import ready
    from forge_backend.models import SmsTemplate

    template = SmsTemplate(id='t', name='T', body='Hi {{name}} from {{company}}', version=1, active=True)
    lead = Lead(id='l', external_id='e', company_name='Acme', contact_name='Jane Doe')
    assert render_campaign_message(template, lead) == 'Hi Jane from Acme'

    class ReadyDb:
        def __init__(self): self.called=False
        async def execute(self, _stmt): self.called=True
    db=ReadyDb()
    result=run(ready(db))
    assert db.called and result['status']=='ready'

    # owner lookup
    db=QueueDb(scalars=['owner-id'])
    assert run(lead_identity.resolve_owner_id(db,'owner'))=='owner-id'
    assert run(lead_identity.resolve_owner_id(db,None)) is None

    # contact identity create/update/collision behavior
    lead=Lead(id='l1', external_id='e1')
    db=QueueDb(scalars=[None,None])
    run(lead_identity.upsert_contact_identities(db, lead, {'phones':['2125550100'],'emails':['A@B.COM']}))
    created=[x for x in db.added if isinstance(x,LeadContactIdentity)]
    assert len(created)==2
    same=LeadContactIdentity(id='i1',lead_id='l1',kind='phone',normalized_value='+12125550100',display_value='old',source='crm')
    other=LeadContactIdentity(id='i2',lead_id='other',kind='email',normalized_value='a@b.com',display_value='old',source='crm')
    db=QueueDb(scalars=[same,other])
    run(lead_identity.upsert_contact_identities(db, lead, {'phones':['2125550100'],'emails':['A@B.COM']}))
    assert same.display_value=='2125550100' and other.display_value=='old'

    # campaign recipient cancellation update executes
    db=QueueDb()
    run(lead_identity.cancel_pending_campaign_recipients(db, lead, 'stop'))
    assert len(db.executed)==1

    # inbound normal reply and unsubscribe branches
    lead.status='new'; lead.unsubscribed=False; lead.do_not_engage=False; lead.attempted=False
    db=QueueDb()
    status=run(lead_identity.mark_inbound_response(db,lead,'u','sms','hello'))
    assert status=='engaging' and lead.attempted

    phone_identity=LeadContactIdentity(id='pi',lead_id='l1',kind='phone',normalized_value='+12125550100',display_value='2125550100',source='crm')
    class UnsubDb(QueueDb):
        async def scalars(self,_stmt): return ScalarList([phone_identity])
        async def get(self,_model,_key): return None
    db=UnsubDb()
    status=run(lead_identity.mark_inbound_response(db,lead,'u','sms','STOP'))
    assert status=='ignore' and lead.unsubscribed and lead.do_not_engage


def test_campaign_schedule_next_pending(monkeypatch):
    now=datetime.now(timezone.utc)
    campaign=SimpleNamespace(id='c',min_delay_seconds=5,max_delay_seconds=5)
    recipient=SimpleNamespace(scheduled_for=None)
    db=QueueDb(scalars=[recipient])
    delay=run(campaign_engine.schedule_next_pending(db,campaign,now))
    assert delay==5 and recipient.scheduled_for==now+timedelta(seconds=5)
    assert run(campaign_engine.schedule_next_pending(QueueDb(scalars=[None]),campaign,now)) is None
