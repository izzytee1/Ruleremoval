"""Real loopback SMTP wire probes; no live provider or external recipients."""
import socketserver
import threading
from contextlib import contextmanager
import pytest
from forge_backend.services.email_transport import send_email, EmailRejected, EmailTransportError

@contextmanager
def smtp_server(outcome):
    envelope=[]; data=[]
    class SMTP(socketserver.StreamRequestHandler):
        def reply(self,line):
            self.wfile.write(line+b'\r\n');self.wfile.flush()
        def handle(self):
            self.connection.settimeout(5)
            self.reply(b'220 synthetic.local ESMTP')
            while True:
                line=self.rfile.readline()
                if not line:return
                cmd=line.upper()
                if cmd.startswith(b'EHLO'):
                    self.reply(b'250-synthetic.local');self.reply(b'250 AUTH PLAIN')
                elif cmd.startswith(b'AUTH'):self.reply(b'235 2.7.0 Authenticated')
                elif cmd.startswith(b'MAIL'):self.reply(b'250 2.1.0 OK')
                elif cmd.startswith(b'RCPT'):
                    envelope.append(line.decode().strip());self.reply(b'250 2.1.5 OK')
                elif cmd.startswith(b'DATA'):
                    self.reply(b'354 End with dot')
                    while True:
                        row=self.rfile.readline()
                        if row in (b'.\r\n',b''):break
                        data.append(row)
                    if outcome=='unknown':return
                    self.reply(b'550 5.7.1 Synthetic rejection' if outcome=='rejected' else b'250 2.0.0 Queued')
                elif cmd.startswith(b'QUIT'):
                    if outcome!='quit_lost':self.reply(b'221 Bye')
                    return
                elif cmd.startswith(b'RSET'):self.reply(b'250 OK')
                else:self.reply(b'500 Unknown command')
    server=socketserver.ThreadingTCPServer(('127.0.0.1',0),SMTP)
    server.daemon_threads=True
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:yield server.server_address[1],envelope,data
    finally:server.shutdown();server.server_close();thread.join(5)

@pytest.mark.parametrize('outcome',['accepted','quit_lost','rejected','unknown'])
def test_wire_outcome_and_envelope_only_bcc(outcome):
    with smtp_server(outcome) as (port,envelope,data):
        params=dict(sender_name='Synthetic',sender_address='sender@example.test',
            to='primary@example.test',cc=None,bcc='secondary@example.test',subject='Qualification',
            body='Synthetic body only',smtp_host='127.0.0.1',smtp_port=port,smtp_use_tls=False,
            smtp_username='synthetic',smtp_password='disposable',message_id='<qualification@example.test>')
        if outcome=='rejected':
            with pytest.raises(EmailRejected):send_email(**params)
        elif outcome=='unknown':
            with pytest.raises(EmailTransportError) as exc:send_email(**params)
            assert not isinstance(exc.value,EmailRejected)
        else:assert send_email(**params)=='<qualification@example.test>'
        assert len(envelope)==2
        assert 'primary@example.test' in envelope[0]
        assert 'secondary@example.test' in envelope[1]
        assert b'\nBcc:' not in b''.join(data)
        assert b'To: primary@example.test' in b''.join(data)
