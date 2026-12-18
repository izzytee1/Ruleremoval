"""Bridge credentials and disconnected routing must fail closed."""
import asyncio

import pytest
from fastapi import HTTPException

from forge_backend.services.bridge_pairing import relay_credential
from forge_backend.services.phone_engine import PhoneEngineError, phone_request
from forge_backend.services.wa_engine import WaEngineError, wa_request


@pytest.mark.parametrize("kind", ["phone", "wa"])
def test_unscoped_bearer_is_not_a_bridge_credential(kind):
    with pytest.raises(HTTPException) as rejected:
        relay_credential("Bearer unscoped", kind, "test-org")
    assert rejected.value.status_code == 401


@pytest.mark.parametrize("bridge_request,error", [(phone_request, PhoneEngineError), (wa_request, WaEngineError)])
def test_no_unauthenticated_house_or_direct_fallback(bridge_request, error):
    with pytest.raises(error):
        asyncio.run(bridge_request("GET", "/health"))
