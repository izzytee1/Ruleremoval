"""Local persistence and dispatch-guard tests. No real provider requests."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.ext.asyncio import AsyncEngine

from forge_backend.models import OutboundReservation, SmsCampaignRecipient
from forge_backend.services import auto_send_cascade, campaign_engine
from forge_backend.services.outbound_reservations import (
    UNCERTAIN_REASON, operation_key, organization_for, recorded_statement,
    reservation_insert, unresolved_query, reserve_outbound_send, park_uncertain_campaign_jobs,
)
from forge_backend.services.phone_engine import PhoneEngineError, validate_phone_response, require_phone_acknowledgment

MOMENT = datetime(2026, 11, 26, 12, tzinfo=timezone.utc)
KEY = operation_key('campaign', 'recipient', 'sms')


def reserve(org='tenant-a', key=KEY, channel='sms'):
    return reservation_insert(org, key, channel, scope='campaign', parent_id='campaign', item_id='recipient')


@pytest.fixture
def engine(tmp_path):
    engine = create_engine(f'sqlite:///{tmp_path}/reservations.sqlite')
    OutboundReservation.__table__.create(engine)
    yield engine
    engine.dispose()


def test_reservation_survives_business_rollback_and_reopen(engine):
    with engine.begin() as conn:
        conn.execute(reserve())
    with engine.connect() as conn:
        assert conn.execute(recorded_statement('tenant-a', KEY)).rowcount == 1
        conn.rollback()
    with Session(engine) as session:
        row = session.scalar(unresolved_query('tenant-a', 'campaign', 'campaign'))
        assert row.operation_key == KEY and row.state == 'reserved'
        with pytest.raises(IntegrityError):
            session.execute(reserve())
        session.rollback()
        assert session.scalar(unresolved_query('tenant-a', 'campaign', 'campaign')) is not None


def test_recorded_completion_never_allows_key_reuse(engine):
    with engine.begin() as conn:
        conn.execute(reserve())
        assert conn.execute(recorded_statement('tenant-a', KEY)).rowcount == 1
        assert conn.execute(recorded_statement('tenant-a', KEY)).rowcount == 0
    with Session(engine) as session:
        assert session.scalar(unresolved_query('tenant-a', 'campaign', 'campaign')) is None
        assert session.get(OutboundReservation, ('tenant-a', KEY)).state == 'recorded'
        with pytest.raises(IntegrityError):
            session.execute(reserve())


def test_concurrent_workers_only_one_reservation_wins(engine):
    def attempt(_):
        try:
            with engine.begin() as conn:
                conn.execute(reserve())
            return True
        except IntegrityError:
            return False
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(attempt, range(12)))
    assert results.count(True) == 1
    assert results.count(False) == 11


def test_tenant_keys_and_parent_scope_are_independent(engine):
    with engine.begin() as conn:
        conn.execute(reserve())
        conn.execute(reserve('tenant-b'))
    with Session(engine) as session:
        assert session.scalar(unresolved_query('tenant-a', 'campaign', 'campaign')).organization_id == 'tenant-a'
        assert session.scalar(unresolved_query('tenant-b', 'campaign', 'campaign')).organization_id == 'tenant-b'
        assert session.scalar(unresolved_query('tenant-c', 'campaign', 'campaign')) is None
        assert session.scalar(unresolved_query('tenant-a', 'cascade', 'campaign')) is None
        assert session.scalar(unresolved_query('tenant-a', 'campaign', 'other')) is None


def test_invalid_reservation_context_fails_closed():
    with pytest.raises(RuntimeError, match='Organization context'):
        organization_for(SimpleNamespace(info={}))
    with pytest.raises(RuntimeError, match='Organization context'):
        asyncio.run(reserve_outbound_send(SimpleNamespace(info={}), key=KEY, channel='sms', scope='campaign', parent_id='campaign', item_id='recipient'))
    with pytest.raises(RuntimeError, match='independent database connection'):
        asyncio.run(reserve_outbound_send(SimpleNamespace(info={'organization_id':'tenant-a'}, bind=None), key=KEY, channel='sms', scope='campaign', parent_id='campaign', item_id='recipient'))


def test_sqlite_dispatch_fails_before_reservation_or_provider_call():
    engine = MagicMock(spec=AsyncEngine)
    engine.dialect.name = 'sqlite'
    db = SimpleNamespace(info={'organization_id': 'tenant-a'}, bind=engine)
    with pytest.raises(RuntimeError, match='Durable outbound sending requires PostgreSQL'):
        asyncio.run(reserve_outbound_send(db, key=KEY, channel='call', scope='cascade', parent_id='run', item_id='run'))
    engine.connect.assert_not_called()


def test_operation_identity_is_stable_and_separates_channels_and_jobs():
    assert KEY == operation_key('campaign', 'recipient', 'sms')
    assert len(KEY) == 64
    assert len({KEY, operation_key('campaign','recipient','whatsapp'), operation_key('campaign','other','sms'),
                operation_key('cascade','recipient','sms'), operation_key('cascade','recipient','sms','other')}) == 5


def test_postgres_statements_include_tenant_and_pending_state():
    sql = str(recorded_statement('tenant-a', KEY).compile(dialect=postgresql.dialect(), compile_kwargs={'literal_binds': True}))
    assert "organization_id = 'tenant-a'" in sql and "state = 'reserved'" in sql and "state='recorded'" in sql
    sql = str(unresolved_query('tenant-a','campaign','campaign').compile(dialect=postgresql.dialect(), compile_kwargs={'literal_binds': True}))
    assert "organization_id = 'tenant-a'" in sql and "state = 'reserved'" in sql and "scope = 'campaign'" in sql


@pytest.mark.parametrize('response', [{}, {'ok': 'true'}, {'ok': 1}, {'ok': True, 'error': 'failed'}, {'ok': True, 'acceptedByPhone': False}])
def test_phone_send_cannot_succeed_without_acknowledgment(response):
    with pytest.raises(PhoneEngineError):
        validate_phone_response('POST', '/send-sms?device=one', response)


def test_phone_acknowledgment_preserves_explicit_rejection_and_read_operations():
    assert validate_phone_response('POST','/call',{'ok':True}) == {'ok':True}
    assert validate_phone_response('POST','/send-sms',{'ok':False,'error':'offline'})['ok'] is False
    with pytest.raises(PhoneEngineError):
        require_phone_acknowledgment({'ok':False},'send-sms')
    assert validate_phone_response('GET','/health',{}) == {}


def test_campaign_quarantines_uncertain_operation_and_does_not_send(monkeypatch):
    """Removal Target 64 removed campaign-wide uncertain-outcome pause; Retained Rules 13 & 23
    still park unresolved reservations without blocking unrelated work or re-dispatching."""
    campaign = SimpleNamespace(id='campaign', state='running', paused_at=None, start_at=None, timezone='UTC', completed_at=None)
    park = AsyncMock(return_value=1)
    monkeypatch.setattr(campaign_engine, 'park_uncertain_campaign_jobs', park)
    provider = AsyncMock(side_effect=AssertionError('must not dispatch'))
    monkeypatch.setattr(campaign_engine, 'phone_request', provider)
    db = SimpleNamespace(scalar=AsyncMock(side_effect=[None, 0, 1]))
    result = asyncio.run(campaign_engine.enqueue_next_recipient(db, campaign, MOMENT))
    assert result['reason'] == 'no_pending_recipient' and campaign.state == 'running'
    park.assert_awaited_once_with(db, 'campaign', SmsCampaignRecipient)
    provider.assert_not_awaited()


def test_only_affected_pending_job_is_parked(engine):
    SmsCampaignRecipient.__table__.create(engine)
    with engine.begin() as conn:
        conn.execute(reserve())
        for job in ('recipient', 'unrelated'):
            conn.execute(SmsCampaignRecipient.__table__.insert().values(id=job, campaign_id='campaign', lead_id='lead', phone_number='+12125550100' if job=='recipient' else '+12125550101', rendered_message='Synthetic', status='pending'))
        async def execute(statement):
            return conn.execute(statement)
        db = SimpleNamespace(info={'organization_id':'tenant-a'}, execute=execute)
        assert asyncio.run(park_uncertain_campaign_jobs(db, 'campaign', SmsCampaignRecipient)) == 1
        statuses = dict(conn.execute(select(SmsCampaignRecipient.id, SmsCampaignRecipient.status)).all())
        assert statuses == {'recipient':'uncertain', 'unrelated':'pending'}


def test_cascade_restart_stops_before_provider_on_unresolved_reservation(monkeypatch):
    """Retained Rule 23 + Target 64: an existing unresolved reservation blocks duplicate
    provider dispatch, records an uncertain attempt, and preserves send_uncertain on finish."""
    run = SimpleNamespace(id='run', lead_id='lead', state='calling', outcome=None, completed_at=None,
                          active_call_session_id=None, call_index=0, triggered_by_user_id='rep', acting_for_user_id=None)
    monkeypatch.setattr(auto_send_cascade, '_enabled_channels', AsyncMock(return_value=SimpleNamespace(enabled=True, call_enabled=True, sms_enabled=False, whatsapp_enabled=False, email_enabled=False)))
    monkeypatch.setattr(auto_send_cascade, 'authorize_cascade', AsyncMock(return_value=SimpleNamespace(id='rep')))
    monkeypatch.setattr(auto_send_cascade, 'mobile_numbers_for_lead', AsyncMock(return_value=['+12125550100']))
    monkeypatch.setattr(auto_send_cascade, 'campaign_block_reason', AsyncMock(return_value=None))
    monkeypatch.setattr(auto_send_cascade, '_reserve_step', AsyncMock(return_value=False))
    monkeypatch.setattr(auto_send_cascade, 'unresolved_outbound_send', AsyncMock(return_value=SimpleNamespace(channel='call')))
    provider = AsyncMock(side_effect=AssertionError('must not dispatch'))
    monkeypatch.setattr(auto_send_cascade, 'phone_request', provider)
    attempts = []
    db = SimpleNamespace(add=attempts.append, commit=AsyncMock(), flush=AsyncMock(),
                         get=AsyncMock(return_value=SimpleNamespace(id='lead')),
                         scalar=AsyncMock(return_value='a1'))
    first = asyncio.run(auto_send_cascade.advance_cascade(db, run, moment=MOMENT))
    assert first['reason'] == 'send_outcome_uncertain' and run.call_index == 1
    assert attempts[0].status == 'uncertain' and attempts[0].channel == 'call'
    second = asyncio.run(auto_send_cascade.advance_cascade(db, run, moment=MOMENT))
    assert second['reason'] == 'no_more_mobiles' and run.state == 'done' and run.outcome == 'send_uncertain'
    assert db.commit.await_count == 2
    provider.assert_not_awaited()

def test_campaign_uncertainty_does_not_count_as_success(monkeypatch):
    campaign = SimpleNamespace(state='running',paused_at=None)
    recipient = SimpleNamespace(id='recipient', attempt_count=1, status='pending', scheduled_for=MOMENT, failure_reason=None)
    schedule = AsyncMock()
    monkeypatch.setattr(campaign_engine, "schedule_next_pending", schedule)
    db = SimpleNamespace()
    result = asyncio.run(campaign_engine._uncertain_recipient(db,campaign,recipient,MOMENT,attempted=True))
    assert result['sent'] is False and recipient.attempt_count == 2 and recipient.status == 'uncertain'
    assert campaign.state == 'running' and campaign.paused_at is None
    schedule.assert_awaited_once_with(db, campaign, MOMENT)


def test_new_cascade_after_finished_uncertain_run_keeps_old_job_closed(monkeypatch):
    from forge_backend.models.cascade_entities import CascadeRun
    from sqlalchemy.orm import Session
    engine = create_engine('sqlite://')
    CascadeRun.__table__.create(engine)
    with Session(engine, expire_on_commit=False) as session:
        previous = CascadeRun(id='old-run', lead_id='lead', triggered_by_user_id='rep', state='done', outcome='send_uncertain', completed_at=MOMENT)
        session.add(previous)
        session.commit()
        monkeypatch.setattr(auto_send_cascade, 'authorize_cascade', AsyncMock())
        monkeypatch.setattr(auto_send_cascade, 'get_or_create_lead_settings', AsyncMock(return_value=SimpleNamespace(enabled=True, call_enabled=True)))
        async def scalar(statement):
            return session.scalar(statement)
        async def commit():
            session.commit()
        db = SimpleNamespace(scalar=scalar, execute=AsyncMock(), add=session.add, commit=commit)
        lead, rep = SimpleNamespace(id='lead'), SimpleNamespace(id='rep')
        new = asyncio.run(auto_send_cascade.start_cascade(db, lead, rep))
        assert new.id != previous.id and new.outcome is None
        assert previous.outcome == 'send_uncertain'
        assert auto_send_cascade._step_key(new, 'call', 'synthetic') != auto_send_cascade._step_key(previous, 'call', 'synthetic')
        with pytest.raises(auto_send_cascade.CascadeError, match='already running'):
            asyncio.run(auto_send_cascade.start_cascade(db, lead, rep))
    engine.dispose()
