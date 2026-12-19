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
    validity = b"100"
    message_ids = {}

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
        return name, [type(self).validity]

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
        message_id = type(self).message_ids.get(uid)
        if message_id:
            message["Message-ID"] = message_id
        message.set_content("Body")
        header = f"1 (FLAGS ({flags}) BODY[] {{1}}".encode()
        return "OK", [(header, message.as_bytes())]

    def noop(self):
        self.untagged_responses = {"UIDVALIDITY": [type(self).validity]}
        return "OK", [b"NOOP"]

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


def test_interrupted_fetch_keeps_stored_mail_and_local_drafts(monkeypatch):
    class DropMidFolder(SnapshotImap):
        def uid(self, command, *args):
            if command == "FETCH" and args[0] == b"2":
                raise TimeoutError("timed out")
            return super().uid(command, *args)

    monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", SnapshotImap)
    SnapshotImap.mail = {"INBOX": {b"1": ("\\Seen", "One"), b"2": ("\\Seen", "Two")}, "Sent": {}}
    SnapshotImap.fail_login = False
    SnapshotImap.fail_folder = None
    with temporary_database() as database:
        database.seed(
            User(id="rep", username="rep", email="rep@scottdaleinvestments.com", display_name="Rep", role="rep", active=True),
            Mailbox(id="mb", owner_user_id="rep", email_address="rep@scottdaleinvestments.com", display_name="Rep",
                    login_username="rep@scottdaleinvestments.com", imap_host="imap.example.test", imap_port=993, imap_use_ssl=True,
                    sync_state="connected"),
        )
        assert database.run(_sync)["messages_imported"] == 2

        async def draft(session):
            folder = await session.scalar(select(MailFolder).where(MailFolder.remote_name == "INBOX"))
            session.add(MailMessage(id="draft", mailbox_id="mb", folder_id=folder.id, remote_uid="local-draft-inbox",
                                     subject="Unsent CRM draft"))
            await session.commit()

        database.run(draft)
        monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", DropMidFolder)
        with pytest.raises(MailFetchError):
            database.run(_sync)

        async def load(session):
            mailbox = await session.get(Mailbox, "mb")
            messages = list((await session.scalars(select(MailMessage))).all())
            return mailbox.sync_state, mailbox.last_sync_error, {(message.remote_uid, message.subject) for message in messages}

        state, error, stored = database.run(load)
    assert state == "connected" and error is None
    assert ("local-draft-inbox", "Unsent CRM draft") in stored
    assert {uid for uid, _subject in stored} >= {"100:1", "100:2", "local-draft-inbox"}


def test_uidvalidity_change_rebinds_the_message_and_keeps_the_draft(monkeypatch):
    monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", SnapshotImap)
    SnapshotImap.mail = {"INBOX": {b"1": ("\\Seen", "One")}}
    SnapshotImap.fail_login = False
    SnapshotImap.fail_folder = None
    SnapshotImap.validity = b"100"
    SnapshotImap.message_ids = {b"1": "<same@example.com>"}
    with temporary_database() as database:
        _company(database)
        assert database.run(_sync)["messages_imported"] == 1

        async def attribute(session):
            message = await session.scalar(select(MailMessage).where(MailMessage.remote_uid == "100:1"))
            message.lead_id = "L-1"
            session.add(MailMessage(id="draft", mailbox_id="mb", folder_id=message.folder_id,
                                     remote_uid="local-draft-inbox", subject="Unsent CRM draft"))
            await session.commit()
            return message.id

        original_id = database.run(attribute)
        SnapshotImap.validity = b"200"
        database.run(_sync)

        async def load(session):
            provider = await session.get(MailMessage, original_id)
            draft = await session.get(MailMessage, "draft")
            return provider, draft

        provider, draft = database.run(load)
    SnapshotImap.validity = b"100"
    SnapshotImap.message_ids = {}
    assert provider.remote_uid == "200:1" and provider.lead_id == "L-1" and provider.subject == "One"
    assert draft is not None and draft.remote_uid == "local-draft-inbox"


def test_uidvalidity_change_keeps_ambiguous_copies_instead_of_deleting_them(monkeypatch):
    monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", SnapshotImap)
    SnapshotImap.mail = {"INBOX": {b"1": ("\\Seen", "One"), b"2": ("\\Seen", "Two")}}
    SnapshotImap.fail_login = False
    SnapshotImap.fail_folder = None
    SnapshotImap.validity = b"100"
    SnapshotImap.message_ids = {b"1": "<dup@example.com>", b"2": "<dup@example.com>"}
    with temporary_database() as database:
        _company(database)
        assert database.run(_sync)["messages_imported"] == 2

        async def attribute(session):
            rows = list((await session.scalars(select(MailMessage))).all())
            for row in rows:
                row.lead_id = "L-" + row.remote_uid
            await session.commit()
            return {row.remote_uid: row.id for row in rows}

        original_ids = database.run(attribute)
        SnapshotImap.validity = b"200"
        database.run(_sync)

        async def load(session):
            rows = list((await session.scalars(select(MailMessage))).all())
            return {row.id: (row.remote_uid, row.lead_id) for row in rows}

        stored = database.run(load)
    SnapshotImap.validity = b"100"
    SnapshotImap.message_ids = {}
    assert stored[original_ids["100:1"]] == ("100:1", "L-100:1")
    assert stored[original_ids["100:2"]] == ("100:2", "L-100:2")
    assert {uid for uid, _lead in stored.values()} >= {"100:1", "100:2", "200:1", "200:2"}


def test_uidvalidity_change_during_a_folder_does_not_delete_mail(monkeypatch):
    class Flip(SnapshotImap):
        def response(self, name):
            if name != "UIDVALIDITY":
                return super().response(name)
            return name, [type(self).validity]

        def noop(self):
            type(self).validity = b"200"
            return super().noop()

    monkeypatch.setattr(mail_fetch, "SYNC_BATCH_SIZE", 1)
    monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", SnapshotImap)
    SnapshotImap.mail = {"INBOX": {b"1": ("\\Seen", "One"), b"2": ("\\Seen", "Two")}}
    SnapshotImap.fail_folder = None
    SnapshotImap.validity = b"100"
    SnapshotImap.message_ids = {}
    with temporary_database() as database:
        _company(database)
        assert database.run(_sync)["messages_imported"] == 2
        monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", Flip)
        with pytest.raises(MailFetchError, match="UIDVALIDITY"):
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


def _company(database):
    database.seed(
        User(id="rep", username="rep", email="rep@scottdaleinvestments.com", display_name="Rep", role="rep", active=True),
        Mailbox(id="mb", owner_user_id="rep", email_address="rep@scottdaleinvestments.com", display_name="Rep",
                login_username="rep@scottdaleinvestments.com", imap_host="imap.example.test", imap_port=993, imap_use_ssl=True),
    )


def test_company_provider_sync_preserves_crm_only_draft(monkeypatch):
    from datetime import datetime, timezone
    monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", SnapshotImap)
    SnapshotImap.mail = {"INBOX": {b"1": ("\\Seen", "Inbox note")}, "Drafts": {}}
    SnapshotImap.fail_login = False
    SnapshotImap.fail_folder = None
    saved = datetime(2026, 12, 18, tzinfo=timezone.utc)
    with temporary_database() as database:
        _company(database)
        database.seed(
            MailFolder(id="local-folder", mailbox_id="mb", remote_name="local-drafts-synthetic",
                       display_name="Drafts", special_use="\\Drafts"),
            MailMessage(id="draft", mailbox_id="mb", folder_id="local-folder", remote_uid="local-draft-synthetic",
                        subject="Unsent CRM draft", body_text="Keep me", lead_id="L-1", inbound_processed_at=saved,
                        flags_json=["draft"]),
            MailFolder(id="provider-drafts", mailbox_id="mb", remote_name="Drafts", display_name="Drafts",
                       special_use="\\Drafts"),
            MailMessage(id="provider-draft", mailbox_id="mb", folder_id="provider-drafts", remote_uid="local-draft-provider",
                        subject="Draft inside provider folder", lead_id="L-1", inbound_processed_at=saved,
                        flags_json=["draft"]),
            MailMessage(id="gone", mailbox_id="mb", folder_id="provider-drafts", remote_uid="100:9",
                        subject="Provider draft that left", lead_id="L-9", inbound_processed_at=saved),
        )
        summary = database.run(_sync)

        async def load(session):
            draft = await session.get(MailMessage, "draft")
            nested = await session.get(MailMessage, "provider-draft")
            removed = await session.get(MailMessage, "gone")
            folders = list((await session.scalars(select(MailFolder))).all())
            kept = await session.scalar(select(MailMessage).where(MailMessage.remote_uid == "100:1"))
            return draft, nested, removed, {folder.remote_name for folder in folders}, kept

        draft, nested, removed, names, kept = database.run(load)
    assert summary["folders_synced"] == 2 and summary["messages_imported"] == 1
    assert draft is not None and draft.subject == "Unsent CRM draft" and draft.lead_id == "L-1"
    assert draft.inbound_processed_at == saved and draft.body_text == "Keep me"
    assert nested is not None and nested.subject == "Draft inside provider folder" and nested.lead_id == "L-1"
    assert nested.inbound_processed_at == saved
    assert removed is None
    assert {"local-drafts-synthetic", "Drafts", "INBOX"} <= names
    assert kept is not None and kept.lead_id is None


def test_resync_keeps_provider_attribution_and_crm_drafts(monkeypatch):
    from datetime import datetime, timezone
    monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", SnapshotImap)
    SnapshotImap.mail = {"INBOX": {b"1": ("\\Seen", "One")}}
    SnapshotImap.fail_folder = None
    seen = datetime(2026, 12, 1, tzinfo=timezone.utc)
    with temporary_database() as database:
        _company(database)
        database.run(_sync)

        async def attribute(session):
            message = await session.scalar(select(MailMessage).where(MailMessage.remote_uid == "100:1"))
            folder = await session.get(MailFolder, message.folder_id)
            message.lead_id = "L-1"
            message.inbound_processed_at = seen
            session.add(MailMessage(id="draft", mailbox_id="mb", folder_id=folder.id, remote_uid="local-draft-inbox",
                                     subject="Unsent CRM draft", lead_id="L-1", inbound_processed_at=seen))
            await session.commit()

        database.run(attribute)
        SnapshotImap.mail = {"INBOX": {b"1": ("\\Answered", "One revised")}}
        database.run(_sync)

        async def load(session):
            provider = await session.scalar(select(MailMessage).where(MailMessage.remote_uid == "100:1"))
            draft = await session.get(MailMessage, "draft")
            return provider, draft

        provider, draft = database.run(load)
    assert provider.subject == "One revised" and provider.flags_json == ["\\Answered"]
    assert provider.lead_id == "L-1" and provider.inbound_processed_at == seen
    assert draft.subject == "Unsent CRM draft" and draft.lead_id == "L-1" and draft.inbound_processed_at == seen


def test_incomplete_list_or_fetch_does_not_delete_drafts_or_provider_mail(monkeypatch):
    monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", SnapshotImap)
    SnapshotImap.mail = {"INBOX": {b"1": ("\\Seen", "One"), b"2": ("\\Seen", "Two")}}
    SnapshotImap.fail_folder = None
    with temporary_database() as database:
        _company(database)
        database.seed(
            MailFolder(id="local-folder", mailbox_id="mb", remote_name="local-drafts-synthetic", display_name="Drafts"),
            MailMessage(id="draft", mailbox_id="mb", folder_id="local-folder", remote_uid="local-draft-synthetic",
                        subject="Unsent CRM draft"),
        )
        assert database.run(_sync)["messages_imported"] == 2

        class BrokenList(SnapshotImap):
            def list(self):
                return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b"not-a-list-line"]

        monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", BrokenList)
        with pytest.raises(MailFetchError, match="incomplete"):
            database.run(_sync)

        class MissingFetch(SnapshotImap):
            def uid(self, command, *args):
                if command == "FETCH" and args[0] == b"2":
                    return "OK", [None]
                return super().uid(command, *args)

        monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", MissingFetch)
        with pytest.raises(MailFetchError, match="incomplete"):
            database.run(_sync)
        _folders, messages = database.run(_stored)
    assert {message.remote_uid for message in messages} == {"local-draft-synthetic", "100:1", "100:2"}
    assert next(message.subject for message in messages if message.id == "draft") == "Unsent CRM draft"


def test_noselect_folder_is_not_treated_as_deleted(monkeypatch):
    monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", SnapshotImap)
    SnapshotImap.mail = {"INBOX": {b"1": ("\\Seen", "One")}, "Archive": {b"4": ("\\Seen", "Old")}}
    SnapshotImap.fail_folder = None
    with temporary_database() as database:
        _company(database)
        assert database.run(_sync)["messages_imported"] == 2

        class Noselect(SnapshotImap):
            def list(self):
                return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\Noselect) "/" "Archive"']

        monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", Noselect)
        Noselect.mail = {"INBOX": {b"1": ("\\Seen", "One")}}
        second = database.run(_sync)
        _folders, messages = database.run(_stored)
    assert second["messages_imported"] == 0
    assert {message.remote_uid for message in messages} == {"100:1", "100:4"}


def test_large_snapshot_deletes_absent_provider_mail_in_chunks_and_keeps_drafts(monkeypatch):
    monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", SnapshotImap)
    SnapshotImap.mail = {"INBOX": {b"1": ("\\Seen", "One")}}
    SnapshotImap.fail_folder = None
    with temporary_database() as database:
        _company(database)
        database.run(_sync)

        async def inflate(session):
            folder = await session.scalar(select(MailFolder).where(MailFolder.remote_name == "INBOX"))
            session.add(MailMessage(id="draft", mailbox_id="mb", folder_id=folder.id, remote_uid="local-draft-large",
                                     subject="Unsent CRM draft"))
            session.add_all([
                MailMessage(mailbox_id="mb", folder_id=folder.id, remote_uid=f"100:{uid}", subject="Extra")
                for uid in range(2, 503)
            ])
            await session.commit()

        database.run(inflate)
        database.run(_sync)

        async def load(session):
            messages = list((await session.scalars(select(MailMessage))).all())
            return {(message.remote_uid, message.subject) for message in messages}

        stored = database.run(load)
    assert stored == {("100:1", "One"), ("local-draft-large", "Unsent CRM draft")}
