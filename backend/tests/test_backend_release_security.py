import pytest
from pydantic import ValidationError
from forge_backend.core.config import Settings


def test_production_rejects_insecure_session_cookie():
    config = dict(_env_file=None, env='production', auth_backend='crm', storage_backend='local',
                  database_url='postgresql+asyncpg://test:test@localhost/test',
                  secret_key='test-only-secret-' + 'x' * 32)
    with pytest.raises(ValidationError, match='Production requires secure session cookies'):
        Settings(**config, session_cookie_secure=False)
    assert Settings(**config, session_cookie_secure=True).session_cookie_secure
