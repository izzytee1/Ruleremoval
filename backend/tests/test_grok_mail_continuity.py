"""Company mailbox sync stays aligned with a simulated provider snapshot."""
from email.message import EmailMessage

import imaplib
import pytest
from sqlalchemy import select

from dbfixtures import temporary_database
from forge_backend.models import MailFolder, MailMessage, Mailbox, User
from forge_backend.services import mail_fetch
from forge_backend.services.mail_fetch import MailFetchError, sync_mailbox


class SnapshotImap:
    """One simulated IMAP mailbox. Tests replace `mail` between syncs."""

    mail = {"INBOX": {b"1": ("\\Seen", "One"), b"2": ("\\Seen", "Two")}, "Sent": {}}
    fail_login = False
    fail_folder = None

    def __init__(self, host, port, timeout=None, ssl_context=None):
        self.selected = None

    def login(self, username, password):
        if self.fail_login or password != "correct password":
            raise imaplib.IMAP4.error("login failed")

    def list(self):
        lines = [f'(\\HasNoChildren) "/" "{name}"'.encode() for name in self.mail]
        return "OK", lines

    def select(self, name, readonly=True):
        self.selected = name.strip('"')
        if self.selected == self.fail_folder:
            raise imaplib.IMAP4.abort("connection lost")
        if self.selected not in self.mail:
            return "NO", [b""]
        return "OK", [b"1"]

    def response(self, name):
        assert name == "UIDVALIDITY"
        return name, [b"100"]

    def uid(self, command, *args):
        if command == "SEARCH":
            uids = b" ".join(self.mail[self.selected])
            return "OK", [uids]
        assert command == "FETCH"
        uid = args[0]
        flags, subject = self.mail[self.selected][uid]
        message = EmailMessage()
        message["From"] = "sender@example.com"
        message["To"] = "rep@scottdaleinvestments.com"
        message["Subject"] = subject
        message.set_content("Body")
        header = f"1 (FLAGS ({flags}) BODY[] {{1}}".encode()
        return "OK", [(header, message.as_bytes())]

    def logout(self):
        pass


async def _sync(session):
    mailbox = await session.get(Mailbox, "mb")
    result = await sync_mailbox(session, mailbox, "correct password")
    await session.commit()
    return result


async def _stored(session):
    folders = list((await session.scalars(select(MailFolder))).all())
    messages = list((await session.scalars(select(MailMessage))).all())
    return folders, messages


def test_continuous_sync_updates_flags_and_drops_mail_the_provider_removed(monkeypatch):
    monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", SnapshotImap)
    SnapshotImap.mail = {"INBOX": {b"1": ("\\Seen", "One"), b"2": ("\\Seen", "Two")}, "Sent": {b"9": ("\\Seen", "Sent copy")}}
    SnapshotImap.fail_login = False
    SnapshotImap.fail_folder = None
    with temporary_database() as database:
        database.seed(
            User(id="rep", username="rep", email="rep@scottdaleinvestments.com", display_name="Rep", role="rep", active=True),
            Mailbox(id="mb", owner_user_id="rep", email_address="rep@scottdaleinvestments.com", display_name="Rep",
                    login_username="rep@scottdaleinvestments.com", imap_host="imap.example.test", imap_port=993, imap_use_ssl=True),
        )
        first = database.run(_sync)
        assert first["messages_imported"] == 3 and first["folders_synced"] == 2
        SnapshotImap.mail = {"INBOX": {b"2": ("\\Answered", "Two revised")}}
        second = database.run(_sync)
        folders, messages = database.run(_stored)
    assert second["messages_imported"] == 0 and second["folders_synced"] == 1
    assert {folder.remote_name for folder in folders} == {"INBOX"}
    assert len(messages) == 1
    assert messages[0].remote_uid == "100:2"
    assert messages[0].subject == "Two revised"
    assert messages[0].flags_json == ["\\Answered"]


def test_incomplete_sync_does_not_drop_stored_company_mail(monkeypatch):
    monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", SnapshotImap)
    SnapshotImap.mail = {"INBOX": {b"1": ("\\Seen", "One"), b"2": ("\\Seen", "Two")}, "Sent": {}}
    SnapshotImap.fail_login = False
    SnapshotImap.fail_folder = None
    with temporary_database() as database:
        database.seed(
            User(id="rep", username="rep", email="rep@scottdaleinvestments.com", display_name="Rep", role="rep", active=True),
            Mailbox(id="mb", owner_user_id="rep", email_address="rep@scottdaleinvestments.com", display_name="Rep",
                    login_username="rep@scottdaleinvestments.com", imap_host="imap.example.test", imap_port=993, imap_use_ssl=True),
        )
        assert database.run(_sync)["messages_imported"] == 2
        SnapshotImap.mail = {"INBOX": {b"2": ("\\Seen", "Two")}, "Sent": {}}
        SnapshotImap.fail_folder = "Sent"
        with pytest.raises(MailFetchError):
            database.run(_sync)
        _folders, messages = database.run(_stored)
    assert {message.remote_uid for message in messages} == {"100:1", "100:2"}


def test_private_and_send_only_mailboxes_never_open_the_provider(monkeypatch):
    def unreachable(*_args, **_kwargs):
        raise AssertionError("provider connection is not allowed")

    monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", unreachable)
    with temporary_database() as database:
        database.seed(
            User(id="rep", username="rep", email="rep@example.test", display_name="Rep", role="rep", active=True),
            Mailbox(id="private", owner_user_id="rep", email_address="rep@example.test", display_name="Private",
                    imap_host="imap.example.test", imap_port=993),
            Mailbox(id="blast", owner_user_id="rep", email_address="blast@scottdaleinvestments.com", display_name="Blast",
                    imap_host="imap.example.test", imap_port=993, send_only=True),
        )

        async def private(session):
            mailbox = await session.get(Mailbox, "private")
            await sync_mailbox(session, mailbox, "correct password")

        async def send_only(session):
            mailbox = await session.get(Mailbox, "blast")
            await sync_mailbox(session, mailbox, "correct password")

        with pytest.raises(MailFetchError, match="Private mail"):
            database.run(private)
        with pytest.raises(MailFetchError, match="Send-only"):
            database.run(send_only)
        assert database.run(lambda session: session.scalar(select(MailMessage.id))) is None
