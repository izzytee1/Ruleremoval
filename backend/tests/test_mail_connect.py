"""Every-rep-can-connect-their-own-inbox, function by function.

Covers the pieces that didn't exist before: encrypting a stored mailbox
password, guessing IMAP/SMTP servers for an arbitrary provider, actually
logging in to prove a guess works, parsing a real fetched message, and the
two routes (connect + resync) that tie it all together — driven against a
real SQLite database, the same pattern the rest of this suite uses.
"""

from __future__ import annotations

from forge_backend.models import User

import imaplib
import smtplib
from email.message import EmailMessage

import pytest
from sqlalchemy import select

from dbfixtures import temporary_database
from forge_backend.core.crypto import decrypt_secret, encrypt_secret
from forge_backend.core.mail_autoconfig import TransportCandidate, UnsupportedProviderError, guess_candidates
from forge_backend.models import ActivityEvent, MailFolder, MailMessage, Mailbox
from forge_backend.services import mail_autoconnect, mail_fetch
from forge_backend.services.mail_autoconnect import ConnectedMailbox, MailAutoconnectError, autoconnect
from forge_backend.services.mail_fetch import list_and_fetch, parse_message, sync_mailbox
from test_routes_against_database import ADMIN, REP, owner, api  # noqa: F401  (shared fixture)


# --------------------------------------------------------------------------
# core/crypto.py
# --------------------------------------------------------------------------

def test_a_password_encrypts_and_decrypts_back_to_itself():
    token = encrypt_secret("hunter2")
    assert token != "hunter2"
    assert decrypt_secret(token) == "hunter2"


def test_thesame_password_encrypts_differently_each_time():
    assert encrypt_secret("hunter2") != encrypt_secret("hunter2")


def test_an_empty_password_encrypts_and_decrypts_to_empty():
    assert encrypt_secret("") == ""
    assert decrypt_secret("") == ""


def test_a_tampered_or_garbage_token_never_decrypts():
    token = encrypt_secret("hunter2")
    tampered = token[:-1] + ("0" if token[-1] != "0" else "1")
    assert decrypt_secret(tampered) == ""
    assert decrypt_secret("not-a-real-token") == ""


# --------------------------------------------------------------------------
# core/mail_autoconfig.py
# --------------------------------------------------------------------------

def test_candidates_are_guessed_from_the_email_domain():
    candidates = guess_candidates("rep@example.com")
    assert all(isinstance(c, TransportCandidate) for c in candidates)
    hosts = {(c.imap_host, c.smtp_host) for c in candidates}
    assert ("imap.example.com", "smtp.example.com") in hosts
    assert ("mail.example.com", "mail.example.com") in hosts
    assert all(c.imap_port == 993 for c in candidates)


@pytest.mark.parametrize("email", [
    "rep@gmail.com", "rep@GoogleMail.com", "rep@outlook.com", "rep@hotmail.com", "rep@live.com",
])
def test_google_and_microsoft_addresses_are_rejected_up_front(email):
    with pytest.raises(UnsupportedProviderError):
        guess_candidates(email)


@pytest.mark.parametrize("email", ["not-an-email", "@example.com", "rep@"])
def test_an_address_with_no_real_domain_is_rejected(email):
    with pytest.raises(ValueError):
        guess_candidates(email)


def test_candidates_contain_no_duplicate_server_combinations():
    candidates = guess_candidates("rep@example.com")
    keys = [(c.imap_host, c.imap_port, c.smtp_host, c.smtp_port) for c in candidates]
    assert len(keys) == len(set(keys))


# --------------------------------------------------------------------------
# services/mail_autoconnect.py — the real connect attempt
# --------------------------------------------------------------------------

class FakeImap:
    """Stands in for imaplib.IMAP4_SSL. logins accepted only for one exact host."""

    accepted_host: str | None = None

    def __init__(self, host, port, timeout=None, ssl_context=None):
        self.host = host
        if host != FakeImap.accepted_host:
            raise OSError(f"no such host {host}")

    def login(self, username, password):
        if password != "correct password":
            raise imaplib.IMAP4.error("login failed")

    def logout(self):
        pass


class FakeSmtp:
    """Stands in for both smtplib.SMTP (587, STARTTLS) and smtplib.SMTP_SSL
    (465, implicit TLS) -- accepts the extra positional args the real
    SMTP_SSL.__init__ passes through to SMTP.__init__ (local_hostname,
    source_address) that plain SMTP() never uses."""

    accepted_host: str | None = None

    def __init__(self, host, port, local_hostname=None, timeout=None, source_address=None, **_kwargs):
        self.host = host
        if host != FakeSmtp.accepted_host:
            raise OSError(f"no such host {host}")

    def starttls(self, *, context):
        pass

    def login(self, username, password):
        if password != "correct password":
            raise smtplib.SMTPAuthenticationError(535, b"bad credentials")

    def quit(self):
        pass


@pytest.fixture()
def fake_transport(monkeypatch):
    monkeypatch.setattr(mail_autoconnect.imaplib, "IMAP4_SSL", FakeImap)
    monkeypatch.setattr(mail_autoconnect.smtplib, "SMTP", FakeSmtp)
    monkeypatch.setattr(mail_autoconnect.smtplib, "SMTP_SSL", FakeSmtp)
    yield
    FakeImap.accepted_host = None
    FakeSmtp.accepted_host = None


def test_autoconnect_finds_the_first_candidate_that_really_logs_in(fake_transport):
    FakeImap.accepted_host = "imap.example.com"
    FakeSmtp.accepted_host = "smtp.example.com"
    result = autoconnect("rep@example.com", "correct password")
    assert isinstance(result, ConnectedMailbox)
    assert result.imap_host == "imap.example.com" and result.smtp_host == "smtp.example.com"
    assert result.login_username == "rep@example.com"


def test_autoconnect_skips_a_candidate_whose_smtp_side_refuses(fake_transport):
    # imap.example.com/smtp.example.com's IMAP will accept, but its SMTP host
    # is wrong, so autoconnect must move on to the next guessed pair instead
    # of reporting a mailbox that can receive but never send.
    FakeImap.accepted_host = "imap.example.com"
    FakeSmtp.accepted_host = "mail.example.com"
    result = autoconnect("rep@example.com", "correct password")
    assert result.smtp_host == "mail.example.com"


def test_autoconnect_raises_with_the_wrong_password(fake_transport):
    FakeImap.accepted_host = "imap.example.com"
    FakeSmtp.accepted_host = "smtp.example.com"
    with pytest.raises(MailAutoconnectError):
        autoconnect("rep@example.com", "wrong password")


def test_autoconnect_raises_when_no_candidate_host_exists(fake_transport):
    with pytest.raises(MailAutoconnectError) as exc:
        autoconnect("rep@example.com", "correct password")
    assert "imap.example.com" in str(exc.value)


def test_autoconnect_never_touches_the_network_for_a_blocked_provider(monkeypatch):
    def unreachable(*_args, **_kwargs):
        raise AssertionError("must not attempt a connection for a blocked provider")
    monkeypatch.setattr(mail_autoconnect.imaplib, "IMAP4_SSL", unreachable)
    monkeypatch.setattr(mail_autoconnect.smtplib, "SMTP", unreachable)
    monkeypatch.setattr(mail_autoconnect.smtplib, "SMTP_SSL", unreachable)
    with pytest.raises(UnsupportedProviderError):
        autoconnect("rep@gmail.com", "whatever")


# --------------------------------------------------------------------------
# services/mail_fetch.py — parsing a real message
# --------------------------------------------------------------------------

def _raw(message: EmailMessage) -> bytes:
    return message.as_bytes()


def test_parse_message_reads_a_plain_text_email():
    message = EmailMessage()
    message["From"] = "Sender <sender@example.com>"
    message["To"] = "rep@example.com"
    message["Subject"] = "Hello"
    message["Message-ID"] = "<abc@example.com>"
    message["Date"] = "Mon, 14 Sep 2026 10:00:00 +0000"
    message.set_content("Plain body")

    payload = parse_message(_raw(message), "42")
    assert payload["remote_uid"] == "42"
    assert payload["message_id"] == "<abc@example.com>"
    assert payload["subject"] == "Hello"
    assert payload["body_text"] == "Plain body\n"
    assert payload["body_html"] == ""
    assert payload["sender"] == {"name": "Sender", "address": "sender@example.com"}
    assert payload["recipients"]["to"] == [{"name": "", "address": "rep@example.com"}]
    assert payload["attachments"] == []


def test_parse_message_reads_html_and_an_attachment():
    message = EmailMessage()
    message["From"] = "sender@example.com"
    message["To"] = "rep@example.com"
    message["Subject"] = "With attachment"
    message.set_content("Plain fallback")
    message.add_alternative("<p>Rich body</p>", subtype="html")
    message.add_attachment(b"file bytes", maintype="text", subtype="plain", filename="notes.txt")

    payload = parse_message(_raw(message), "7")
    assert payload["body_text"].strip() == "Plain fallback"
    assert "Rich body" in payload["body_html"]
    assert payload["attachments"] == [{"filename": "notes.txt", "content_type": "text/plain", "size": len(b"file bytes")}]


def test_parse_message_reads_an_encoded_subject():
    message = EmailMessage()
    message["From"] = "sender@example.com"
    message["To"] = "rep@example.com"
    message["Subject"] = "Café update"
    message.set_content("Body")
    payload = parse_message(_raw(message), "1")
    assert payload["subject"] == "Café update"


@pytest.mark.parametrize("line,expected", [
    (b'(\\HasNoChildren) "/" "INBOX"', "INBOX"),
    (b'(\\HasChildren) "/" "INBOX/Archive"', "INBOX/Archive"),
    (b'(\\Noselect) "/" "[Gmail]"', "[Gmail]"),
])
def test_folder_names_parse_out_of_list_response_lines(line, expected):
    assert mail_fetch._folder_name_from_list_line(line) == expected


# --------------------------------------------------------------------------
# services/mail_fetch.py — a full (fake) IMAP session
# --------------------------------------------------------------------------

class FakeSession:
    """Stands in for an imaplib.IMAP4_SSL connection across one sync."""

    def __init__(self, host, port, timeout=None, ssl_context=None):
        self.host = host
        self.logged_in = False
        self.selected = None

    def login(self, username, password):
        if password != "correct password":
            raise imaplib.IMAP4.error("login failed")
        self.logged_in = True

    def list(self):
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren) "/" "Sent"']

    def select(self, name, readonly=True):
        self.selected = name
        return "OK", [b"1"]

    def response(self, name):
        assert name == "UIDVALIDITY"
        return name, [b"100"]

    def uid(self, command, *args):
        if command == "SEARCH":
            return self.search(*args)
        assert command == "FETCH"
        return self.fetch(*args)

    def search(self, charset, criterion):
        assert criterion == 'ALL'
        if self.selected == '"INBOX"':
            return "OK", [b"1 2"]
        return "OK", [b""]

    def fetch(self, uid, parts):
        assert parts == "(UID FLAGS BODY.PEEK[])"
        message = EmailMessage()
        message["From"] = "sender@example.com"
        message["To"] = "rep@example.com"
        message["Subject"] = f"Message {uid.decode()}"
        message.set_content("Body")
        return "OK", [(b"1 (FLAGS (\\Seen) BODY[] {123}", message.as_bytes())]

    def logout(self):
        pass


def test_list_and_fetch_pulls_messages_from_every_folder(monkeypatch):
    monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", FakeSession)
    folders = list_and_fetch("imap.example.com", 993, "rep@example.com", "correct password")
    assert [f["folder"] for f in folders] == ["INBOX", "Sent"]
    assert len(folders[0]["messages"]) == 2
    assert [m["remote_uid"] for m in folders[0]["messages"]] == ["100:1", "100:2"]
    assert folders[0]["messages"][0]["flags"] == ["\\Seen"]
    assert folders[0]["uid_validity"] == "100"
    assert folders[1]["messages"] == []


def test_list_and_fetch_raises_on_a_bad_login(monkeypatch):
    monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", FakeSession)
    with pytest.raises(mail_fetch.MailFetchError):
        list_and_fetch("imap.example.com", 993, "rep@example.com", "wrong password")


def test_list_and_fetch_raises_when_the_server_is_unreachable(monkeypatch):
    def unreachable(*_args, **_kwargs):
        raise OSError("no route to host")
    monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", unreachable)
    with pytest.raises(mail_fetch.MailFetchError):
        list_and_fetch("imap.example.com", 993, "rep@example.com", "correct password")


async def _all(session, model):
    return list((await session.scalars(select(model))).all())


def test_sync_mailbox_writes_real_folders_and_messages(monkeypatch):
    monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", FakeSession)
    with temporary_database() as database:
        database.seed_identity(User(id=owner, username="fixture-owner", email="fixture-owner@example.test", display_name="Synthetic User", role="owner"))
        database.seed(Mailbox(id="mb-1", owner_user_id=owner, email_address="rep@scottdaleinvestments.com",
                              display_name="Rep", imap_host="imap.example.com", imap_port=993))

        async def run(session):
            mailbox = await session.get(Mailbox, "mb-1")
            summary = await sync_mailbox(session, mailbox, "correct password")
            await session.commit()
            return summary

        summary = database.run(run)
        assert summary == {"folders_synced": 2, "messages_imported": 2}

        folders = database.run(lambda session: _all(session, MailFolder))
        assert {f.remote_name for f in folders} == {"INBOX", "Sent"}
        messages = database.run(lambda session: _all(session, MailMessage))
        assert len(messages) == 2
        assert {m.subject for m in messages} == {"Message 1", "Message 2"}

        mailbox = database.run(lambda session: session.get(Mailbox, "mb-1"))
        assert mailbox.sync_state == "connected" and mailbox.last_sync_at is not None

        # Running again must not duplicate the same messages (same remote_uid).
        summary_again = database.run(run)
        assert summary_again["messages_imported"] == 0
        assert len(database.run(lambda session: _all(session, MailMessage))) == 2


def test_sync_mailbox_records_the_error_state_on_failure(monkeypatch):
    monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", FakeSession)
    with temporary_database() as database:
        database.seed_identity(User(id=owner, username="fixture-owner", email="fixture-owner@example.test", display_name="Synthetic User", role="owner"))
        database.seed(Mailbox(id="mb-1", owner_user_id=owner, email_address="rep@scottdaleinvestments.com",
                              display_name="Rep", imap_host="imap.example.com", imap_port=993))

        async def run(session):
            mailbox = await session.get(Mailbox, "mb-1")
            await sync_mailbox(session, mailbox, "wrong password")

        with pytest.raises(mail_fetch.MailFetchError):
            database.run(run)


# --------------------------------------------------------------------------
# The routes: connect + resync, end to end
# --------------------------------------------------------------------------

def fake_connected(**overrides):
    base = dict(label="imap.example.com / smtp.example.com:587", login_username="rep@example.com",
                imap_host="imap.example.com", imap_port=993, imap_use_ssl=True,
                smtp_host="smtp.example.com", smtp_port=587, smtp_use_tls=True)
    base.update(overrides)
    return ConnectedMailbox(**base)


def test_a_rep_connects_their_own_mailbox_and_it_is_synced_immediately(api, monkeypatch):
    from forge_backend.api import router as api_router

    monkeypatch.setattr(api_router, "autoconnect", lambda email, password: fake_connected(login_username=email))

    async def fake_sync(_db, mailbox, _password):
        mailbox.sync_state = "connected"
        return {"folders_synced": 2, "messages_imported": 5}
    monkeypatch.setattr(api_router, "sync_mailbox", fake_sync)

    response = api.client.post("/api/v1/mailboxes/connect", json={
        "email_address": "Rep@ScottdaleInvestments.com", "password": "correct password", "display_name": "My Inbox"})
    assert response.status_code == 200
    body = response.json()
    assert body["email_address"] == "rep@scottdaleinvestments.com" and body["messages_imported"] == 5

    stored = api.scalar(select(Mailbox))
    assert stored.owner_user_id == owner  # the "api" fixture's default actor
    assert stored.sync_state == "connected"
    assert decrypt_secret(stored.password_encrypted) == "correct password"
    assert stored.smtp_host == "smtp.example.com" and stored.imap_host == "imap.example.com"

    event = api.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "mailbox_connected"))
    assert event is not None


def test_private_gmail_is_refused_without_opt_in_or_connection_attempt(api, monkeypatch):
    # Personal email defaults off; provider-specific rejection is tested above.
    monkeypatch.setattr(mail_autoconnect.imaplib, "IMAP4_SSL",
                         lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not touch the network")))
    monkeypatch.setattr(mail_autoconnect.smtplib, "SMTP",
                         lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not touch the network")))

    response = api.client.post("/api/v1/mailboxes/connect", json={
        "email_address": "rep@gmail.com", "password": "whatever"})
    assert response.status_code == 403


def test_connecting_with_the_wrong_password_reports_unavailable_not_success(api, monkeypatch):
    from forge_backend.api import router as api_router

    def fail(email, password):
        raise MailAutoconnectError(f"Could not connect automatically. Tried: imap.example.com")
    monkeypatch.setattr(api_router, "autoconnect", fail)

    response = api.client.post("/api/v1/mailboxes/connect", json={
        "email_address": "rep@scottdaleinvestments.com", "password": "wrong"})
    assert response.status_code == 503
    assert api.count(Mailbox) == 0


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_a_rep_cannot_take_over_another_operators_already_connected_mailbox(api, monkeypatch):
    from forge_backend.api import router as api_router
    monkeypatch.setattr(api_router, "autoconnect", lambda e, p: fake_connected())
    api.db.seed(Mailbox(id="owned", owner_user_id=owner, email_address="shared@scottdaleinvestments.com", display_name="Shared"))

    response = api.client.post("/api/v1/mailboxes/connect", json={
        "email_address": "shared@scottdaleinvestments.com", "password": "correct password"})
    assert response.status_code == 409


def test_connecting_with_a_malformed_email_address_is_a_validation_error(api):
    response = api.client.post("/api/v1/mailboxes/connect", json={
        "email_address": "not-an-email", "password": "whatever"})
    assert response.status_code == 422


def test_a_connect_whose_first_sync_fails_still_keeps_the_mailbox_with_an_error(api, monkeypatch):
    from forge_backend.api import router as api_router
    monkeypatch.setattr(api_router, "autoconnect", lambda email, password: fake_connected(login_username=email))

    async def failing_sync(_db, _mailbox, _password):
        raise mail_fetch.MailFetchError("Email login was refused")
    monkeypatch.setattr(api_router, "sync_mailbox", failing_sync)

    response = api.client.post("/api/v1/mailboxes/connect", json={
        "email_address": "rep@scottdaleinvestments.com", "password": "correct password"})
    assert response.status_code == 502

    stored = api.scalar(select(Mailbox))
    assert stored.sync_state == "error" and stored.last_sync_error == "Email login was refused"


def test_resyncing_pulls_mail_again_for_the_owner(api, monkeypatch):
    from forge_backend.api import router as api_router
    api.db.seed(Mailbox(id="mb-1", owner_user_id=owner, email_address="rep@scottdaleinvestments.com", display_name="Rep",
                        imap_host="imap.example.com", imap_port=993,
                        password_encrypted=encrypt_secret("correct password")))

    async def fake_sync(_db, mailbox, password):
        assert password == "correct password"
        mailbox.sync_state = "connected"
        return {"folders_synced": 1, "messages_imported": 3}
    monkeypatch.setattr(api_router, "sync_mailbox", fake_sync)

    response = api.client.post("/api/v1/mailboxes/mb-1/sync")
    assert response.status_code == 200 and response.json()["messages_imported"] == 3


def test_resyncing_a_mailbox_that_was_never_connected_is_unavailable(api):
    api.db.seed(Mailbox(id="mb-1", owner_user_id=owner, email_address="rep@scottdaleinvestments.com", display_name="Rep"))
    response = api.client.post("/api/v1/mailboxes/mb-1/sync")
    assert response.status_code == 503


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_a_rep_cannot_resync_someone_elses_mailbox(api):
    api.db.seed(Mailbox(id="theirs", owner_user_id=ADMIN, email_address="a@example.com", display_name="A",
                        password_encrypted=encrypt_secret("secret")))
    response = api.client.post("/api/v1/mailboxes/theirs/sync")
    assert response.status_code == 404


def test_a_failed_resync_marks_the_mailbox_with_an_error_and_reports_it(api, monkeypatch):
    from forge_backend.api import router as api_router
    api.db.seed(Mailbox(id="mb-1", owner_user_id=owner, email_address="rep@scottdaleinvestments.com", display_name="Rep",
                        imap_host="imap.example.com",
                        password_encrypted=encrypt_secret("correct password")))

    async def fake_sync(_db, _mailbox, _password):
        raise mail_fetch.MailFetchError("Email login was refused")
    monkeypatch.setattr(api_router, "sync_mailbox", fake_sync)

    response = api.client.post("/api/v1/mailboxes/mb-1/sync")
    assert response.status_code == 502

    stored = api.scalar(select(Mailbox))
    assert stored.sync_state == "error" and stored.last_sync_error == "Email login was refused"


@pytest.mark.parametrize("line,expected", [
    (b'(\\HasNoChildren) "." "Sent Items"', "Sent Items"),
    (b'(\\HasNoChildren) NIL "Personal Mail"', "Personal Mail"),
    (b'(\\HasNoChildren) "/" "Quoted \\"Name\\""', 'Quoted "Name"'),
])
def test_list_folder_quoted_names_and_delimiters(line, expected):
    assert mail_fetch._folder_name_from_list_line(line) == expected


def test_uidvalidity_change_never_reuses_remote_identity(monkeypatch):
    class NewGeneration(FakeSession):
        def response(self, name):
            return name, [b"200"]

    monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", FakeSession)
    old = list_and_fetch("imap.example.test", 993, "rep@example.test", "correct password")
    monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", NewGeneration)
    new = list_and_fetch("imap.example.test", 993, "rep@example.test", "correct password")
    assert {row["remote_uid"] for row in old[0]["messages"]}.isdisjoint(
        row["remote_uid"] for row in new[0]["messages"])


@pytest.mark.parametrize("stage", ["search", "fetch", "uidvalidity"])
def test_imap_partial_failure_is_not_reported_as_success(monkeypatch, stage):
    class BrokenSession(FakeSession):
        def response(self, name):
            return (name, [None]) if stage == "uidvalidity" else super().response(name)

        def uid(self, command, *args):
            if command.lower() == stage:
                raise imaplib.IMAP4.abort("connection lost")
            return super().uid(command, *args)

    monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", BrokenSession)
    with pytest.raises(mail_fetch.MailFetchError):
        list_and_fetch("imap.example.test", 993, "rep@example.test", "correct password")


def test_unknown_message_charset_does_not_abort_mailbox():
    raw = b"From: a@example.test\r\nContent-Type: text/plain; charset=unknown-charset\r\n\r\nhello"
    assert parse_message(raw, "1:9")["body_text"] == "hello"


def test_full_history_provider_pages_include_older_uids(monkeypatch):
    class FullHistorySession(FakeSession):
        def search(self, charset, criterion):
            assert criterion == 'ALL'
            return 'OK', [b'1 2 3 4 5'] if self.selected == '"INBOX"' else [b'']
    monkeypatch.setattr(mail_fetch.imaplib, 'IMAP4_SSL', FullHistorySession)
    pages = []
    for page in range(4):
        folders = list_and_fetch('imap.example.test', 993, 'rep@example.test', 'correct password',
            max_per_folder=2, offset_per_folder=page*2)
        pages.append([row['remote_uid'] for row in folders[0]['messages']])
    assert pages == [['100:4','100:5'], ['100:2','100:3'], ['100:1'], []]


def test_full_history_fetch_exceeds_old_cap_in_bounded_batches(monkeypatch):
    class LargeHistory(FakeSession):
        def search(self, charset, criterion):
            assert criterion == "ALL"
            return "OK", [b" ".join(str(i).encode() for i in range(1, 1002)) if self.selected == '"INBOX"' else b""]

    monkeypatch.setattr(mail_fetch.imaplib, "IMAP4_SSL", LargeHistory)
    batches = list(mail_fetch._fetch_folder_batches("imap.example.test", 993, "rep@example.test", "correct password"))
    assert all(len(batch["messages"]) <= mail_fetch.SYNC_BATCH_SIZE for batch in batches)
    uids = [message["remote_uid"] for batch in batches for message in batch["messages"]]
    assert uids == [f"100:{i}" for i in range(1, 1002)]
    assert batches[-1]["folder"] == "Sent" and not batches[-1]["messages"]


def test_work_sync_streams_every_batch_to_storage(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def transaction():
        yield

    mailbox = Mailbox(id="work", owner_user_id=owner, email_address="rep@scottdaleinvestments.com",
                      imap_host="imap.example.test", imap_port=993)
    def batches(*args, **kwargs):
        for i in range(6):
            yield {"folder": "INBOX", "uid_validity": "100", "messages": [
                {"remote_uid": f"100:{n}"} for n in range(i * 100 + 1, (i + 1) * 100 + 1)]}
    monkeypatch.setattr(mail_fetch, "_fetch_folder_batches", batches)
    upsert = AsyncMock(return_value=(None, True))

    class StoredFolder:
        id = "folder-1"

    monkeypatch.setattr(mail_fetch, "upsert_folder", AsyncMock(return_value=StoredFolder()))
    monkeypatch.setattr(mail_fetch, "upsert_message", upsert)
    retain = AsyncMock()
    monkeypatch.setattr(mail_fetch, "retain_company_snapshot", retain)
    db = SimpleNamespace(begin_nested=transaction, flush=AsyncMock(), scalar=AsyncMock(return_value=mailbox.id))
    assert asyncio.run(sync_mailbox(db, mailbox, "synthetic")) == {"folders_synced": 1, "messages_imported": 600}
    assert upsert.await_count == 600
    assert retain.await_count == 1
    assert mailbox.sync_state == "connected"
