"""Real login: password hashing, tokens, the /auth/login route, and the
current_user dependency reading a real Authorization header end to end.

Every other test file bypasses login via dependency_overrides on purpose
(they're testing what happens once you're in). This file is the one place
that proves you can't get in without it.
"""

import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from dbfixtures import temporary_database
from forge_backend.core import security
from forge_backend.core.config import settings
from forge_backend.core.database import db_session
from forge_backend.main import app
from forge_backend.models import User


# --------------------------------------------------------------------------
# Password hashing
# --------------------------------------------------------------------------

def test_a_hashed_password_verifies_and_a_wrong_one_does_not():
    stored = security.hash_password("correct horse battery staple")
    assert security.verify_password("correct horse battery staple", stored)
    assert not security.verify_password("wrong password", stored)


def test_thesame_password_hashes_differently_each_time():
    # A random salt per hash means two identical passwords never produce
    # matching rows, so a database leak can't be cross-referenced with a
    # precomputed table for that one password.
    first = security.hash_password("hunter2")
    second = security.hash_password("hunter2")
    assert first != second
    assert security.verify_password("hunter2", first)
    assert security.verify_password("hunter2", second)


@pytest.mark.parametrize("stored", ["", "not-a-hash", "pbkdf2_sha256$bad$parts", "md5$1$aa$bb"])
def test_a_malformed_or_empty_stored_hash_never_verifies(stored):
    assert not security.verify_password("anything", stored)


# --------------------------------------------------------------------------
# Login tokens
# --------------------------------------------------------------------------

def test_a_token_verifies_back_to_the_user_id_it_was_issued_for():
    token = security.create_token("user-123", "secret-key", ttl_seconds=3600)
    assert security.verify_token(token, "secret-key") == "user-123"


def test_a_token_signed_with_a_different_key_is_rejected():
    token = security.create_token("user-123", "secret-key", ttl_seconds=3600)
    assert security.verify_token(token, "wrong-key") is None


def test_an_expired_token_is_rejected():
    token = security.create_token("user-123", "secret-key", ttl_seconds=-1)
    assert security.verify_token(token, "secret-key") is None


@pytest.mark.parametrize("garbage", ["", "no-dot-here", "a.b.c", "onlyonepart", ".", "payload."])
def test_a_malformed_token_is_rejected_without_raising(garbage):
    assert security.verify_token(garbage, "secret-key") is None


def test_flipping_one_character_of_the_signature_invalidates_the_token():
    token = security.create_token("user-123", "secret-key", ttl_seconds=3600)
    payload, signature = token.rsplit(".", 1)
    flipped = signature[:-1] + ("0" if signature[-1] != "0" else "1")
    assert security.verify_token(f"{payload}.{flipped}", "secret-key") is None


def test_a_token_cannot_be_edited_to_claim_a_different_user():
    token = security.create_token("victim-id", "secret-key", ttl_seconds=3600)
    payload, signature = token.rsplit(".", 1)
    forged_payload = security._b64encode(b"attacker-id:9999999999")
    assert security.verify_token(f"{forged_payload}.{signature}", "secret-key") is None


# --------------------------------------------------------------------------
# The real login route and current_user, end to end
# --------------------------------------------------------------------------

@pytest.fixture()
def real_auth_client():
    """A live app with NO current_user override — the real token check runs."""
    with temporary_database() as database:
        async def override_db():
            async for session in database.dependency():
                yield session

        app.dependency_overrides[db_session] = override_db
        try:
            with TestClient(app) as client:
                yield client, database
        finally:
            app.dependency_overrides.clear()


def seeded_rep(database, *, password="correct horse", active=True, role="rep"):
    user_id = "rep-1"
    database.seed_identity(User(
        id=user_id, username="repone", email="rep@example.com", display_name="Rep One",
        password_hash=security.hash_password(password), role=role, active=active,
    ))
    return user_id


def test_logging_in_with_the_right_password_returns_a_working_token(real_auth_client):
    client, database = real_auth_client
    seeded_rep(database)

    login = client.post("/api/v1/auth/login", json={"username": "repone", "password": "correct horse"})
    assert login.status_code == 200
    body = login.json()
    assert body["user"] == {"id": "rep-1", "username": "repone", "name": "Rep One", "role": "rep", "work_actor_id": None}
    assert body["expires_in_hours"] == settings.session_ttl_hours

    me = client.get("/api/v1/current-user", headers={"Authorization": f"Bearer {body['token']}"})
    assert me.status_code == 200 and me.json()["id"] == "rep-1"


def test_login_is_case_insensitive_on_username(real_auth_client):
    client, database = real_auth_client
    seeded_rep(database)
    assert client.post("/api/v1/auth/login", json={"username": "RepOne", "password": "correct horse"}).status_code == 200


@pytest.mark.parametrize("username,password", [
    ("repone", "wrong password"),
    ("nobody-by-this-name", "correct horse"),
    ("repone", ""),
])
def test_login_rejects_bad_credentials_without_saying_which_part_was_wrong(real_auth_client, username, password):
    client, database = real_auth_client
    seeded_rep(database)
    if password == "":
        # Pydantic's min_length=1 rejects this before it reaches the handler.
        response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
        assert response.status_code == 422
        return
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid username or password"


def test_a_deactivated_user_cannot_log_in_even_with_the_right_password(real_auth_client):
    client, database = real_auth_client
    seeded_rep(database, active=False)
    response = client.post("/api/v1/auth/login", json={"username": "repone", "password": "correct horse"})
    assert response.status_code == 401


def test_a_user_with_no_password_set_yet_cannot_log_in(real_auth_client):
    client, database = real_auth_client
    database.seed_identity(User(id="rep-1", username="repone", email="rep@example.com", display_name="Rep One", role="rep"))
    response = client.post("/api/v1/auth/login", json={"username": "repone", "password": "anything"})
    assert response.status_code == 401


def test_missing_credentials_are_refused_by_default(real_auth_client):
    client, database = real_auth_client
    seeded_rep(database, role="owner")
    response = client.get("/api/v1/current-user")
    assert response.status_code == 401




@pytest.mark.parametrize("header", ["not-bearer-at-all", "Bearer", "Bearer ", "Basic dXNlcjpwYXNz"])
def test_a_malformed_authorization_header_is_refused(real_auth_client, header):
    client, _database = real_auth_client
    response = client.get("/api/v1/current-user", headers={"Authorization": header})
    assert response.status_code == 401


def test_a_tampered_token_is_refused(real_auth_client):
    client, database = real_auth_client
    seeded_rep(database)
    login = client.post("/api/v1/auth/login", json={"username": "repone", "password": "correct horse"})
    token = login.json()["token"]
    tampered = token[:-1] + ("0" if token[-1] != "0" else "1")
    response = client.get("/api/v1/current-user", headers={"Authorization": f"Bearer {tampered}"})
    assert response.status_code == 401


def test_a_token_for_a_since_deactivated_user_stops_working(real_auth_client):
    client, database = real_auth_client
    seeded_rep(database)
    token = client.post("/api/v1/auth/login", json={"username": "repone", "password": "correct horse"}).json()["token"]
    assert client.get("/api/v1/current-user", headers={"Authorization": f"Bearer {token}"}).status_code == 200

    async def deactivate(session):
        user = await session.get(User, "rep-1")
        user.active = False
        await session.commit()

    database.run(deactivate)
    response = client.get("/api/v1/current-user", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


def test_a_token_for_a_deleted_user_stops_working(real_auth_client):
    client, database = real_auth_client
    seeded_rep(database)
    token = client.post("/api/v1/auth/login", json={"username": "repone", "password": "correct horse"}).json()["token"]

    async def delete_user(session):
        user = await session.get(User, "rep-1")
        await session.delete(user)
        await session.commit()

    database.run(delete_user)
    response = client.get("/api/v1/current-user", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


def test_a_rep_token_is_refused_by_owner_only_routes(real_auth_client):
    client, database = real_auth_client
    seeded_rep(database)
    token = client.post("/api/v1/auth/login", json={"username": "repone", "password": "correct horse"}).json()["token"]
    response = client.get("/api/v1/auth/representatives", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 403


def test_a_owner_token_reaches_owner_only_routes(real_auth_client):
    client, database = real_auth_client
    seeded_rep(database, role="owner")
    token = client.post("/api/v1/auth/login", json={"username": "repone", "password": "correct horse"}).json()["token"]
    response = client.get("/api/v1/auth/representatives", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200


def test_changing_a_password_immediately_invalidates_the_old_one(real_auth_client):
    client, database = real_auth_client
    seeded_rep(database)

    async def change_password(session):
        user = await session.get(User, "rep-1")
        user.password_hash = security.hash_password("a new password")
        await session.commit()

    database.run(change_password)
    old = client.post("/api/v1/auth/login", json={"username": "repone", "password": "correct horse"})
    assert old.status_code == 401
    new = client.post("/api/v1/auth/login", json={"username": "repone", "password": "a new password"})
    assert new.status_code == 200


def test_password_change_revokes_old_tokens(real_auth_client):
    client, database = real_auth_client
    rep_id = seeded_rep(database)
    old = client.post("/api/v1/auth/login", json={"username":"repone", "password":"correct horse"}).json()["token"]
    async def change(session):
        user = await session.get(User, rep_id)
        user.password_hash = security.hash_password("a new password")
        await session.commit()
    database.run(change)
    assert client.get("/api/v1/current-user", headers={"Authorization":f"Bearer {old}"}).status_code == 401
    fresh = client.post("/api/v1/auth/login", json={"username":"repone", "password":"a new password"}).json()["token"]
    assert client.get("/api/v1/current-user", headers={"Authorization":f"Bearer {fresh}"}).status_code == 200


def test_the_command_security_route_no_longer_claims_no_login(real_auth_client):
    client, database = real_auth_client
    seeded_rep(database, role="owner")
    token = client.post("/api/v1/auth/login", json={"username": "repone", "password": "correct horse"}).json()["token"]
    response = client.get("/api/v1/command/security", headers={"Authorization": f"Bearer {token}"})
    assert response.json()["operator_mode"] == "token-login"


def test_http_only_cookie_is_issued_and_revoked_after_password_reset(real_auth_client):
    client, database = real_auth_client
    seeded_rep(database)
    login = client.post("/api/v1/auth/login", json={"username": "repone", "password": "correct horse"})
    assert login.status_code == 200
    assert "httponly" in login.headers["set-cookie"].lower()
    cookie = login.cookies["forge_session"]
    assert client.get("/api/v1/current-user", headers={"Cookie": f"forge_session={cookie}"}).status_code == 200
    async def change(session):
        user = await session.get(User, "rep-1")
        user.password_hash = security.hash_password("a new password")
        await session.commit()
    database.run(change)
    assert client.get("/api/v1/current-user", headers={"Cookie": f"forge_session={cookie}"}).status_code == 401
    logout = client.post("/api/v1/auth/logout")
    assert logout.status_code == 200 and "max-age=0" in logout.headers["set-cookie"].lower()
