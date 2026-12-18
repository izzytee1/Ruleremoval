"""IONOS connection and existing scheduler email-only regression checks."""
import asyncio
from types import SimpleNamespace
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy import select
from test_routes_against_database import api
from test_email_campaigns import setup, create, add, update_window, BASE
from forge_backend.models import EmailCampaignRecipient
from forge_backend.services import mail_autoconnect as mail

@pytest.fixture(autouse=True)
def disable_test_lifecycle_workers(monkeypatch):
    from forge_backend.core.config import settings
    monkeypatch.setattr(settings, 'background_tasks_enabled', False)

@pytest.mark.parametrize('mx', ['mx00.ionos.com.', 'MX01.IONOS.COM.', 'mx00.1and1.com.'])
def test_ionos_detection_verifies_both_transports(monkeypatch, mx):
    monkeypatch.setattr(mail.dns.resolver, 'resolve', lambda *a, **k: [SimpleNamespace(exchange=mx)])
    calls=[]
    monkeypatch.setattr(mail, '_try_imap_login', lambda *a: calls.append(('imap',a)) or True)
    monkeypatch.setattr(mail, '_try_smtp_login', lambda *a: calls.append(('smtp',a)) or True)
    result=mail.autoconnect('test@example.org','test-only','auto')
    assert result.label == 'IONOS'
    assert calls == [('imap',('imap.ionos.com',993,'test@example.org','test-only')),('smtp',('smtp.ionos.com',465,'test@example.org','test-only',False))]

def test_ionos_spoofed_mx_never_gets_credentials(monkeypatch):
    monkeypatch.setattr(mail.dns.resolver,'resolve',lambda *a,**k:[SimpleNamespace(exchange='mx00.ionos.com.evil.example.')])
    monkeypatch.setattr(mail,'_try_candidate',lambda *a: pytest.fail('Unexpected login'))
    with pytest.raises(mail.UnsupportedProviderError): mail.autoconnect('test@example.org','test-only','auto')

def test_ionos_preset_stops_when_imap_login_fails(monkeypatch):
    monkeypatch.setattr(mail,'_try_imap_login',lambda *a:False)
    monkeypatch.setattr(mail,'_try_smtp_login',lambda *a:pytest.fail('SMTP after failed IMAP'))
    with pytest.raises(mail.MailAutoconnectError): mail.autoconnect('test@example.org','test-only','ionos')

def test_existing_scheduler_automatically_dispatches_email_only(api, monkeypatch):
    from forge_backend import main
    from forge_backend.services import email_campaign_engine as engine
    from dbfixtures import TEST_ORGANIZATION
    if not api.db._admin_url:
        pytest.skip("Durable scheduler reservation test requires isolated PostgreSQL")
    setup(api)
    campaign_id=create(api)
    assert add(api,campaign_id).json()['accepted']==1
    review=api.client.get(f'{BASE}/{campaign_id}/audience-review').json()
    assert api.client.post(f'{BASE}/{campaign_id}/state',json={'action':'start','reviewed_recipient_ids':[r['id'] for r in review]}).status_code==200
    api.db.run(lambda s:update_window(s,campaign_id))
    calls=[]
    async def orgs(): return [TEST_ORGANIZATION]
    async def stop(_): raise asyncio.CancelledError()
    monkeypatch.setattr(engine,'decrypt_secret',lambda _: 'test-only')
    monkeypatch.setattr(engine,'send_email',lambda **kw:calls.append(kw) or '<scheduler-test@example.org>')
    monkeypatch.setattr(main,'active_organization_ids',orgs)
    monkeypatch.setattr(main,'running_campaign_query',lambda:pytest.fail('Phone queue accessed in email-only mode'))
    async def scenario():
        db_engine=api.db._new_engine()
        monkeypatch.setattr(main,'get_session_factory',lambda:async_sessionmaker(db_engine,expire_on_commit=False))
        try:
            with monkeypatch.context() as scoped:
                scoped.setattr(main.asyncio,'sleep',stop)
                with pytest.raises(asyncio.CancelledError): await main.campaign_scheduler(email_only=True)
                with pytest.raises(asyncio.CancelledError): await main.campaign_scheduler(email_only=True)
        finally: await db_engine.dispose()
    asyncio.run(scenario())
    assert len(calls)==1
    assert calls[0]['to']=='jane@example.com'
    recipient = api.scalar(select(EmailCampaignRecipient))
    assert recipient.status == 'accepted' and recipient.sent_at is None and recipient.accepted_at is not None
    from forge_backend.models import OutboundReservation
    reservation = api.scalar(select(OutboundReservation).where(OutboundReservation.item_id == recipient.id))
    assert reservation is not None and reservation.state == 'recorded'
