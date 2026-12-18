import pytest
from pydantic import ValidationError
from fastapi.testclient import TestClient
from forge_backend.api.account_settings import UserCreateIn, PasswordResetIn
from forge_backend.main import app
from routeutil import method_paths


def test_rep_creation_requires_password_but_cannot_choose_role():
    data = dict(username='REP1', email='REP1@example.test', display_name='Rep One', password='synthetic-password')
    assert UserCreateIn(**data).username == 'rep1'
    assert UserCreateIn(**data).email == 'rep1@example.test'
    assert data['password'] not in repr(UserCreateIn(**data))
    for patch in ({'password':'short'}, {'role':'owner'}, {'email':'invalid'}, {'email':'one@example.test,two@example.test'}, {'display_name':'  '}):
        with pytest.raises(ValidationError):
            UserCreateIn(**(data | patch))
    with pytest.raises(ValidationError):
        UserCreateIn(**{k: v for k, v in data.items() if k != 'password'})
    with pytest.raises(ValidationError):
        PasswordResetIn(password='short')
    assert 'synthetic-password' not in repr(PasswordResetIn(password='synthetic-password'))


def test_account_pages_and_unique_routes():
    routes = method_paths(app)
    for method, path in [('POST','/api/v1/users'),('POST','/api/v1/users/{user_id}/password'),('PATCH','/api/v1/users/{user_id}/state')]:
        assert (method,path) in routes
    assert ('POST','/api/v1/auth/account-requests') not in routes
    assert not any(path == '/api/v1/auth/set-password' for _, path in routes)
    with TestClient(app) as client:
        for path in ('/api/v1/auth/account-settings','/api/v1/auth/account-settings.js'):
            response = client.get(path)
            assert response.status_code == 200, response.text
            assert response.headers['cache-control'] == 'no-store'
            assert response.headers['referrer-policy'] == 'no-referrer'
        assert client.get('/api/v1/auth/set-password').status_code == 404
