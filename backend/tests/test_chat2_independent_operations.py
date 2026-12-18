"""Chat 2 regressions with isolated SQL and simulated transports only."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from forge_backend.models import EmailCampaignRecipient, SmsCampaignRecipient, EmailOptOut
from forge_backend.services.campaign_review import campaign_job_replay
from forge_backend.services.lead_identity import campaign_block_reason


@pytest.mark.parametrize('model,address_field,address,extra', [
    (EmailCampaignRecipient, 'email_address', 'repeat@example.test', {'rendered_subject': 'Subject', 'rendered_body': 'Body'}),
    (SmsCampaignRecipient, 'phone_number', '+12125550100', {'rendered_message': 'Body'}),
])
def test_distinct_jobs_can_share_destination(model, address_field, address, extra):
    engine = create_engine('sqlite:///:memory:')
    model.__table__.create(engine)
    ids = [str(uuid4()), str(uuid4())]
    with Session(engine) as session:
        for job_id in ids:
            session.add(model(id=job_id, campaign_id='campaign', lead_id='lead', **{address_field: address}, **extra))
        session.commit()
        assert len(session.scalars(select(model)).all()) == 2
        db = SimpleNamespace(get=AsyncMock(side_effect=session.get))
        assert asyncio.run(campaign_job_replay(db, model, 'campaign', ids[0], 'lead', address_field, address))
        assert not asyncio.run(campaign_job_replay(db, model, 'campaign', str(uuid4()), 'lead', address_field, address))
        with pytest.raises(HTTPException) as error:
            asyncio.run(campaign_job_replay(db, model, 'other', ids[0], 'lead', address_field, address))
        assert error.value.status_code == 409
    engine.dispose()


def test_manual_operations_do_not_require_a_key(monkeypatch):
    from forge_backend.api import router
    reserve = AsyncMock(side_effect=[True, False, True])
    monkeypatch.setattr(router, 'reserve_outbound_send', reserve)
    db, user = object(), SimpleNamespace(id='rep')
    for _ in range(2):
        assert asyncio.run(router.reserve_manual_send(db, user, 'email', None)) is None
    reserve.assert_not_awaited()
    first = asyncio.run(router.reserve_manual_send(db, user, 'email', 'same-key'))
    with pytest.raises(HTTPException) as error:
        asyncio.run(router.reserve_manual_send(db, user, 'email', 'same-key'))
    assert error.value.status_code == 409
    assert first != asyncio.run(router.reserve_manual_send(db, user, 'email', 'different-key'))


def test_invalid_flag_is_not_unsubscribe():
    db = SimpleNamespace(get=AsyncMock(side_effect=[None, EmailOptOut(email_address='repeat@example.test', source='test')]), scalar=AsyncMock())
    assert asyncio.run(campaign_block_reason(db, 'lead', 'email', 'repeat@example.test')) is None
    assert asyncio.run(campaign_block_reason(db, 'lead', 'email', 'repeat@example.test')) == 'Email address is unsubscribed'
    db.scalar.assert_not_awaited()


def test_private_manual_send_twice_without_key(monkeypatch):
    from forge_backend.api import router
    from test_private_provider_mail import mailbox
    box = mailbox()
    box.smtp_host, box.smtp_port = 'smtp.example.test', 465
    db = SimpleNamespace(add=Mock(), commit=AsyncMock(), flush=AsyncMock())
    user = SimpleNamespace(id='rep', _forge_organization_id='org')
    monkeypatch.setattr(router, 'resolve_sending_mailbox', AsyncMock(return_value=box))
    monkeypatch.setattr(router, 'require_email_recipient_access', AsyncMock(return_value=None))
    monkeypatch.setattr(router, 'decrypt_secret', lambda _: 'synthetic')
    transport = AsyncMock(side_effect=['provider-id-1', 'provider-id-2'])
    monkeypatch.setattr(router, 'run_in_threadpool', transport)
    payload = router.CommunicationEmailIn(from_mailbox=box.email_address, to='recipient@example.test', body='synthetic')
    for _ in range(2):
        result = asyncio.run(router.communication_email_send(payload, user, db))
        assert result['accepted'] and not result['sent']
    assert transport.await_count == 2
    db.add.assert_not_called()
    db.commit.assert_not_awaited()


def test_campaign_dispatch_keeps_independent_jobs_separate(monkeypatch):
    from forge_backend.models import Mailbox, MessageTemplate, EmailCampaign
    from forge_backend.services import email_campaign_engine as engine
    from forge_backend.services.email_transport import EmailTransportError
    actor = SimpleNamespace(id='rep')
    lead = SimpleNamespace(id='lead', external_id='L1')
    box = Mailbox(id='box', email_address='sender@scottdaleinvestments.com', enabled=True, smtp_host='smtp.example.test', smtp_port=465, password_encrypted='synthetic')
    template = MessageTemplate(channel='email', published=True, archived=False)
    jobs = [EmailCampaignRecipient(id=str(uuid4()), campaign_id='campaign', lead_id='lead', email_address='repeat@example.test', rendered_subject='subject', rendered_body='body', attempt_count=0) for _ in range(3)]
    db = SimpleNamespace(get=AsyncMock(side_effect=lambda model, _id: box if model is Mailbox else template), scalar=AsyncMock(side_effect=jobs), scalars=AsyncMock(side_effect=[result for job in jobs for result in (SimpleNamespace(all=lambda job=job: [job]), SimpleNamespace(all=lambda: [SimpleNamespace(normalized_value="repeat@example.test")]))]), add=Mock())
    campaign = EmailCampaign(id='campaign', owner_user_id='rep', sender_user_id='rep', mailbox_id='box', template_id='template', state='running', routing_index=0)
    for name, value in {'park_uncertain_campaign_jobs':0, 'refresh_member_authorization':actor, 'mailbox_accessible':True, 'require_lead_access':lead, 'campaign_block_reason':None, 'schedule_next_pending':None, 'mark_outbound_attempt':None, 'record_outbound_send':None}.items():
        monkeypatch.setattr(engine, name, AsyncMock(return_value=value))
    from forge_backend.services.outbound_reservations import operation_key
    reserve = AsyncMock(side_effect=[{operation_key('campaign', jobs[0].id, 'email')}, {operation_key('campaign', jobs[1].id, 'email')}, set()])
    monkeypatch.setattr(engine, 'reserve_outbound_group', reserve)
    monkeypatch.setattr(engine, 'decrypt_secret', lambda _: 'synthetic')
    transport = AsyncMock(side_effect=[EmailTransportError('unknown'), 'provider-id'])
    monkeypatch.setattr(engine, 'run_in_threadpool', transport)
    results = [asyncio.run(engine.enqueue_next_email_recipient(db, campaign)) for _ in jobs]
    assert [job.status for job in jobs] == ['uncertain', 'accepted', 'uncertain']
    assert [r.get('accepted', False) for r in results] == [False, True, False]
    assert not any(r['sent'] for r in results)
    assert campaign.state == 'running'
    assert transport.await_count == 2
    assert all(call.kwargs['bcc'] is None for call in transport.await_args_list)
    assert len({call.kwargs['jobs'][0][0] for call in reserve.await_args_list}) == 3
