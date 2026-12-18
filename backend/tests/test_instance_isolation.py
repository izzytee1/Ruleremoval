from fastapi import FastAPI, Response
from fastapi.testclient import TestClient
import pytest
from pydantic import ValidationError
from forge_backend.core.config import Settings, settings
from forge_backend.api.auth_router import set_session_cookie
from forge_backend.main import security_guard

A = 'a' * 24
B = 'b' * 24


def config(id, **overrides):
    opts = dict(instance_id=id, env='development', auth_backend='crm', database_url=f'postgresql+asyncpg://crm_{id}:synthetic@127.0.0.1:5432/iphonelink_{id}_test', storage_backend='local', secret_key='x'*64)
    opts.update(overrides)
    return Settings(_env_file=None, **opts)


def test_cookie_names_preserve_legacy_and_isolate(monkeypatch):
    assert config(A).session_cookie_name != config(B).session_cookie_name
    monkeypatch.setattr(settings, 'instance_id', A)
    response = Response()
    set_session_cookie(response, 'synthetic')
    assert response.headers['set-cookie'].startswith(f'forge_session_{A}=synthetic;')
    assert 'HttpOnly' in response.headers['set-cookie']
    monkeypatch.setattr(settings, 'instance_id', '')
    response = Response()
    set_session_cookie(response, 'synthetic')
    assert response.headers['set-cookie'].startswith('forge_session=synthetic;')


@pytest.mark.parametrize('override', [dict(env='production'),dict(auth_backend='legacy'),dict(database_url=f'postgresql+asyncpg://crm_{B}:synthetic@127.0.0.1/iphonelink_{B}_test'),dict(database_url=f'postgresql+asyncpg://postgres:synthetic@127.0.0.1/iphonelink_{A}_test'),dict(database_url=f'postgresql+asyncpg://crm_{A}:synthetic@remote.test/iphonelink_{A}_test'),dict(database_url=f'postgresql+asyncpg://crm_{A}:synthetic@127.0.0.1/iphonelink_{A}_test?host=remote.test')])
def test_unsafe_settings_rejected(override):
    with pytest.raises(ValidationError): config(A, **override)


def test_instance_routes_do_not_cross(monkeypatch):
    monkeypatch.setattr(settings, 'instance_id', A)
    app = FastAPI()
    app.middleware('http')(security_guard)
    @app.get('/api/v1/test-fixture')
    async def fixture(): return {'fixture': 'local only'}
    client = TestClient(app)
    assert client.get(f'/instance/{A}/api/v1/test-fixture').json() == {'fixture':'local only'}
    assert client.get(f'/instance/{B}/api/v1/test-fixture').status_code == 404
    monkeypatch.setattr(settings, 'instance_id', '')
    assert client.get(f'/instance/{A}/api/v1/test-fixture').status_code == 404
    assert client.get('/api/v1/test-fixture').status_code == 200


def test_keys_cannot_decode_another_installation(monkeypatch):
    from forge_backend.core.security import create_token, verify_token_claims
    from forge_backend.core.crypto import encrypt_lead_pii, decrypt_lead_pii
    from uuid import uuid4
    key_a, key_b = 'a'*64, 'b'*64
    token = create_token(str(uuid4()), key_a, 3600, session_id=str(uuid4()))
    assert verify_token_claims(token, key_a) is not None
    assert verify_token_claims(token, key_b) is None
    monkeypatch.setattr(settings, 'secret_key', key_a)
    encrypted = encrypt_lead_pii('synthetic-value')
    assert decrypt_lead_pii(encrypted) == 'synthetic-value'
    monkeypatch.setattr(settings, 'secret_key', key_b)
    assert decrypt_lead_pii(encrypted) == ''
