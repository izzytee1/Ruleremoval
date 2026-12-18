from datetime import datetime, timezone
import asyncio
import pytest
from fastapi import HTTPException

from forge_backend.api.dependencies import current_user
from forge_backend.api.router import lead_state
from forge_backend.core.config import settings
from forge_backend.core.crypto import encrypt_lead_pii
from forge_backend.models import Lead, User


class ScalarDb:
    def __init__(self, value=None):
        self.value = value
    async def scalar(self, _query):
        return self.value
    async def get(self, _model, _key):
        return None


def run(coro):
    return asyncio.run(coro)


def test_missing_credentials_do_not_implicitly_become_owner(monkeypatch):
    owner = User(id="owner", username="owner", email="owner@example.com", display_name="owner", role="owner", active=True)
    with pytest.raises(HTTPException) as exc:
        run(current_user(None, ScalarDb(owner)))
    assert exc.value.status_code == 401




def test_routine_lead_state_never_decrypts_sensitive_fields():
    lead = Lead(
        id="lead-1", external_id="L-1", company_name="Acme LLC", status="new", sheet_name="Main",
        date_of_birth=encrypt_lead_pii("1984-03-14"), ssn=encrypt_lead_pii("078-05-1120"),
        ein=encrypt_lead_pii("11-2234419"), bank_account=encrypt_lead_pii("4482014419"),
        routing_number=encrypt_lead_pii("021000021"), updated_at=datetime.now(timezone.utc),
    )
    state = lead_state(lead)
    assert state["sensitive_available"] is True
    assert {state[key] for key in ("dob", "ssn", "ein", "bank_account", "routing_number")} == {""}
    serialized = repr(state)
    for secret in ("1984-03-14", "078-05-1120", "11-2234419", "4482014419", "021000021"):
        assert secret not in serialized
