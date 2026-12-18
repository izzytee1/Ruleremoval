"""Synthetic regressions for defects found in the merged source."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from forge_backend.api import router
from forge_backend.models import Mailbox, User, Organization, OrganizationMembership, Role
from forge_backend.services import campaign_engine


@pytest.fixture
def mail_store():
    engine = create_engine('sqlite://')  # Query semantics only, not RLS qualification.
    for model in (User, Organization, Role, OrganizationMembership, Mailbox):
        model.__table__.create(engine)
    try:
        with Session(engine) as db:
            db.add(Organization(id="org", name="Synthetic", slug="synthetic"))
            db.add(Role(id="rep-role", organization_id="org", name="rep", system_name="rep"))
            for user_id in ("rep", "other"):
                db.add(User(id=user_id, username=user_id, email=f"{user_id}@example.test", display_name=user_id))
            db.flush()
            db.add(OrganizationMembership(organization_id="org", user_id="rep", role_id="rep-role", personal_email_allowed=True))
            db.add(OrganizationMembership(organization_id="org", user_id="other", role_id="rep-role", personal_email_allowed=True))
            db.flush()
            db.add_all([
                Mailbox(id='a', owner_user_id='rep', email_address='a@example.test', display_name='Same'),
                Mailbox(id='b', owner_user_id='rep', email_address='b@example.test', display_name='Same'),
                Mailbox(id='c', owner_user_id='rep', email_address='c@example.test', display_name='a@example.test'),
                Mailbox(id='d', owner_user_id='other', email_address='d@example.test', display_name='Hidden'),
            ])
            db.commit()
            yield SimpleNamespace(scalar=AsyncMock(side_effect=db.scalar), scalars=AsyncMock(side_effect=db.scalars))
    finally:
        engine.dispose()


@pytest.mark.parametrize('multipart', [False, True])
def test_ambiguous_sender_fails_before_send(mail_store, monkeypatch, multipart):
    send = AsyncMock(return_value={'sent': True})
    monkeypatch.setattr(router, 'send_private_message', send)
    user = SimpleNamespace(id='rep', _forge_organization_id='org')
    if multipart:
        request = router.communication_email_send_multipart(from_mailbox='Same', to='x@example.test', cc=None,
            bcc=None, subject='', body='body', html=None, lead_id=None, track=False, files=[], user=user,
            db=mail_store, idempotency_key='synthetic-operation')
    else:
        request = router.communication_email_send(router.CommunicationEmailIn(from_mailbox='Same',
            to='x@example.test', body='body'), user, mail_store, 'synthetic-operation')
    with pytest.raises(HTTPException) as error:
        asyncio.run(request)
    assert error.value.status_code == 409
    assert 'ambiguous' in error.value.detail.lower()
    send.assert_not_awaited()


def test_exact_email_wins_over_matching_display_name(mail_store, monkeypatch):
    send = AsyncMock(return_value={'sent': True})
    monkeypatch.setattr(router, 'send_private_message', send)
    user = SimpleNamespace(id='rep', _forge_organization_id='org')
    asyncio.run(router.communication_email_send(router.CommunicationEmailIn(from_mailbox='a@example.test',
        to='x@example.test', body='body'), user, mail_store, 'synthetic-operation'))
    assert send.await_args.args[2].id == 'a'


def test_other_reps_private_mailbox_is_not_a_sender(mail_store, monkeypatch):
    send = AsyncMock()
    monkeypatch.setattr(router, 'send_private_message', send)
    with pytest.raises(HTTPException) as error:
        asyncio.run(router.communication_email_send(router.CommunicationEmailIn(from_mailbox='d@example.test',
            to='x@example.test', body='body'), SimpleNamespace(id='rep', _forge_organization_id='org'), mail_store, 'synthetic-operation'))
    assert error.value.status_code == 503
    send.assert_not_awaited()


def test_malformed_phone_does_not_break_other_inventory(monkeypatch):
    valid = {'id': 'good', 'bluetoothConnectionStatus': 'Connected', 'selected': False, 'sendCount': 1}
    invalid = {'id': 'bad', 'bluetoothConnectionStatus': 'Connected', 'sendCount': 'not-a-number'}
    monkeypatch.setattr(campaign_engine, 'phone_request', AsyncMock(return_value={'ok': True, 'devices': [invalid, valid]}))
    rows = asyncio.run(campaign_engine._bridge_devices('rep', refresh=False))
    assert {row['id']: row['send_count'] for row in rows} == {'bad': 0, 'good': 1}
    assert all(row['connected'] for row in rows)


def test_invalid_device_identifier_is_not_routable():
    assert campaign_engine.normalize_engine_device({'id': {'bad': 'id'}, 'bluetoothConnectionStatus': 'Connected'}) is None


def test_missing_exact_address_never_falls_back_to_display_label(mail_store, monkeypatch):
    send = AsyncMock(return_value={'sent': True})
    monkeypatch.setattr(router, 'send_private_message', send)
    # A disabled exact sender must not be replaced by another mailbox with
    # that address as its display name.
    from forge_backend.services.mailbox_access import resolve_sending_mailbox
    user = SimpleNamespace(id='rep', _forge_organization_id='org')
    # Existing fixture has a display name equal to an address owned by rep.
    # Simulate the exact account becoming disabled while its alias remains.
    db = mail_store.scalar.side_effect.__self__
    db.get(Mailbox, 'a').enabled = False
    db.commit()
    with pytest.raises(HTTPException) as error:
        asyncio.run(resolve_sending_mailbox(mail_store, user, 'a@example.test'))
    assert error.value.status_code == 503
    send.assert_not_awaited()


@pytest.mark.parametrize('active_org', [True, False])
def test_active_member_query_rejects_retired_roles_and_inactive_org(active_org):
    from forge_backend.api.dependencies import active_members
    from forge_backend.models import User, Organization, OrganizationMembership, Role
    engine = create_engine('sqlite://')
    try:
        for model in (User, Organization, Role, OrganizationMembership):
            model.__table__.create(engine)
        with Session(engine) as db:
            db.add(Organization(id='org', name='Synthetic', slug='synthetic', active=active_org))
            for name in ('owner', 'rep', 'retired'):
                db.add(Role(id=name, organization_id='org', name=name, system_name=name))
                db.add(User(id=name, username=name, email=name+'@example.test', display_name=name, active=True))
                db.add(OrganizationMembership(organization_id='org', user_id=name, role_id=name, active=True))
            db.commit()
            context = SimpleNamespace(info={'organization_id': 'org'})
            rows = db.execute(active_members(context)).all()
            assert {user.id for user, _ in rows} == ({'owner', 'rep'} if active_org else set())
    finally:
        engine.dispose()
