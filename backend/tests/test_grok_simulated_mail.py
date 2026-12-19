"""Real SMTP and IMAP sockets on loopback. No customer accounts or public DNS."""
from __future__ import annotations

import socket
import ssl
import threading
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from sqlalchemy import select

from dbfixtures import temporary_database
from forge_backend.core.mail_autoconfig import TransportCandidate
from forge_backend.models import MailMessage, Mailbox, User
from forge_backend.services import mail_autoconnect, mail_fetch
from forge_backend.services.email_transport import send_email
from forge_backend.services.mail_fetch import list_and_fetch, sync_mailbox


def _certificate(directory: Path) -> tuple[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"), x509.IPAddress(__import__("ipaddress").ip_address("127.0.0.1"))]), critical=False)
        .sign(key, hashes.SHA256())
    )
    key_path = directory / "key.pem"
    cert_path = directory / "cert.pem"
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return str(cert_path), str(key_path)


def _unverified_context():
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


class _SmtpCapture:
    def __init__(self):
        self.messages = []
        self._socket = socket.socket()
        self._socket.bind(("127.0.0.1", 0))
        self._socket.listen(4)
        self.port = self._socket.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def close(self):
        self._stop.set()
        try:
            socket.create_connection(("127.0.0.1", self.port), timeout=1).close()
        except OSError:
            pass
        self._thread.join(timeout=2)
        self._socket.close()

    def _serve(self):
        self._socket.settimeout(0.2)
        while not self._stop.is_set():
            try:
                client, _ = self._socket.accept()
            except socket.timeout:
                continue
            threading.Thread(target=self._client, args=(client,), daemon=True).start()

    def _client(self, client):
        client.settimeout(5)
        file = client.makefile("rb")
        def write(line):
            client.sendall(line.encode() + b"\r\n")
        write("220 simulated.invalid ESMTP")
        envelope = []
        try:
            while True:
                line = file.readline()
                if not line:
                    break
                text = line.decode("utf-8", "replace").rstrip("\r\n")
                upper = text.upper()
                if upper.startswith("EHLO") or upper.startswith("HELO"):
                    write("250-simulated.invalid")
                    write("250 AUTH LOGIN PLAIN")
                elif upper.startswith("AUTH PLAIN"):
                    write("235 accepted")
                elif upper.startswith("AUTH LOGIN"):
                    write("334 VXNlcm5hbWU6")
                    file.readline()
                    write("334 UGFzc3dvcmQ6")
                    file.readline()
                    write("235 accepted")
                elif upper.startswith("MAIL FROM:"):
                    write("250 ok")
                elif upper.startswith("RCPT TO:"):
                    envelope.append(text.split(":", 1)[1].strip().strip("<>"))
                    write("250 ok")
                elif upper == "DATA":
                    write("354 send")
                    chunks = []
                    while True:
                        row = file.readline()
                        if row in {b".\r\n", b".\n"}:
                            break
                        chunks.append(row[1:] if row.startswith(b"..") else row)
                    data = b"".join(chunks)
                    self.messages.append({"envelope": list(envelope), "data": data})
                    write("250 queued")
                elif upper == "QUIT":
                    write("221 bye")
                    break
                elif upper == "RSET":
                    envelope.clear()
                    write("250 ok")
                else:
                    write("250 ok")
        except (ConnectionResetError, BrokenPipeError, TimeoutError, OSError):
            return
        finally:
            client.close()


class _ImapServer:
    def __init__(self, raw: bytes, cert: str, key: str):
        self.raw = raw
        self._socket = socket.socket()
        self._socket.bind(("127.0.0.1", 0))
        self._socket.listen(4)
        self.port = self._socket.getsockname()[1]
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        self._context = context
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def close(self):
        self._stop.set()
        try:
            socket.create_connection(("127.0.0.1", self.port), timeout=1).close()
        except OSError:
            pass
        self._thread.join(timeout=2)
        self._socket.close()

    def _serve(self):
        self._socket.settimeout(0.2)
        while not self._stop.is_set():
            try:
                client, _ = self._socket.accept()
            except socket.timeout:
                continue
            try:
                secure = self._context.wrap_socket(client, server_side=True)
            except ssl.SSLError:
                client.close()
                continue
            threading.Thread(target=self._client, args=(secure,), daemon=True).start()

    def _client(self, client):
        client.settimeout(5)
        file = client.makefile("rb")
        def write(line):
            client.sendall(line.encode() + b"\r\n")
        write("* OK simulated IMAP")
        selected = False
        try:
            while True:
                line = file.readline()
                if not line:
                    break
                text = line.decode("utf-8", "replace").rstrip("\r\n")
                tag, _, rest = text.partition(" ")
                command, _, _args = rest.partition(" ")
                command = command.upper()
                if command == "CAPABILITY":
                    write("* CAPABILITY IMAP4rev1")
                    write(f"{tag} OK CAPABILITY completed")
                elif command == "LOGIN":
                    write(f"{tag} OK LOGIN completed")
                elif command == "LIST":
                    write('* LIST (\\HasNoChildren) "/" "INBOX"')
                    write(f"{tag} OK LIST completed")
                elif command in {"SELECT", "EXAMINE"}:
                    selected = True
                    write("* 1 EXISTS")
                    write("* OK [UIDVALIDITY 100] UIDs valid")
                    write(f"{tag} OK [READ-ONLY] SELECT completed")
                elif command == "UID" and selected and "SEARCH" in rest.upper():
                    write("* SEARCH 1")
                    write(f"{tag} OK SEARCH completed")
                elif command == "UID" and selected and "FETCH" in rest.upper():
                    header = f"* 1 FETCH (UID 1 FLAGS (\\Seen) BODY[] {{{len(self.raw)}}}"
                    client.sendall(header.encode() + b"\r\n" + self.raw + b")\r\n")
                    write(f"{tag} OK FETCH completed")
                elif command == "LOGOUT":
                    write("* BYE simulated")
                    write(f"{tag} OK LOGOUT completed")
                    break
                else:
                    write(f"{tag} OK completed")
        except (ConnectionResetError, BrokenPipeError, TimeoutError, ssl.SSLError, OSError):
            return
        finally:
            client.close()


@pytest.fixture()
def providers(tmp_path, monkeypatch):
    message = EmailMessage()
    message["From"] = "Lead <lead@example.test>"
    message["To"] = "Rep <rep@scottdaleinvestments.com>"
    message["Subject"] = "Need a call"
    message["Message-ID"] = "<sim-1@example.test>"
    message["Date"] = "Thu, 18 Dec 2026 12:00:00 +0000"
    message.set_content("Please call me back.")
    cert, key = _certificate(tmp_path)
    monkeypatch.setattr(mail_fetch.ssl, "create_default_context", _unverified_context)
    monkeypatch.setattr(mail_autoconnect.ssl, "create_default_context", _unverified_context)
    imap = _ImapServer(message.as_bytes(), cert, key)
    smtp = _SmtpCapture()
    monkeypatch.setattr(mail_autoconnect, "guess_candidates", lambda _address: [
        TransportCandidate("simulated", "127.0.0.1", imap.port, "127.0.0.1", smtp.port, False),
    ])
    try:
        yield imap, smtp
    finally:
        imap.close()
        smtp.close()


def test_autoconnect_and_repeated_sync_use_the_simulated_provider(providers):
    imap, _smtp = providers
    connected = mail_autoconnect.autoconnect("rep@scottdaleinvestments.com", "synthetic-password")
    assert connected.imap_host == "127.0.0.1" and connected.imap_port == imap.port
    assert connected.smtp_host == "127.0.0.1" and connected.smtp_use_tls is False
    folders = list_and_fetch("127.0.0.1", imap.port, "rep@scottdaleinvestments.com", "synthetic-password")
    assert folders[0]["uid_validity"] == "100"
    assert folders[0]["messages"][0]["remote_uid"] == "100:1"
    assert folders[0]["messages"][0]["subject"] == "Need a call"
    assert folders[0]["messages"][0]["flags"] == ["\\Seen"]

    with temporary_database() as database:
        database.seed(
            User(id="rep", username="rep", email="rep@scottdaleinvestments.com", display_name="Rep, Jane", role="rep", active=True),
            Mailbox(id="mb", owner_user_id="rep", email_address="rep@scottdaleinvestments.com", display_name="Rep, Jane",
                    login_username="rep@scottdaleinvestments.com", imap_host="127.0.0.1", imap_port=imap.port, imap_use_ssl=True),
        )

        async def once(session):
            mailbox = await session.get(Mailbox, "mb")
            result = await sync_mailbox(session, mailbox, "synthetic-password")
            await session.commit()
            return result

        first = database.run(once)
        second = database.run(once)

        async def rows(session):
            return list((await session.scalars(select(MailMessage))).all())

        messages = database.run(rows)
    assert first == {"folders_synced": 1, "messages_imported": 1}
    assert second["messages_imported"] == 0 and second["folders_synced"] == 1
    assert len(messages) == 1 and messages[0].remote_uid == "100:1"
    assert messages[0].subject == "Need a call"


def test_simulated_smtp_keeps_bcc_in_the_envelope_only(providers):
    _imap, smtp = providers
    message_id = send_email(
        sender_name="Rep, Jane", sender_address="rep@scottdaleinvestments.com",
        to="Primary@example.test", cc=None, bcc="Second@example.test, primary@example.test",
        subject="Campaign", body="Hello", smtp_host="127.0.0.1", smtp_port=smtp.port,
        smtp_use_tls=False, smtp_username="rep@scottdaleinvestments.com", smtp_password="synthetic-password",
    )
    assert len(smtp.messages) == 1
    captured = smtp.messages[0]
    raw = captured["data"].decode()
    assert message_id in raw
    assert '"Rep, Jane"' in raw
    assert "Bcc:" not in raw
    assert "second@example.test" not in raw.lower()
    assert captured["envelope"] == ["Primary@example.test", "Second@example.test"]


def test_simulated_smtp_accepts_one_transaction_per_call(providers):
    _imap, smtp = providers
    send_email(
        sender_name="Rep", sender_address="rep@scottdaleinvestments.com",
        to="one@example.test", cc=None, bcc=None, subject="Once", body="Once",
        smtp_host="127.0.0.1", smtp_port=smtp.port, smtp_use_tls=False,
        smtp_username="rep", smtp_password="synthetic",
    )
    assert len(smtp.messages) == 1
