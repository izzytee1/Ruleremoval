from datetime import datetime, timedelta, timezone
import pytest
from sqlalchemy import select
from forge_backend.core import security
from forge_backend.core.config import settings
from forge_backend.models import User, Organization, CrmSession, OrganizationMembership
from test_authentication import real_auth_client, seeded_rep


@pytest.fixture
def owner_client(real_auth_client, monkeypatch):
    client, db = real_auth_client
    db.seed_identity(User(id='ben-1',username='ben',email='ben@example.test',display_name='Ben',role='owner',password_hash=security.hash_password('owner-password')))
    def login(username,password):
        r=client.post('/api/v1/auth/login',json={'username':username,'password':password})
        assert r.status_code==200,r.text
        return {'Authorization':'Bearer '+r.json()['token']}
    return client,db,login,login('ben','owner-password')


def test_direct_create_reset_and_deactivate(owner_client, monkeypatch):
    # ORM-created route fixtures do not have the migrated PostgreSQL function;
    # assert the actual privacy revocation call separately from SQL/RLS tests.
    from unittest.mock import AsyncMock
    revoke = AsyncMock()
    monkeypatch.setattr('forge_backend.api.account_settings.clear_personal_mailbox_credentials', revoke)
    c,db,login,owner=owner_client
    payload={'username':'NEWREP','email':'rep@example.test','display_name':'New Rep','password':'new-password-123'}
    r=c.post('/api/v1/users',headers=owner,json=payload);assert r.status_code==201,r.text
    uid=r.json()['id']
    assert 'password' not in r.json()
    assert security.verify_password('new-password-123',db.run(lambda s:s.get(User,uid)).password_hash)
    assert c.post('/api/v1/users',headers=owner,json=payload).status_code==409
    rep=login('newrep','new-password-123')
    assert c.post('/api/v1/users',headers=rep,json=payload).status_code==403
    assert c.get('/api/v1/auth/representatives',headers=rep).status_code==403
    assert c.post(f'/api/v1/users/{uid}/password',headers=rep,json={'password':'changed-password-123'}).status_code==403
    assert c.post(f'/api/v1/users/{uid}/password',headers=owner,json={'password':'changed-password-123'}).status_code==200
    revoke.assert_awaited_once()
    assert revoke.await_args.args[1]==uid
    assert c.get('/api/v1/auth/me',headers=rep).status_code==401
    rep=login('newrep','changed-password-123')
    assert c.patch(f'/api/v1/users/{uid}/state',headers=owner,json={'active':False}).status_code==200
    assert c.get('/api/v1/auth/me',headers=rep).status_code==401
    assert c.post('/api/v1/auth/login',json={'username':'newrep','password':'changed-password-123'}).status_code==401
    assert c.get('/api/v1/auth/representatives',headers=owner).json()[0]['active'] is False
    assert c.patch(f'/api/v1/users/{uid}/state',headers=owner,json={'active':True}).status_code==200
    login('newrep','changed-password-123')


def test_unauthenticated_account_creation_requires_login(real_auth_client):
    client,_=real_auth_client
    assert client.post('/api/v1/users',json=dict(username='rep',email='rep@example.test',display_name='Rep',password='synthetic-password')).status_code == 401


def test_reject_owner_creation_and_removed_invite(owner_client):
    c,db,login,owner=owner_client
    payload={'username':'other','email':'other@example.test','display_name':'Other','password':'known-password-123'}
    assert c.post('/api/v1/users',headers=owner,json=payload|{'role':'owner'}).status_code==422
    assert c.post('/api/v1/users',headers=owner,json={k:v for k,v in payload.items() if k!='password'}).status_code==422
    assert c.get('/api/v1/auth/set-password').status_code==404
    assert c.get('/api/v1/auth/account-settings').status_code==200


def test_passive_session_does_not_refresh_or_enforce_idle_timeout(real_auth_client):
    client,db=real_auth_client; seeded_rep(db)
    token=client.post('/api/v1/auth/login',json={'username':'repone','password':'correct horse'}).json()['token']; headers={'Authorization':'Bearer '+token}
    claims=security.verify_token_claims(token,settings.secret_key)
    async def set_idle(s):
        row=await s.get(CrmSession,claims.session_id); row.last_activity_at=datetime.now(timezone.utc)-timedelta(hours=4); await s.commit()
    db.run(set_idle)
    before=db.run(lambda s:s.get(CrmSession,claims.session_id)).last_activity_at
    assert client.get('/api/v1/auth/me',headers=headers|{'X-CRM-Passive':'1'}).status_code==200
    assert db.run(lambda s:s.get(CrmSession,claims.session_id)).last_activity_at==before
    assert client.post('/api/v1/auth/activity',headers=headers).status_code==200
    assert db.run(lambda s:s.get(CrmSession,claims.session_id)).last_activity_at>before
    assert client.post('/api/v1/auth/logout',headers=headers).status_code==200
    assert client.get('/api/v1/auth/me',headers=headers).status_code==401
