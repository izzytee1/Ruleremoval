"""Local database and security regressions without provider or network access."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.dialects import postgresql

from forge_backend.core import request_security, security
from forge_backend.core.config import settings
from forge_backend.models import CrmSession, User, Organization, SmsCampaign
from forge_backend.services.crm_sessions import issue_session, session_is_live, touch_statement, revoke_statement
from forge_backend.main import running_campaign_query


@pytest.fixture
def local_db():
    # Real SQLite transactions using the stdlib driver, not fake DB responses.
    engine = create_engine('sqlite://')
    for table in (User.__table__, Organization.__table__, CrmSession.__table__):
        table.create(engine)
    with Session(engine, expire_on_commit=False) as db:
        user = User(id='rep-1', username='rep', email='rep@example.test', display_name='Rep', token_version=0)
        db.add(user)
        db.commit()
        yield db, user
    engine.dispose()


def test_individual_sessions_and_helper_tokens_share_only_their_own_revocation(local_db):
    db, user = local_db
    first, second = issue_session(db, user), issue_session(db, user)
    db.commit()
    a, b = [security.verify_token_claims(token, settings.secret_key) for token in (first, second)]
    assert a.session_id != b.session_id
    helper = security.create_token(user.id, settings.secret_key, 300, 0, session_id=a.session_id)
    assert security.verify_token_claims(helper, settings.secret_key) == a
    moment = datetime.now(timezone.utc)
    assert db.execute(revoke_statement(a.session_id, a.user_id, moment)).rowcount == 1
    db.commit()
    assert not session_is_live(db.get(CrmSession, a.session_id), a, moment)
    assert session_is_live(db.get(CrmSession, b.session_id), b, moment)
    assert db.execute(touch_statement(a.session_id, a.user_id, moment)).rowcount == 0
    assert db.execute(revoke_statement(a.session_id, a.user_id, moment)).rowcount == 0


def test_idle_session_remains_live_and_other_session_is_independent(local_db):
    db, user = local_db
    old, fresh = [security.verify_token_claims(issue_session(db, user), settings.secret_key) for _ in range(2)]
    db.commit()
    moment = datetime.now(timezone.utc)
    db.get(CrmSession, old.session_id).last_activity_at = moment - timedelta(minutes=61)
    db.commit()
    assert db.execute(touch_statement(old.session_id, user.id, moment)).rowcount == 1
    assert db.execute(touch_statement(fresh.session_id, user.id, moment)).rowcount == 1
    db.commit()
    assert db.execute(touch_statement(fresh.session_id, 'wrong-user', moment)).rowcount == 0


def test_expired_session_cannot_be_refreshed(local_db):
    db, user = local_db
    claims = security.verify_token_claims(issue_session(db, user), settings.secret_key)
    db.commit()
    moment = datetime.now(timezone.utc)
    row = db.get(CrmSession, claims.session_id)
    row.expires_at = moment - timedelta(seconds=1)
    db.commit()
    assert not session_is_live(row, claims, moment)
    assert db.execute(touch_statement(claims.session_id, user.id, moment)).rowcount == 0


def test_delayed_request_cannot_move_session_activity_backwards(local_db):
    db, user = local_db
    claims = security.verify_token_claims(issue_session(db, user), settings.secret_key)
    db.commit()
    moment = datetime.now(timezone.utc)
    assert db.execute(touch_statement(claims.session_id, user.id, moment)).rowcount == 1
    assert db.execute(touch_statement(claims.session_id, user.id, moment - timedelta(seconds=1))).rowcount == 1
    db.commit(); db.expire_all()
    assert db.get(CrmSession, claims.session_id).last_activity_at.replace(tzinfo=timezone.utc) == moment


@pytest.mark.parametrize('stored', ['pbkdf2_sha256$0$' + '00'*16 + '$' + '00'*32,
    'pbkdf2_sha256$999999999$' + '00'*16 + '$' + '00'*32, 'pbkdf2_sha256$1$$'])
def test_invalid_password_hash_parameters_do_not_raise(stored):
    assert not security.verify_password('test', stored)


def test_rate_limiter_caps_unique_clients_without_evicting_active_limits(monkeypatch):
    monkeypatch.setattr(request_security, 'TRACKED_CLIENT_LIMIT', 2)
    monkeypatch.setattr(settings, 'request_rate_limit_per_minute', 1)
    clock = [100.0]
    monkeypatch.setattr(request_security, 'monotonic', lambda: clock[0])
    def request(host): return SimpleNamespace(client=SimpleNamespace(host=host))
    for host in ('a', 'b'):
        request_security.enforce_rate_limit(request(host))
    for host in ('c', 'a'):
        with pytest.raises(HTTPException) as exc:
            request_security.enforce_rate_limit(request(host))
        assert exc.value.status_code == 429
    assert len(request_security._hits) == 2
    clock[0] += 61
    request_security.enforce_rate_limit(request('c'))
    assert set(request_security._hits) == {'c'}


def test_scheduler_rechecks_running_under_row_lock_without_retired_global_pause():
    query = running_campaign_query().where(SmsCampaign.id == 'campaign-1').with_for_update(skip_locked=True)
    sql = str(query.compile(dialect=postgresql.dialect(), compile_kwargs={'literal_binds': True}))
    assert "sms_campaigns.state = 'running'" in sql
    assert 'NOT (EXISTS' not in sql
    assert 'FOR UPDATE SKIP LOCKED' in sql
    assert "sms_campaigns.id = 'campaign-1'" in sql


@pytest.mark.parametrize('response', [{}, {'ok': False}, {'id': 'wa-1', 'ok': False}, {'id': ''}, {'id': 'wa-1', 'error': 'failed'}])
def test_whatsapp_send_requires_acknowledgment(response):
    from forge_backend.services.wa_engine import validate_wa_response, WaEngineError
    with pytest.raises(WaEngineError, match='not acknowledged'):
        validate_wa_response('POST', '/send', response)


def test_whatsapp_acknowledgment_preserves_read_operations_and_success():
    from forge_backend.services.wa_engine import validate_wa_response
    assert validate_wa_response('POST', '/send', {'id': 'wa-1', 'status': 'sent'})['id'] == 'wa-1'
    assert validate_wa_response('GET', '/health', {'connected': False}) == {'connected': False}
