import asyncio
from unittest.mock import AsyncMock
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from forge_backend.core.database import Base
from forge_backend.models import Mailbox, MailFolder, User
from forge_backend.services import inbound_sync, mail_fetch, mail_sync
from test_scanner_manual_ocr import LocalSession

class FakeIMAP:
    capabilities = (b'IMAP4REV1', b'MOVE', b'UIDPLUS')
    copyuid = b'22 4 9'
    def __init__(self): self.calls = []
    def login(self, *args): return 'OK', []
    def select(self, *args, **kwargs): return 'OK', []
    def response(self, name): return (name, [b'11' if name == 'UIDVALIDITY' else self.copyuid])
    def uid(self, *args):
        self.calls.append(args)
        if args[0] == 'STORE':
            return 'OK', [b'1 (UID 4 FLAGS (\\Seen))' if args[2] == '+FLAGS' else b'1 (UID 4 FLAGS ())']
        return 'OK', []
    def logout(self): pass

def test_imap_move_requires_uid_mapping(monkeypatch):
    client = FakeIMAP()
    monkeypatch.setattr(mail_fetch.imaplib, 'IMAP4_SSL', lambda *a, **kw: client)
    args = ('mail.test', 993, 'user', 'password', 'Inbox', 'Archive', '11:4')
    assert mail_fetch.move_message(*args) == '22:9'
    assert client.calls == [('MOVE', '4', '"Archive"')]
    client.copyuid = None
    with pytest.raises(mail_fetch.MailMoveUncertain): mail_fetch.move_message(*args)
    client.calls.clear()
    client.capabilities = (b'IMAP4REV1',)
    with pytest.raises(mail_fetch.MailFetchError): mail_fetch.move_message(*args)
    assert client.calls == []

def test_imap_seen_requires_confirmed_flags(monkeypatch):
    client = FakeIMAP()
    monkeypatch.setattr(mail_fetch.imaplib, 'IMAP4_SSL', lambda *a, **kw: client)
    args = ('mail.test', 993, 'user', 'password', 'Inbox', '11:4')
    mail_fetch.set_message_seen(*args, True)
    mail_fetch.set_message_seen(*args, False)
    assert [call[2] for call in client.calls] == ['+FLAGS', '-FLAGS']
    client.uid = lambda *args: ('OK', [])
    with pytest.raises(mail_fetch.MailMoveUncertain): mail_fetch.set_message_seen(*args, True)

def test_folder_copy_receives_lead_after_original_is_processed(monkeypatch):
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        session.add(User(id='u', username='u', email='u@example.test', display_name='U', role='rep'))
        mailbox = Mailbox(id='m', owner_user_id='u', email_address='u@scottdaleinvestments.com', display_name='U')
        inbox = MailFolder(id='inbox', mailbox_id='m', remote_name='INBOX', display_name='Inbox')
        archive = MailFolder(id='archive', mailbox_id='m', remote_name='Archive', display_name='Archive')
        session.add_all([mailbox, inbox, archive]); session.commit()
        db = LocalSession(session)
        payload = {'remote_uid':'1:1', 'message_id':'<test@example.test>', 'sender':{'address':'lead@example.test'}}
        first, _ = asyncio.run(mail_sync.upsert_message(db, mailbox, inbox, payload)); session.flush()
        copy, _ = asyncio.run(mail_sync.upsert_message(db, mailbox, archive, {**payload, 'remote_uid':'2:2'})); session.flush()
        file_lead = AsyncMock(return_value=('lead', 'u', 'engaging'))
        monkeypatch.setattr(inbound_sync, '_file_against_lead', file_lead)
        monkeypatch.setattr(inbound_sync, 'notify', AsyncMock())
        result = asyncio.run(inbound_sync.process_mail_messages(db))
        session.expire(copy, ['lead_id'])
        assert result['processed'] == 1 and first.lead_id == copy.lead_id == 'lead'
        file_lead.assert_awaited_once()
    engine.dispose()

def test_move_route_updates_only_after_provider_confirms(monkeypatch):
    from fastapi import HTTPException
    from forge_backend.api import router as api
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        user = User(id='u', username='u', email='u@example.test', display_name='U', role='rep')
        mailbox = Mailbox(id='m', owner_user_id='u', email_address='u@scottdaleinvestments.com', display_name='U', imap_host='imap.test', password_encrypted='encrypted')
        inbox = MailFolder(id='inbox', mailbox_id='m', remote_name='INBOX', display_name='Inbox')
        archive = MailFolder(id='archive', mailbox_id='m', remote_name='Archive', display_name='Archive')
        from forge_backend.models import MailMessage
        message = MailMessage(id='message', mailbox_id='m', folder_id='inbox', remote_uid='11:4')
        session.add_all([user, mailbox, inbox, archive, message]); session.commit()
        monkeypatch.setattr(api, 'decrypt_secret', lambda _: 'password')
        db = LocalSession(session)
        def uncertain(*args): raise mail_fetch.MailMoveUncertain('Check the mailbox')
        monkeypatch.setattr(mail_fetch, 'move_message', uncertain)
        with pytest.raises(HTTPException) as error:
            asyncio.run(api.update_email_message('message', api.MailMessageActionIn(action='move', folder='archive'), user, db))
        assert error.value.status_code == 409 and (message.folder_id, message.remote_uid) == ('inbox', '11:4')
        monkeypatch.setattr(mail_fetch, 'move_message', lambda *args: '22:9')
        asyncio.run(api.update_email_message('message', api.MailMessageActionIn(action='move', folder='archive'), user, db))
        assert (message.folder_id, message.remote_uid) == ('archive', '22:9')
    engine.dispose()
