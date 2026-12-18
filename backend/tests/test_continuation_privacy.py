"""Synthetic route guards; no network or database service."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from forge_backend.api import cascade_router, lead_scoring_router
from forge_backend.services import lead_access


@pytest.mark.parametrize('module', [cascade_router, lead_scoring_router])
@pytest.mark.parametrize('exists', [False, True])
def test_hidden_and_unknown_leads_are_indistinguishable(monkeypatch, module, exists):
    db = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(id='hidden') if exists else None))
    monkeypatch.setattr(lead_access, 'lead_accessible', AsyncMock(return_value=False))
    with pytest.raises(HTTPException) as error:
        asyncio.run(module.require_visible_lead_id(db, SimpleNamespace(id='rep'), 'hidden'))
    assert (error.value.status_code, error.value.detail) == (404, 'Lead not found')
