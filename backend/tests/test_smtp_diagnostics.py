import re
import smtplib
import unittest
from unittest.mock import MagicMock, patch
from forge_backend.services import email_transport as t

class TestSmtpDiagnostics(unittest.TestCase):
    config=dict(sender_name='Fixture',sender_address='sender@example.test',to='recipient@example.test',
                cc=None,bcc=None,subject='SYNTHETIC SUBJECT',body='SYNTHETIC MESSAGE BODY',
                smtp_host='smtp.example.test',smtp_port=465,smtp_use_tls=True,smtp_username='fixture',smtp_password='NO_REAL_SECRET')
    def client(self):
        connection=MagicMock()
        return connection,connection.__enter__.return_value

    def failure(self, exception, at='send_message', cls=t.EmailTransportError):
        connection, client=self.client()
        getattr(client,at).side_effect=exception
        with patch.object(t.smtplib,'SMTP_SSL',return_value=connection), self.assertLogs('uvicorn.error',level='WARNING') as capture:
            with self.assertRaises(cls) as caught:
                t.send_email(**self.config)
        message=str(caught.exception)
        ref=re.search(r'Reference: ([0-9a-f]{12})', message).group(1)
        log=capture.output[0]
        self.assertIn('ref='+ref,log)
        for value in ('hidden@example.test','NO_REAL_SECRET','SYNTHETIC MESSAGE BODY','provider-secret-string'):
            self.assertNotIn(value,message+log)
        return message,log

    def test_missing_header(self):
        m,l=self.failure(smtplib.SMTPDataError(554,b'5.6.0 missing required header hidden@example.test provider-secret-string'),cls=t.EmailRejected)
        self.assertIn('SMTP 554 / 5.6.0',m)
        self.assertIn('missing required header',m)
        self.assertIn('stage=DATA',l)
        self.assertIn('reply_category=missing_required_header',l)

    def test_unknown(self):
        m,l=self.failure(smtplib.SMTPDataError(554,b'hidden@example.test provider-secret-string'))
        self.assertIn('no specific reason available',m)
        self.assertIn('reply_category=not_classified',l)

    def test_empty_reply_is_not_confused_with_a_provider_reason(self):
        m,l=self.failure(smtplib.SMTPDataError(554,b''))
        self.assertIn('reply_category=not_classified',l)

    def test_auth(self):
        m,l=self.failure(smtplib.SMTPAuthenticationError(535,b'5.7.8 provider-secret-string'),at='login')
        self.assertIn('outgoing login',m)
        self.assertIn('stage=AUTH',l)

    def test_sender(self):
        m,l=self.failure(smtplib.SMTPSenderRefused(553,b'5.7.1 sender is not authorized','hidden@example.test'))
        self.assertIn('rejected the sender',m)
        self.assertIn('stage=MAIL',l)

    def test_recipients(self):
        m,l=self.failure(smtplib.SMTPRecipientsRefused({'hidden@example.test':(550,b'5.1.1 user unknown')}),cls=t.EmailRecipientsRefused)
        self.assertIn('refused every recipient',m)
        self.assertIn('SMTP 550 / 5.1.1',m)

    def test_disconnect_does_not_claim_rejection_or_suggest_retry(self):
        m,l=self.failure(smtplib.SMTPServerDisconnected('provider-secret-string'))
        self.assertIn('acceptance could not be confirmed',m)
        self.assertIn('Check before retrying',m)
        self.assertNotIn('rejected', m.lower())

    def test_connection_timeout_is_not_acceptance_or_rejection(self):
        with patch.object(t.smtplib, 'SMTP_SSL', side_effect=TimeoutError('timed out')), self.assertLogs('uvicorn.error', level='WARNING') as capture:
            with self.assertRaises(t.EmailNotTransmitted) as caught:
                t.send_email(**self.config)
        message = str(caught.exception)
        self.assertIn('Could not open the outgoing mail connection', message)
        self.assertIn('Check before retrying', message)
        self.assertNotIn('rejected', message.lower())
        self.assertIn('stage=CONNECTION', capture.output[0])

    def test_authentication_timeout_is_not_a_login_rejection(self):
        m, l = self.failure(TimeoutError('timed out'), at='login', cls=t.EmailNotTransmitted)
        self.assertIn('could not be verified', m)
        self.assertIn('Check before retrying', m)
        self.assertNotIn('rejected', m.lower())
        self.assertIn('stage=AUTHENTICATION', l)

    def test_attachment_stays_on_the_message_and_bcc_stays_off_it(self):
        connection, client = self.client()
        client.send_message.return_value = {}
        config = dict(self.config, bcc='hidden@example.test', attachments=[('notes.txt', 'text/plain', b'synthetic file')])
        with patch.object(t.smtplib, 'SMTP_SSL', return_value=connection):
            t.send_email(**config)
        mail = client.send_message.call_args.args[0]
        self.assertIsNone(mail['Bcc'])
        attachment = next(part for part in mail.iter_attachments())
        self.assertEqual(attachment.get_filename(), 'notes.txt')
        self.assertEqual(attachment.get_payload(decode=True), b'synthetic file')

    def test_success_and_headers(self):
        connection,client=self.client()
        client.send_message.return_value={}
        with patch.object(t.smtplib,'SMTP_SSL',return_value=connection):
            mid=t.send_email(**self.config)
        mail=client.send_message.call_args.args[0]
        self.assertEqual(mid,mail['Message-ID'])
        self.assertTrue(all(mail[key] for key in ('From','To','Subject','Date','Message-ID')))
        self.assertIsNone(mail['Bcc'])

    def test_quoted_display_name_and_envelope_only_bcc(self):
        connection, client = self.client()
        client.send_message.return_value = {}
        config = dict(self.config, sender_name='Doe, Jane', cc='Copy@example.test', bcc='Hidden@example.test, recipient@example.test')
        with patch.object(t.smtplib, 'SMTP_SSL', return_value=connection):
            t.send_email(**config)
        mail = client.send_message.call_args.args[0]
        recipients = client.send_message.call_args.kwargs['to_addrs']
        self.assertEqual(str(mail['From']), '"Doe, Jane" <sender@example.test>')
        self.assertIsNone(mail['Bcc'])
        self.assertNotIn('hidden@example.test', mail.as_string().lower())
        self.assertEqual(recipients, ['recipient@example.test', 'Copy@example.test', 'Hidden@example.test'])

if __name__=='__main__': unittest.main(verbosity=2)
