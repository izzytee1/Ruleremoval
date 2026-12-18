"""Synthetic providers only. No real mail, local database, or network."""
import asyncio
from email.message import EmailMessage
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException
from sqlalchemy import inspect

from forge_backend.models import Mailbox
from forge_backend.services import private_mail, mail_fetch, mail_sync
from forge_backend.services.mailbox_access import is_company_mailbox


@pytest.mark.parametrize('address,expected', [
    ('work@scottdaleinvestments.com', True), (' Work@SCOTTDALEINVESTMENTS.COM ', True),
    ('work@scottdaleinvestments.com.evil.test', False), ('work@sub.scottdaleinvestments.com', False),
    ('@scottdaleinvestments.com', False), ('x@y@scottdaleinvestments.com', False),
    ('work@example.test', False),
])
def test_company_domain(address, expected):
    assert is_company_mailbox(address) is expected


def mailbox():
    return Mailbox(id='private', owner_user_id='rep', email_address='rep@example.test', enabled=True,
        send_only=False, imap_host='imap.example.test', imap_port=993, imap_use_ssl=True,
        login_username='rep@example.test', password_encrypted='synthetic')


def test_private_content_never_enters_sync_or_import(monkeypatch):
    db = SimpleNamespace(scalar=AsyncMock(), add=Mock())
    provider = AsyncMock()
    monkeypatch.setattr(mail_fetch, 'run_in_threadpool', provider)
    with pytest.raises(mail_fetch.MailFetchError):
        asyncio.run(mail_fetch.sync_mailbox(db, mailbox(), 'synthetic'))
    with pytest.raises(ValueError):
        asyncio.run(mail_sync.upsert_folder(db, mailbox(), 'INBOX', '1'))
    with pytest.raises(ValueError):
        asyncio.run(mail_sync.upsert_message(db, mailbox(), None, {}))
    provider.assert_not_awaited()
    db.scalar.assert_not_awaited()
    db.add.assert_not_called()


def test_private_provider_read_is_transient_and_owner_only(monkeypatch):
    monkeypatch.setattr(private_mail, 'decrypt_secret', lambda _: 'synthetic')
    provider = AsyncMock(return_value=[{'folder':'INBOX','uid_validity':'7','special_use':None,'messages':[
        {'remote_uid':'7:1','subject':'synthetic private', 'body_text':'body', 'body_html':'<img src="https://example.test">', 'flags':[]}
    ]}])
    monkeypatch.setattr(private_mail, 'run_in_threadpool', provider)
    with pytest.raises(HTTPException) as error:
        asyncio.run(private_mail.read_private_mail(mailbox(), SimpleNamespace(id='owner', role='owner')))
    assert error.value.status_code == 404
    provider.assert_not_awaited()
    folders, rows = asyncio.run(private_mail.read_private_mail(mailbox(), SimpleNamespace(id='rep')))
    assert inspect(folders[0]).transient and inspect(rows[0]).transient
    assert rows[0].lead_id is None and rows[0].subject == 'synthetic private'
    assert 'https://' not in rows[0].body_html
    assert rows[0].tracking_pixels_blocked == 1


def test_sent_copy_only_at_provider(monkeypatch):
    provider = Mock()
    provider.list.return_value = ('OK', [b'(\\Sent) "/" "Sent"'])
    provider.append.return_value = ('OK', [])
    monkeypatch.setattr(private_mail.imaplib, 'IMAP4_SSL', lambda *a, **kw: provider)
    message = EmailMessage()
    message['To'] = 'recipient@example.test'
    message.set_content('synthetic')
    assert private_mail.append_private_sent(mailbox(), 'synthetic', message, 'blind@example.test')
    assert b'Bcc: blind@example.test' in provider.append.call_args.args[3]
    provider.append.return_value = ('NO', [])
    message2 = EmailMessage(); message2.set_content('synthetic')
    assert not private_mail.append_private_sent(mailbox(), 'synthetic', message2, None)


def test_private_attachment_send_is_memory_only(monkeypatch):
    from base64 import b64encode
    from forge_backend.api import router
    db = SimpleNamespace(add=Mock(), commit=AsyncMock(), flush=AsyncMock())
    user = SimpleNamespace(id='rep', _forge_organization_id='org')
    box = mailbox()
    box.smtp_port = 465
    box.smtp_host = 'smtp.example.test'
    monkeypatch.setattr(router, 'resolve_sending_mailbox', AsyncMock(return_value=box))
    monkeypatch.setattr(router, 'require_email_recipient_access', AsyncMock(return_value=None))
    monkeypatch.setattr(router, 'decrypt_secret', lambda _: 'synthetic')
    reserve = AsyncMock(return_value='opaque-key')
    finish = AsyncMock()
    monkeypatch.setattr(router, 'reserve_manual_send', reserve)
    monkeypatch.setattr(router, 'finish_manual_send', finish)
    async def simulated_transport(fn, **kw):
        assert fn is router.send_email
        assert kw['attachments'] == [('note.txt', 'text/plain', b'synthetic content')]
        assert kw.get('html') is None
        return 'synthetic-provider-id'
    monkeypatch.setattr(router, 'run_in_threadpool', simulated_transport)
    payload = router.CommunicationEmailIn(from_mailbox=box.email_address, to='recipient@example.test', body='synthetic', attachments=[{
        'filename': 'note.txt', 'content_type': 'text/plain', 'content_base64': b64encode(b'synthetic content').decode()}])
    result = asyncio.run(router.communication_email_send(payload, user, db, 'synthetic-operation'))
    assert result['accepted'] and not result['sent'] and result['lead'] is None
    reserve.assert_awaited_once_with(db, user, 'email', 'synthetic-operation', private=True)
    finish.assert_awaited_once_with(db, 'opaque-key')
    db.add.assert_not_called()
    db.commit.assert_awaited_once()
    db.flush.assert_not_awaited()


@pytest.mark.parametrize('encoded,mime,status', [('%%%%', 'text/plain', 422), ('YWJj', 'application/pdf', 415), ('YWJjZA==', 'text/plain', 413)])
def test_invalid_memory_attachment_rejected(monkeypatch, encoded, mime, status):
    from forge_backend.api import router
    monkeypatch.setattr(router.settings, 'max_upload_bytes', 3)
    with pytest.raises(HTTPException) as error:
        router.decode_email_attachments([router.EmailAttachmentIn(filename='note.txt', content_type=mime, content_base64=encoded)])
    assert error.value.status_code == status
    assert 'note.txt' not in error.value.detail


def test_private_history_page_is_provider_only_and_has_no_date_cutoff(monkeypatch):
    monkeypatch.setattr(private_mail, 'decrypt_secret', lambda _: 'synthetic')
    provider = AsyncMock(return_value=[])
    monkeypatch.setattr(private_mail, 'run_in_threadpool', provider)
    assert asyncio.run(private_mail.read_private_mail(mailbox(), SimpleNamespace(id='rep'), page=3)) == ([], [])
    assert provider.call_args.kwargs == {'max_per_folder':500, 'offset_per_folder':1500}
    with pytest.raises(HTTPException) as error:
        asyncio.run(private_mail.read_private_mail(mailbox(), SimpleNamespace(id='other'), page=3))
    assert error.value.status_code == 404
    provider.assert_awaited_once()


def test_raw_private_history_page_and_offset(monkeypatch):
    from datetime import datetime, timezone
    from forge_backend.api import router
    from forge_backend.models import MailMessage
    box = mailbox()
    user = SimpleNamespace(id='rep')
    db = SimpleNamespace(get=AsyncMock(return_value=box), add=Mock(), commit=AsyncMock())
    monkeypatch.setattr(router, 'mailbox_accessible', AsyncMock(return_value=True))
    now = datetime.now(timezone.utc)
    rows = [MailMessage(id=f'm{i}', folder_id='folder', remote_uid=f'7:{i}', subject='synthetic', body_text='', imported_at=now) for i in range(4)]
    provider = AsyncMock(return_value=([], rows))
    monkeypatch.setattr(router, 'read_private_mail', provider)
    result = asyncio.run(router.list_mail_messages('private', user, db, folder_id='folder', limit=2,
        search=None, sender=None, lead_id=None, matched_only=False, since=None, until=None, history_page=4, offset=1))
    assert [m['id'] for m in result] == ['m2', 'm1']
    provider.assert_awaited_once_with(box, user, page=4)
    db.add.assert_not_called()
    db.commit.assert_not_awaited()
    monkeypatch.setattr(router, 'mailbox_accessible', AsyncMock(return_value=False))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(router.list_mail_messages('private', user, db, limit=2, history_page=4, offset=1))
    assert exc.value.status_code == 404
    provider.assert_awaited_once()


def test_private_definite_failure_records_only_reservation_and_unknown_stays_reserved(monkeypatch):
    from forge_backend.api import router
    from forge_backend.services.email_transport import EmailRejected, EmailTransportError
    db = SimpleNamespace(rollback=AsyncMock(), commit=AsyncMock(), add=Mock())
    finish = AsyncMock()
    monkeypatch.setattr(router, 'finish_manual_send', finish)
    error = asyncio.run(router.manual_email_failure(db, EmailRejected('SMTP rejected'), 'opaque-key', private=True))
    assert error.status_code == 422
    finish.assert_awaited_once_with(db, 'opaque-key')
    db.commit.assert_awaited_once()
    finish.reset_mock()
    db.commit.reset_mock()
    error = asyncio.run(router.manual_email_failure(db, EmailTransportError('Unknown acceptance'), 'opaque-key', private=True))
    assert error.status_code == 503
    finish.assert_not_awaited()
    db.commit.assert_not_awaited()
    db.add.assert_not_called()
