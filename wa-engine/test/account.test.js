import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync,readFileSync,writeFileSync,rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import path from 'node:path';
import {Account,apiBaseFromRelay} from '../src/account.js';
test('relay URL maps to backend HTTPS',()=>{
  assert.equal(apiBaseFromRelay('wss://crm.example/api/v1/wa/relay'),'https://crm.example/api/v1');
});
test('browser pairing keeps credentials out of account files',async()=>{
  const directory=mkdtempSync(path.join(tmpdir(),'forge-wa-pairing-'));
  const oldFetch=globalThis.fetch;
  try {
    const account=new Account(directory,{loginDirectory:directory});
    const calls=[];
    globalThis.fetch=async(url,opts)=>{calls.push([url,opts]);return {ok:true,status:200,json:async()=>url.endsWith('/start')?{id:'request',secret:'poll-secret'}:{token:'relay-token',organizationId:'org',user:{id:'u',name:'Rep'}}}};
    const pairing=await account.begin('https://crm.example/api/v1');
    const session=await account.poll('https://crm.example/api/v1',pairing);
    assert.equal(session.token,'relay-token');
    assert.deepEqual(JSON.parse(calls[0][1].body),{kind:'wa'});
    const content=readFileSync(account.file,'utf8');
    assert.equal(JSON.parse(content).userId,'u');
    assert.equal(content.includes('relay-token'),false);
    assert.equal(content.includes('poll-secret'),false);
    globalThis.fetch=async()=>({ok:true,status:200,json:async()=>({token:'other',organizationId:'org',user:{id:'other'}})});
    await assert.rejects(account.poll('https://crm.example/api/v1',pairing),/another CRM account/);
  } finally {globalThis.fetch=oldFetch;rmSync(directory,{recursive:true,force:true});}
});
test('legacy password file is removed',()=>{
  const directory=mkdtempSync(path.join(tmpdir(),'forge-wa-legacy-'));
  try {
    const file=path.join(directory,'login.json');
    writeFileSync(file,JSON.stringify({username:'rep',password:'old-secret'}));
    new Account(directory,{loginDirectory:directory});
    assert.throws(()=>readFileSync(file,'utf8'),{code:'ENOENT'});
  } finally {rmSync(directory,{recursive:true,force:true});}
});

test('remote relay requires TLS and rejects credentials and unexpected paths',()=>{
  assert.equal(apiBaseFromRelay('ws://127.0.0.1:8780/api/v1/wa/relay'),'http://127.0.0.1:8780/api/v1');
  for (const url of ['ws://crm.example/api/v1/wa/relay','wss://user:pass@crm.example/api/v1/wa/relay','wss://crm.example/other']) assert.throws(()=>apiBaseFromRelay(url),/secure CRM relay/);
});
