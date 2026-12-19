"""Local checks of mail transport security and test configuration isolation."""
import ssl
import pytest
from forge_backend.core.config import ENV_FILE, Settings, settings
from forge_backend.services import email_transport, mail_autoconnect, mail_fetch


def assert_verified(context):
    assert isinstance(context, ssl.SSLContext)
    assert context.check_hostname
    assert context.verify_mode == ssl.CERT_REQUIRED


def test_private_config_is_not_loaded_by_tests():
    assert ENV_FILE is None
    assert settings.env == 'test'
    assert settings.supabase_service_key == ''
    assert not hasattr(settings, 'phone_engine_token') and not hasattr(settings, 'wa_engine_token')
    assert settings.database_url == 'postgresql+asyncpg://user:pass@127.0.0.1:5432/forge'
    assert Settings().supabase_url == ''


@pytest.mark.parametrize('port', [465, 587])
def test_smtp_checks_server_certificates_before_login(monkeypatch, port):
    events = []
    class Connection:
        def __init__(self, *args, **kwargs):
            if port == 465:
                assert_verified(kwargs['context']); events.append('verified')
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def starttls(self, *, context):
            assert_verified(context); events.append('verified')
        def login(self, *args):
            assert events == ['verified']; events.append('login')
        def send_message(self, *args, **kwargs):
            events.append('send'); return {}
    monkeypatch.setattr(email_transport.smtplib, 'SMTP_SSL' if port == 465 else 'SMTP', Connection)
    assert email_transport.send_email(sender_name='Test', sender_address='test@example.com', to='recipient@example.com', cc=None, bcc=None, subject='Test', body='Test', smtp_host='smtp.invalid', smtp_port=port, smtp_use_tls=True, smtp_username='test', smtp_password='test')
    assert events == ['verified', 'login', 'send']


def test_smtp_rejects_bad_certificate_without_login(monkeypatch):
    class Connection:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def starttls(self, *, context):
            assert_verified(context); raise ssl.SSLCertVerificationError('invalid certificate')
        def login(self, *a): pytest.fail('Unverified connection attempted login')
    monkeypatch.setattr(email_transport.smtplib, 'SMTP', Connection)
    with pytest.raises(email_transport.EmailTransportError):
        email_transport.send_email(sender_name='Test', sender_address='test@example.com', to='recipient@example.com', cc=None, bcc=None, subject='Test', body='Test', smtp_host='smtp.invalid', smtp_port=587, smtp_use_tls=True, smtp_username='test', smtp_password='test')


def test_imap_connect_and_sync_require_verified_tls(monkeypatch):
    def bad_certificate(*a, **kw):
        assert_verified(kw['ssl_context']); raise ssl.SSLCertVerificationError('invalid certificate')
    monkeypatch.setattr(mail_autoconnect.imaplib, 'IMAP4_SSL', bad_certificate)
    assert mail_autoconnect._try_imap_login('imap.invalid', 993, 'u', 'p') is False
    with pytest.raises(mail_fetch.MailFetchError):
        mail_fetch.list_and_fetch('imap.invalid', 993, 'u', 'p')


@pytest.mark.parametrize('port', [465, 587])
def test_mailbox_connection_verifies_smtp_before_login(monkeypatch, port):
    class Connection:
        def __init__(self, *a, **kw):
            if port == 465:
                assert_verified(kw['context']); raise ssl.SSLCertVerificationError('invalid certificate')
        def starttls(self, *, context):
            assert_verified(context); raise ssl.SSLCertVerificationError('invalid certificate')
        def login(self, *a): pytest.fail('Unverified connection attempted login')
        def quit(self): pass
    monkeypatch.setattr(mail_autoconnect.smtplib, 'SMTP_SSL' if port == 465 else 'SMTP', Connection)
    assert mail_autoconnect._try_smtp_login('smtp.invalid', port, 'u', 'p', True) is False


def test_production_never_logs_in_over_plaintext_smtp(monkeypatch):
    monkeypatch.setattr(settings, 'env', 'production')
    def reject_connection(*a, **kw):
        pytest.fail('Plaintext SMTP connection was attempted')
    monkeypatch.setattr(email_transport.smtplib, 'SMTP', reject_connection)
    assert mail_autoconnect._try_smtp_login('smtp.invalid', 587, 'u', 'p', False) is False
    with pytest.raises(email_transport.EmailTransportError, match='requires TLS'):
        email_transport.send_email(sender_name='Test', sender_address='test@example.com', to='recipient@example.com', cc=None, bcc=None, subject='Test', body='Test', smtp_host='smtp.invalid', smtp_port=587, smtp_use_tls=False, smtp_username='test', smtp_password='test')


def test_backup_encrypts_stream_and_does_not_publish_failed_dump(tmp_path):
    # Real GPG encryption/decryption. Test-only pg_dump executable emits a
    # synthetic payload, never a real database connection or production data.
    import os
    from pathlib import Path
    import shutil
    import subprocess
    if not shutil.which('gpg') or not shutil.which('bash'):
        pytest.skip('GPG and Bash are required for backup stream validation')
    home = tmp_path / 'gnupg'; home.mkdir(mode=0o700)
    service = tmp_path / 'pg_service.conf'; service.write_text('[test]\n'); service.chmod(0o600)
    executables = tmp_path / 'bin'; executables.mkdir()
    pg_dump = executables / 'pg_dump'
    pg_dump.write_text('#!/bin/sh\nprintf "synthetic test archive"\nexit "${DUMP_EXIT:-0}"\n')
    pg_dump.chmod(0o700)
    env = dict(os.environ, GNUPGHOME=str(home), PGSERVICE='test', PGSERVICEFILE=str(service), PATH=str(executables) + os.pathsep + os.environ['PATH'])
    def call(*args, **kw):
        return subprocess.run(args, env=env, capture_output=True, timeout=30, **kw)
    try:
        call('gpg', '--batch', '--pinentry-mode', 'loopback', '--passphrase', '', '--quick-generate-key', 'Backup Test <backup@example.invalid>', 'rsa2048', 'encrypt', '1d', check=True)
    except subprocess.CalledProcessError as exc:
        pytest.skip('GPG agent is unavailable in this execution environment: ' + exc.stderr.decode(errors='replace').splitlines()[-1])
    keys = call('gpg', '--batch', '--with-colons', '--list-keys', check=True).stdout.decode()
    fingerprint = next(line.split(':')[9] for line in keys.splitlines() if line.startswith('fpr:'))
    script = Path(__file__).resolve().parents[1] / 'operations' / 'backup-postgres.sh'
    output = tmp_path / 'backup.dump.gpg'
    call('bash', str(script), str(output), fingerprint, check=True)
    assert b'synthetic test archive' not in output.read_bytes()
    assert output.stat().st_mode & 0o777 == 0o600
    assert call('gpg', '--batch', '--decrypt', str(output), check=True).stdout == b'synthetic test archive'
    original = output.read_bytes()
    assert call('bash', str(script), str(output), fingerprint).returncode != 0
    assert output.read_bytes() == original
    env['DUMP_EXIT'] = '7'
    failed = tmp_path / 'failed.dump.gpg'
    assert call('bash', str(script), str(failed), fingerprint).returncode != 0
    assert not failed.exists() and not list(tmp_path.glob('*.partial.*'))
