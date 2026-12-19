"""Exercise production registry code using isolated ORM records (no provider)."""
import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import ValidationError

from forge_backend.api.router import LeadStatusIn
from forge_backend.models import Lead
from forge_backend.services.lead_identity import upsert_lead_registry


def sync(record, existing=None):
    db = Mock()
    db.scalar = AsyncMock(return_value=existing)
    db.flush = AsyncMock()
    db.execute = AsyncMock()
    result = asyncio.run(upsert_lead_registry(db, [record], "test-rep"))
    return result[0], db


@pytest.mark.parametrize("status", ["new", "attempted", "engaging", "contract", "closed", "ignore"])
@pytest.mark.parametrize("snapshot_status", [None, "", "invalid", "new", "attempted"])
def test_registry_keeps_existing_status(status, snapshot_status):
    lead = Lead(external_id="L-1", status=status, attempted=True,
                unsubscribed=True, do_not_engage=True, revision=7)
    record = {"external_id": "L-1", "attempted": False, "unsubscribed": False,
              "do_not_engage": False}
    if snapshot_status is not None:
        record["status"] = snapshot_status
    row, db = sync(record, lead)
    assert row.status == status
    assert row.attempted and row.unsubscribed and row.do_not_engage
    assert row.revision == 8
    db.execute.assert_awaited_once()


def test_partial_import_preserves_omitted_fields():
    due = datetime(2026, 11, 27, 12, tzinfo=timezone.utc)
    row = Lead(external_id="L-1", status="contract", company_name="Acme",
               contact_name="Jane", owner_user_id="rep", notes="Existing note",
               followup_at=due, bank_account="encrypted", approval_text="50000",
               revenue_text="400000", statements_json=[{"month": "October"}],
               favorite=True, imported=True, sheet_name="Assigned", revision=3)
    updated, _ = sync({"external_id": "L-1", "company": "New name"}, row)
    assert updated.company_name == "New name"
    assert updated.contact_name == "Jane" and updated.owner_user_id == "rep"
    assert updated.notes == "Existing note" and updated.followup_at == due
    assert updated.bank_account == "encrypted" and updated.revenue_text == "400000"
    assert updated.approval_text == "50000" and updated.statements_json == [{"month": "October"}]
    assert updated.favorite and updated.imported and updated.sheet_name == "Assigned"
    assert updated.revision == 4


def test_incoming_ignore_remains_fail_closed():
    row, db = sync({"external_id": "L-1", "status": "Ignore"},
                   Lead(external_id="L-1", status="contract", revision=1))
    assert row.status == "ignore" and row.do_not_engage
    db.execute.assert_awaited_once()


@pytest.mark.parametrize("value, expected", [(None, "new"), ("invalid", "new"),
                                               ("Engaged", "engaging"), ("Closed", "closed")])
def test_new_import_uses_existing_status_rules(value, expected):
    row, _ = sync({"external_id": "L-1", "status": value})
    assert row.status == expected


@pytest.mark.parametrize("value", ["", "unknown", "typo"])
def test_manual_status_rejects_unknown_values(value):
    with pytest.raises(ValidationError):
        LeadStatusIn(status=value)


@pytest.mark.parametrize("value, expected", [("Engaged", "engaging"), ("clear", "new"),
                                               ("Do Not Engage", "ignore"), ("Contract", "contract")])
def test_manual_status_preserves_supported_aliases(value, expected):
    assert LeadStatusIn(status=value).status == expected


def test_replace_note_uses_lock_and_updates_revision():
    from forge_backend.api.ui_router import LeadNoteIn, replace_lead_note
    from forge_backend.models import User
    from sqlalchemy.dialects import postgresql

    lead = Lead(external_id="L-1", owner_user_id="rep", notes="Before", revision=7)
    db = Mock()
    db.scalar = AsyncMock(return_value=lead)
    db.commit = AsyncMock()
    user = User(id="rep", role="rep")
    user._forge_organization_id = "org-1"
    asyncio.run(replace_lead_note("L-1", LeadNoteIn(note="After"), user, db))
    statement = db.scalar.await_args_list[0].args[0]
    assert "FOR UPDATE" in str(statement.compile(dialect=postgresql.dialect()))
    assert lead.notes == "After" and lead.revision == 8
    db.add.assert_called_once()
    db.commit.assert_awaited_once()
    # Saving identical content must not create a new revision or activity.
    asyncio.run(replace_lead_note("L-1", LeadNoteIn(note="After"), user, db))
    assert lead.revision == 8
    db.add.assert_called_once()
    db.commit.assert_awaited_once()


def test_replace_note_denies_another_reps_lead():
    from fastapi import HTTPException
    from forge_backend.api.ui_router import LeadNoteIn, replace_lead_note
    from forge_backend.models import User

    # Retained Rule 8: visibility is enforced in SQL via lead_scope(user), returning None for hidden leads.
    db = Mock()
    db.scalar = AsyncMock(return_value=None)
    db.commit = AsyncMock()
    user = User(id="rep", role="rep")
    user._forge_organization_id = "org-1"
    with pytest.raises(HTTPException) as error:
        asyncio.run(replace_lead_note("L-1", LeadNoteIn(note="Unauthorized"), user, db))
    assert error.value.status_code == 404
    db.add.assert_not_called()
    db.commit.assert_not_awaited()
