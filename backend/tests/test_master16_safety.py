"""Focused service checks with isolated databases or DB doubles; no live provider."""
import asyncio
import json
from io import BytesIO
from unittest.mock import AsyncMock, Mock
from urllib.error import HTTPError

import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql

from forge_backend.api.ui_router import LeadNoteIn, replace_lead_note
from forge_backend.models import Lead, User
from forge_backend.models.ai_draft_entities import AiDraft
from forge_backend.services import auto_reply_drafts as ai
from forge_backend.services.lead_identity import apply_manual_status, StatusChangeError


def database(row=None):
    db = Mock()
    db.scalar = AsyncMock(return_value=row)
    db.execute = AsyncMock()
    db.commit = AsyncMock()
    return db


@pytest.mark.parametrize('status', ['attempted', 'engaging', 'contract', 'closed', 'ignore'])
def test_manual_status_sets_flags_revision_and_audit(status):
    lead = Lead(id='id', external_id='external', status='new', attempted=False,
                do_not_engage=False, unsubscribed=False, revision=4)
    db = database()
    asyncio.run(apply_manual_status(db, lead, status, 'rep', expected_revision=4, source='voice'))
    assert lead.status == status and lead.revision == 5
    assert bool(lead.attempted) == (status != 'ignore')
    assert bool(lead.do_not_engage) == (status == 'ignore')
    assert db.add.call_args.args[0].metadata_json == {'previous_status':'new', 'status':status, 'source':'voice'}
    assert db.execute.await_count == int(status == 'ignore')


@pytest.mark.parametrize('stage,flag,unsubscribed', [('ignore',False,False),('new',True,False),('contract',False,True)])
def test_status_never_removes_suppression(stage, flag, unsubscribed):
    lead = Lead(status=stage, do_not_engage=flag, unsubscribed=unsubscribed, revision=8)
    db = database()
    with pytest.raises(StatusChangeError, match='opt-in'):
        asyncio.run(apply_manual_status(db, lead, 'new', 'rep'))
    assert lead.status == stage and lead.revision == 8
    assert lead.do_not_engage == flag and lead.unsubscribed == unsubscribed
    db.add.assert_not_called()


def test_status_stale_revision_is_rejected():
    lead = Lead(status='contract', revision=9)
    db = database()
    with pytest.raises(StatusChangeError, match='Refresh'):
        asyncio.run(apply_manual_status(db, lead, 'engaging', 'rep', expected_revision=8))
    assert lead.status == 'contract' and lead.revision == 9
    db.add.assert_not_called()


def test_note_stale_revision_rejected_without_commit():
    lead = Lead(external_id='L-1', owner_user_id='rep', notes='Newest', revision=8)
    db = database(lead)
    with pytest.raises(HTTPException) as error:
        asyncio.run(replace_lead_note('L-1', LeadNoteIn(note='Old', expected_revision=7), User(id='rep', role='rep'), db))
    assert error.value.status_code == 409
    assert lead.notes == 'Newest' and lead.revision == 8
    db.commit.assert_not_awaited()
    db.add.assert_not_called()


def test_note_identical_retry_is_idempotent_even_after_revision_changes():
    lead = Lead(external_id='L-1', owner_user_id='rep', notes='Saved', revision=8)
    db = database(lead)
    asyncio.run(replace_lead_note('L-1', LeadNoteIn(note='Saved', expected_revision=7), User(id='rep', role='rep'), db))
    db.commit.assert_not_awaited()
    assert lead.revision == 8


def test_ai_history_query_is_scoped_tosame_lead_and_operator():
    db = database()
    db.scalars = AsyncMock(return_value=Mock(all=Mock(return_value=[])))
    result = asyncio.run(ai.retrieve_similar_examples(db, 'sms', 'hello', lead_id='lead-A', requested_by_user_id='rep-A'))
    assert result == []
    statement = db.scalars.await_args.args[0].compile(dialect=postgresql.dialect())
    assert 'ai_drafts.lead_id =' in str(statement) and 'ai_drafts.requested_by_user_id =' in str(statement)
    assert {'lead-A','rep-A'}.issubset(set(value for value in statement.params.values() if isinstance(value,str)))


def test_ai_approval_locks_pending_row():
    from dbfixtures import temporary_database
    from sqlalchemy import event

    with temporary_database() as db:
        db.seed_identity(User(id='rep', username='lock-rep', email='lock-rep@example.test',
                              display_name='Test Rep', role='rep', active=True),
                         permissions=('ai.drafts.use', 'leads.read'))
        db.seed(Lead(id='lead', external_id='L-lock', company_name='Test Company',
                     contact_name='Test Contact', status='new', owner_user_id='rep'),
                AiDraft(id='draft', lead_id='lead', requested_by_user_id='rep',
                        channel='sms', status='pending', draft_body='Hello'))

        async def work(session):
            actor = await session.get(User, 'rep')
            statements = []

            def capture(state):
                statements.append(str(state.statement.compile(dialect=postgresql.dialect())))

            event.listen(session.sync_session, 'do_orm_execute', capture)
            try:
                result = await ai.resolve_draft(session, 'draft', actor=actor, action='approve')
                assert result.status == 'approved'
                assert any('FROM ai_drafts' in sql and 'FOR UPDATE' in sql for sql in statements)
                with pytest.raises(ai.DraftError, match='already resolved'):
                    await ai.resolve_draft(session, 'draft', actor=actor, action='reject')
            finally:
                event.remove(session.sync_session, 'do_orm_execute', capture)

        db.run(work)

        async def verify(session):
            stored = await session.get(AiDraft, 'draft')
            assert stored.status == 'approved'
            assert stored.final_body == 'Hello'
            assert stored.resolved_by_user_id == 'rep'

        db.run(verify)


@pytest.mark.parametrize('body', [b'not json', b'{"choices":[{"message":{"content":null}}]}', b'{"choices":[{"message":{"content":""}}]}'])
def test_ai_rejects_malformed_or_empty_provider_response(monkeypatch, body):
    monkeypatch.setattr(ai, 'urlopen', lambda *args, **kwargs: BytesIO(body))
    with pytest.raises(ai.ProviderError):
        ai._call_groq('test-only', 'hello', [])


def test_ai_provider_error_does_not_echo_private_payload(monkeypatch):
    def fail(*args, **kwargs):
        raise HTTPError('https://api.groq.com', 429, 'error', {}, BytesIO(b'PRIVATE CUSTOMER CONTENT'))
    monkeypatch.setattr(ai, 'urlopen', fail)
    with pytest.raises(ai.ProviderError) as error:
        ai._call_groq('test-only', 'hello', [])
    assert '429' in str(error.value) and 'PRIVATE' not in str(error.value)
