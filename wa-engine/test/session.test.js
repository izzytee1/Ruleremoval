import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { WhatsAppSession } from '../src/session.js';

function withSession(run) {
  const directory = mkdtempSync(path.join(tmpdir(), 'forge-wa-session-'));
  const session = new WhatsAppSession(directory);
  try { return run(session); }
  finally { rmSync(directory, { recursive: true, force: true }); }
}

test('repeated incoming delivery is filed once and retains its message identity', () => withSession((session) => {
  const message = { key: { id: 'wa-1', remoteJid: '12125550100@s.whatsapp.net' }, message: { conversation: 'Reply' }, messageTimestamp: 1700000000 };
  session.recordIncoming(message);
  session.recordIncoming(message);
  assert.equal(session.drainInboxSince(0).length, 1);
  assert.equal(session.inbox[0].id, 'wa-1');
  assert.equal(session.inbox[0].from, '12125550100');
  session.recordIncoming({ ...message, key: { ...message.key, id: 'wa-2' } });
  assert.equal(session.drainInboxSince(0).length, 2);
}));

test('malformed incoming events cannot poison the history cursor', () => withSession((session) => {
  session.recordIncoming({ key: { id: 'wa-1', remoteJid: '12125550100@s.whatsapp.net' }, messageTimestamp: 'invalid' });
  session.recordIncoming({ key: { id: 'wa-2', remoteJid: '12125550100@s.whatsapp.net', fromMe: true }, messageTimestamp: 1700000000 });
  assert.deepEqual(session.inbox, []);
}));

test('outgoing sends require a connected account and a valid direct number', async () => {
  const directory = mkdtempSync(path.join(tmpdir(), 'forge-wa-send-'));
  try {
    const session = new WhatsAppSession(directory);
    await assert.rejects(session.sendMessage('12125550100', 'Hi'), /not connected/);
    const sent = [];
    session.connected = true;
    session.sock = { sendMessage: async (...args) => { sent.push(args); return { key: { id: 'wa-sent' } }; } };
    await assert.rejects(session.sendMessage('group@g.us', 'Hi'), /non-standard/);
    await assert.rejects(session.sendMessage('123', 'Hi'), /Invalid WhatsApp phone number/);
    assert.equal(await session.sendMessage('+1 (212) 555-0100', 'Hi'), 'wa-sent');
    assert.equal(session.getStatus('wa-sent'), 'accepted');
    assert.deepEqual(sent, [['12125550100@s.whatsapp.net', { text: 'Hi' }]]);
  } finally { rmSync(directory, { recursive: true, force: true }); }
});

test('a failed reconnect is scheduled again', async () => {
  const directory = mkdtempSync(path.join(tmpdir(), 'forge-wa-reconnect-'));
  try {
    const session = new WhatsAppSession(directory);
    session.start = async () => { throw new Error('offline'); };
    const originalError = console.error;
    console.error = () => {};
    try {
      session.scheduleReconnect();
      await new Promise((resolve) => setTimeout(resolve, 1100));
      assert.ok(session.reconnectTimer);
    } finally {
      console.error = originalError;
      clearTimeout(session.reconnectTimer);
      session.reconnectTimer = null;
    }
  } finally { rmSync(directory, { recursive: true, force: true }); }
});


test('privacy IDs and group messages cannot impersonate direct phone numbers', () => withSession((session) => {
  const event = { key: { id: 'one', remoteJid: '1234567890@lid' }, message: { conversation: 'Hi' }, messageTimestamp: 1700000000 };
  session.recordIncoming(event);
  assert.equal(session.inbox[0].from, '');
  session.recordIncoming({ ...event, key: { ...event.key, id: 'two', senderPn: '12125550100@s.whatsapp.net' } });
  assert.equal(session.inbox[1].from, '12125550100');
  session.recordIncoming({ ...event, key: { id: 'group', remoteJid: '1234567890@g.us' } });
  assert.equal(session.inbox.length, 2);
  session.statusById.set('old', {status:'read'});
  session.contactNames.set('old', 'Old contact');
  session.clearAccountData();
  assert.equal(session.inbox.length, 0);
  assert.equal(session.statusById.size, 0);
  assert.equal(session.contactNames.size, 0);
}));

test('missing provider acknowledgment is not a successful send', async () => {
  const directory = mkdtempSync(path.join(tmpdir(), 'forge-wa-noack-'));
  try {
    const session = new WhatsAppSession(directory);
    session.connected = true;
    session.sock = {sendMessage: async () => ({key:{}})};
    await assert.rejects(session.sendMessage('12125550100','fixture'), /not acknowledged/);
    assert.equal(session.statusById.size, 0);
  } finally { rmSync(directory, {recursive:true,force:true}); }
});
