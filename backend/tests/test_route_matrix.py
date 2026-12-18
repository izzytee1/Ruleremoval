from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from forge_backend.api import phone_router, wa_router, router as api_router
from forge_backend.api.dependencies import current_user
from forge_backend.core.database import db_session
from forge_backend.core.config import settings
from forge_backend.main import app
from forge_backend.models import User
from forge_backend.services.mail_autoconnect import ConnectedMailbox
from routeutil import api_v1_routes


class Rows:
    def __init__(self, values=()): self.values=list(values)
    def all(self): return list(self.values)
    def scalars(self): return Rows(self.values)
    @property
    def rowcount(self): return len(self.values)


class EmptyDb:
    def get_bind(self):
        from types import SimpleNamespace
        return SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))

    def __init__(self):
        self.added=[]
        self.info={"organization_id":"test-organization"}
        from types import SimpleNamespace
        self.sync_session=SimpleNamespace(info=self.info)
    async def scalar(self, _stmt): return None
    async def scalars(self, _stmt): return Rows([])
    async def execute(self, _stmt, *_params): return Rows([])
    async def get(self, model, _key, *, with_for_update=None, populate_existing=False):
        return None
    def add(self, row): self.added.append(row)
    def _defaults(self):
        now=datetime.now(timezone.utc)
        for row in self.added:
            if hasattr(row,'id') and getattr(row,'id',None) is None: row.id=str(uuid4())
            for name in ('created_at','updated_at','occurred_at','sent_at','imported_at'):
                if hasattr(row,name) and getattr(row,name,None) is None:
                    try: setattr(row,name,now)
                    except Exception: pass
    async def flush(self): self._defaults()
    async def commit(self): self._defaults()
    async def refresh(self, _row): self._defaults()
    async def rollback(self): pass
    async def delete(self, _row): pass


PAYLOADS = {
    "LeadVisibilityIn": {"owner_leads_private": False},
    "PersonalEmailIn": {"allowed": False},
    "AutoPhoneSyncIn": {"device_id":"missing"},
    "SelectedPhoneHistoryIn": {"device_id":"missing"},
    "PrivateScheduleIn": {"request_id":"00000000-0000-4000-8000-000000000001","groups":[{"lead_id":"missing","addresses":["test@example.test"]}],"subject":"Synthetic","body":"Synthetic","start_at":"2030-01-01T12:00:00Z"},
    "PrivateScheduleAction": {"action":"pause"},
    "CampaignAudienceQuery": {"channel": "sms"},
    'ProfileIn': {'display_name':'owner','email':'owner@example.com'},
    'KeyIn': {'provider':'groq','secret':'sk-real-secret','label':'Primary'},
    'UserSettingsIn': {'default_call_enabled':True},
    'LeadSettingsIn': {'enabled':True},
    'SenderIdentityIn': {'email_address':'rep@example.com','display_name':'Rep'},
    'ModeIn': {'mode':'draft_only'},
    'GenerateDraftIn': {'lead_id':'missing','channel':'sms','inbound_text':'hello'},
    'ResolveDraftIn': {'action':'approve'},
    'IntentIn': {'action_type':'search_leads','payload':{'query':'acme'}},
    'CommandIn': {'text':'find acme'},
    'UserCreateIn': {'username':'rep1','email':'rep1@example.com','display_name':'Rep One','password':'synthetic-password'},
    'BridgeStartIn': {'kind':'phone'},
    'BridgePollIn': {'id':'0'*32,'secret':'x'*32},
    'PasswordResetIn': {'password':'synthetic-password'},
    'PasswordSetupIn': {'token':'x'*64,'password':'correcthorsebattery'},
    'AccountStateIn': {'active':False},
    'TranscribeIn': {'audio_wav_b64':'AA=='},
    'ChatIn': {'messages':[{'role':'user','content':'hello'}]},
    'LoginIn': {'username':'rep1','password':'correcthorsebattery'},
    'MailboxConnectIn': {'email_address':'rep@example.com','password':'correcthorsebattery'},
    'MailMessageActionIn': {'action':'read'},
    'EmailCampaignIn': {'name':'Email campaign','owner_user_id':'missing','sender_user_id':'missing','mailbox_id':'missing','template_id':'missing'},
    'EmailCampaignEdit': {'name':'Updated email campaign'},
    'EmailRecipientsIn': {'recipients':[{'lead_id':'missing','email_address':'test@example.test'}]},
    'EmailStateIn': {'action':'start'},
    'EmailReconciliationIn': {'confirmed_status':'failed'},
    'PreviewIn': {'channel':'email','prompt':'Test draft'},
    'LearningDecision': {'originator_name':'Test originator','originator_id':'1234567890','decision':'rejected_mca','reviewed':True},
    'MailDraftIn': {'mailbox_id':'missing','to':['test@example.test'],'subject':'Draft','body':'Test'},
    'ProfileCheckIn': {'phone_number':'+12125550100'},
    'BridgeRegisterIn': {'kind':'wa','token':'b'*48},
    'EmailInvalidIn': {'invalid':True,'reason':'Bounced'},
    'HeartbeatIn': {},
    'MessageTemplateIn': {'channel':'sms','name':'Test','body':'Hello'},
    'CampaignIn': {'name':'Campaign','owner_user_id':'owner','template_id':'template'},
    'CampaignDraftUpdateIn': {'name':'Updated campaign'},
    'CampaignStateIn': {'action':'start'},
    'PhoneClassificationIn': {'phone_number':'2125550100','classification':'mobile'},
    'MailboxIn': {'owner_user_id':'owner','email_address':'mail@example.com','display_name':'Mailbox'},
    'CampaignRecipientsBulkIn': {'recipients':[{'lead_id':'lead','phone_number':'2125550100'}]},
    'MailFolderImportIn': {'remote_name':'INBOX'},
    'MailMessageImportIn': {'remote_uid':'1'},
    'CommunicationCallIn': {'device_id':'device1','phone_number':'2125550100'},
    'CommunicationSmsIn': {'device_id':'device1','phone_number':'2125550100','body':'hello'},
    'CommunicationWhatsAppIn': {'phone_number':'2125550100','body':'hello'},
    'CommunicationEmailIn': {'from_mailbox':'mailbox','to':'to@example.com','body':'hello'},
    'LeadQualityAuditIn': {'leads':[]},
    'SmartPasteIn': {'text':'Company: Acme LLC'},
    'LeadRegistrySyncIn': {'leads':[]},
    'LeadProfileIn': {'expected_revision':1,'company':'Merchant','name':'','dba':'','bank_name':'','revenue_amount':None},
    'ContactIn': {'expected_revision':1,'kind':'phone','value':'2125550123','phone_type':'mobile'},
    'ContactDeleteIn': {'expected_revision':1},
    'ManualLeadIn': {'request_id':'00000000-0000-4000-8000-000000000001','company':'Test company'},
    'LeadFilters': {},
    'LeadImportIn': {'rows':[{'request_id':'00000000-0000-4000-8000-000000000001','company':'Test company'}]},
    'LeadRegistryStateIn': {'external_ids':[]},
    'LeadStatusIn': {'status':'engaging'},
    'LeadNoteIn': {'text':'Called back, wants a term sheet by Friday.'},
    'LeadAttemptIn': {'channel':'sms'},
    'LeadAssignmentIn': {'external_ids':['lead'],'mode':'unassign'},
    'InboundCommunicationIn': {'channel':'sms','contact':'2125550100','body':'hello'},
    'TrackingCreateIn': {'lead_id':'lead','recipient_email':'to@example.com'},
    'LeadSheetsSyncIn': {'names':[]},
    'LeadSheetActionIn': {'action':'archive','sheet_id':'missing','expected_name':'Sheet','expected_archived':False},
    'WorkspacePreferencesIn': {'expected_revision':0},
    'SearchSitesIn': {'expected_revision':0,'sites':[]},
    'CallDispositionIn': {'disposition':'answered'},
    'CallDtmfIn': {'digit':'5'},
    'IncomingCallIn': {'device_id':'phone-a','phone_number':'+12125550100'},
    'LiveTestIn': {'kind':'sms','phone_number':'+12125550100'},
    'PhoneRefreshIn': {},
    'ScanJobCreate': {},
    'ScanExportIn': {'result_ids': ['missing'], 'audit_ids': []},
    'ScanJobStateIn': {'action': 'pause'},
    'ScanReviewResolveIn': {'corrections': [{'field_name': 'revenue_amount', 'value_text': '88000', 'value_number': 88000}], 'resolution_note': 'verified'},
    'ScanDocumentIn': {'source_id': 'app.pdf', 'original_filename': 'app.pdf', 'sha256': '0' * 64},
    'ScanCompanyIn': {'company_key': 'Acme'},
    'ScannerEngineSyncIn': {},
    'V44ExtractIn': {'documents': []},
}


def body_model_name(field):
    # FastAPI exposed the declared type as ModelField.type_ through 0.11x and as
    # ModelField.field_info.annotation from 0.14x. Read whichever is present.
    annotation=getattr(field,'type_',None)
    if annotation is None:
        annotation=getattr(getattr(field,'field_info',None),'annotation',None)
    return getattr(annotation,'__name__','')


def body_payload(route):
    params=route.dependant.body_params
    if not params:
        return None
    if len(params)==1:
        name=body_model_name(params[0])
        if route.path == '/api/v1/leads/{external_id}/profile' and not name:
            name = 'LeadProfileIn'  # The route accepts full profile or exact favorite-only payload.
        assert name in PAYLOADS, f'No test payload registered for body model {name!r} on {route.path}'
        return PAYLOADS[name]
    return None


def concrete_path(path):
    # Account-request decisions require a UUID, even for a missing record.
    path=path.replace("{request_id}", "00000000-0000-4000-8000-000000000001")
    for key in ('conversation_id','attachment_id','campaign_id','mailbox_id','folder_id','call_id','external_id','document_id','token','user_id','identity_id','job_id'):
        path=path.replace('{'+key+'}', 'missing')
    return path


@pytest.fixture()
def route_client(monkeypatch, tmp_path):
    # This sweep intentionally makes more than the normal per-minute budget.
    # Rate-limit rejection is tested separately; every route must be reached here.
    monkeypatch.setattr(settings, 'request_rate_limit_per_minute', 10000)
    user=User(id='owner-user', username='owner', email='owner@example.com', display_name='owner', role='owner', active=True, created_at=datetime.now(timezone.utc))
    db=EmptyDb()
    user._forge_organization_id = 'test-organization'
    user._forge_permissions = set()
    async def user_override(): return user
    async def db_override(): yield db
    from forge_backend.api import key_pool_router
    async def fake_schema(_db):
        return None
    monkeypatch.setattr(key_pool_router, 'ensure_key_pool_schema', fake_schema)
    app.dependency_overrides[current_user]=user_override
    app.dependency_overrides[db_session]=db_override

    async def fake_phone_request(method, path, payload=None, query=None, authenticated=True, **_routing):
        if path == '/health': return {'ok':True,'service':'Phone Engine Bridge'}
        if path == '/devices': return {'ok':True,'devices':[]}
        return {'ok':True}
    monkeypatch.setattr(api_router, 'phone_request', fake_phone_request)
    monkeypatch.setattr(phone_router, 'phone_request', fake_phone_request)
    async def fake_wa_request(method, path, *args, **_kwargs):
        if method == 'POST' and path == '/send':
            from forge_backend.services.wa_engine import WaEngineError
            raise WaEngineError('Synthetic provider unavailable')
        return {'ok': True, 'linked': False}
    monkeypatch.setattr(wa_router, 'wa_request', fake_wa_request)
    monkeypatch.setattr(api_router, 'wa_request', fake_wa_request)

    # Route sweep, not a live network test: fake the real (blocking) IMAP/SMTP
    # probes the same way phone_request is faked above.
    def fake_autoconnect(email_address, _password):
        return ConnectedMailbox(label='fake', login_username=email_address, imap_host='imap.example.com',
                                 imap_port=993, imap_use_ssl=True, smtp_host='smtp.example.com', smtp_port=587, smtp_use_tls=True)
    async def fake_sync_mailbox(_db, mailbox, _password):
        mailbox.sync_state = 'connected'
        return {'folders_synced': 0, 'messages_imported': 0}
    monkeypatch.setattr(api_router, 'autoconnect', fake_autoconnect)
    monkeypatch.setattr(api_router, 'sync_mailbox', fake_sync_mailbox)

    old_root, old_backend = settings.storage_local_root, settings.storage_backend
    settings.storage_backend='local'; settings.storage_local_root=str(tmp_path/'storage')
    with TestClient(app) as client:
        yield client
    settings.storage_local_root, settings.storage_backend = old_root, old_backend
    app.dependency_overrides.clear()


def test_every_api_route_reaches_endpoint_without_validation_or_server_error(route_client):
    failures=[]
    exercised=[]
    for route in api_v1_routes(app):
        for method in sorted(route.methods):
            path=concrete_path(route.path)
            if route.path == '/api/v1/live/stream':
                # TestClient buffers an authenticated stream indefinitely.
                # Exercise its auth boundary here; test_live_events covers
                # streaming frames, disconnect and subscriber cleanup.
                override = app.dependency_overrides.pop(current_user)
                try:
                    response = route_client.request(method, path)
                    assert response.status_code == 401
                finally:
                    app.dependency_overrides[current_user] = override
                exercised.append((method, route.path, response.status_code))
                continue
            kwargs={}
            required_query = {"sender_id": "missing", "device_id": "missing", "kind": "messages"}
            kwargs["params"] = {param.name: required_query[param.name] for param in route.dependant.query_params if param.field_info.is_required()}
            body_names=[p.name for p in route.dependant.body_params]
            # Multipart/form endpoints.
            if route.path == '/api/v1/leads/{external_id}/documents':
                kwargs['files']={'file':('test.pdf',b'%PDF-1.4\n%%EOF','application/pdf')}
            elif route.path == '/api/v1/leads/import-workbook':
                from test_iphonelink18 import workbook
                kwargs['files']={'file':('leads.xlsx',workbook(),'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')}
            elif route.path == '/api/v1/communications/email/send-multipart':
                kwargs['data']={'from_mailbox':'missing','to':'to@example.com','subject':'Hi','body':'hello'}; kwargs['files']={'files':('note.txt',b'hello','text/plain')}
            elif route.path in {'/api/v1/scanner/jobs/{job_id}/upload', '/api/v1/scanner/jobs/{job_id}/ocr'}:
                kwargs['files']={'files':('app.pdf',b'%PDF-1.4\n%%EOF','application/pdf')}
            else:
                payload=body_payload(route)
                if payload is not None:
                    kwargs['json']=payload
            response=route_client.request(method,path,**kwargs)
            exercised.append((method,route.path,response.status_code))
            if response.status_code == 500:
                failures.append((method,route.path,response.status_code,response.text[:500],body_names))
            elif response.status_code == 422:
                try:
                    detail=response.json().get('detail')
                except Exception:
                    detail=None
                if isinstance(detail,list):
                    failures.append((method,route.path,response.status_code,response.text[:500],body_names))
    assert len(exercised) >= 75
    assert failures == []
