"""Focused policy tests without providers or external databases."""
import asyncio
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from forge_backend.api.dependencies import identity_user
from forge_backend.main import app, running_campaign_query
from forge_backend.models import Mailbox, User, Organization, Role, OrganizationMembership
from forge_backend.services.mailbox_access import mailbox_scope
from routeutil import method_paths


def test_mailbox_domain_scope_is_identical_for_owner_and_rep():
    engine = create_engine('sqlite:///:memory:')
    try:
        for model in (User, Organization, Role, OrganizationMembership, Mailbox):
            model.__table__.create(engine)
        with Session(engine) as db:
            db.add(Organization(id="org", name="Work", slug="work"))
            for role in ("owner", "rep"):
                db.add(Role(id=role, organization_id="org", name=role, system_name=role))
                db.add(User(id=role, username=role, email=role+"@example.test", display_name=role))
            db.flush()
            for role in ("owner", "rep"):
                db.add(OrganizationMembership(organization_id="org", user_id=role, role_id=role, personal_email_allowed=False))
            db.flush()
            for key, connector, address in (
                ('company', 'rep', 'Name@ScottdaleInvestments.COM'),
                ('private-rep', 'rep', 'rep@example.test'),
                ('private-owner', 'owner', 'owner@example.test'),
                ('lookalike', 'other', 'name@scottdaleinvestments.com.example.test'),
                ('subdomain', 'other', 'name@sub.scottdaleinvestments.com'),
                ('malformed', 'other', 'name@extra@scottdaleinvestments.com'),
            ):
                db.add(Mailbox(id=key, owner_user_id=connector, email_address=address, display_name=key))
            db.commit()
            for role in ('owner','rep'):
                user = SimpleNamespace(id=role, role=role, _forge_organization_id="org")
                assert set(db.scalars(select(Mailbox.id).where(mailbox_scope(user)))) == {"company"}
                membership = db.scalar(select(OrganizationMembership).where(OrganizationMembership.user_id == role))
                membership.personal_email_allowed = True
                db.flush()
                assert set(db.scalars(select(Mailbox.id).where(mailbox_scope(user)))) == {"company", f"private-{role}"}
                user._forge_work_actor_id = "owner"
                assert set(db.scalars(select(Mailbox.id).where(mailbox_scope(user)))) == {"company"}
    finally:
        engine.dispose()


def test_anonymous_identity_is_denied_without_database_lookup(monkeypatch):
    from forge_backend.core.config import settings
    monkeypatch.setattr(settings, 'auth_backend', 'crm')
    with pytest.raises(HTTPException) as error:
        asyncio.run(identity_user(authorization=None, db=None, session_cookie=None))
    assert error.value.status_code == 401
    assert 'temporary_local_unlock' not in type(settings).model_fields
    assert 'allow_dev_no_auth' not in type(settings).model_fields


def test_removed_control_and_grant_routes_and_scheduler():
    paths = method_paths(app)
    assert not any('/mailboxes/' in p and '/grants' in p for _, p in paths)
    assert ('PUT', '/api/v1/command/reps/{user_id}/controls') not in paths
    assert 'rep_sending_controls' not in str(running_campaign_query())
