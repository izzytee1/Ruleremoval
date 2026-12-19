"""Independent qualification expectations; failures are retained, not xfailed."""
import json
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from forge_backend.main import app
from forge_backend.core.request_security import _hits
from forge_backend.core.config import Settings
from forge_backend.services.mailbox_access import is_company_mailbox

ROOT = Path(__file__).resolve().parents[1]

@pytest.mark.parametrize('address,expected', [
 ('rep@scottdaleinvestments.com', True),
 ('rep@scottdaleinvestments.com.evil.example', False),
 ('rep@sub.scottdaleinvestments.com', False),
 ('rep@@scottdaleinvestments.com', False),
 ('REP@SCOTTDALEINVESTMENTS.COM', True),
])
def test_company_domain_boundary(address, expected):
    assert is_company_mailbox(address) is expected

def test_removal_target_70_no_global_request_quota():
    _hits.clear()
    # No lifespan, database, or providers needed for the public health route.
    client = TestClient(app)
    statuses = [client.get('/health').status_code for _ in range(121)]
    _hits.clear()
    assert statuses == [200] * 121, 'Request 121 must not be denied by removed global quota'

def test_removal_target_73_upload_limit_is_configurable_above_48_mib():
    # Resource protection can remain, but an immutable legacy ceiling is a rule discrepancy.
    config = Settings(database_url='postgresql+asyncpg://postgres@127.0.0.1/forge_test',
                      secret_key='synthetic-qualification-' + 'x'*32,
                      max_upload_bytes=49*1024*1024, _env_file=None)
    assert config.max_upload_bytes == 49*1024*1024

def test_openapi_has_unique_operation_ids_and_resolvable_schemas():
    spec = app.openapi()
    ids = []
    def walk(obj):
        if isinstance(obj, dict):
            if '$ref' in obj:
                ref = obj['$ref']
                assert ref.startswith('#/')
                target = spec
                for key in ref[2:].split('/'):
                    target = target[key.replace('~1', '/').replace('~0', '~')]
            for value in obj.values(): walk(value)
        elif isinstance(obj, list):
            for value in obj: walk(value)
    walk(spec)
    for path in spec['paths'].values():
        for method, operation in path.items():
            if method in {'get','post','put','patch','delete','options','head','trace'}:
                ids.append(operation['operationId'])
    assert len(ids) == len(set(ids))

def test_documented_swagger_ui_can_execute_its_bootstrap():
    _hits.clear()
    response = TestClient(app).get('/docs')
    assert response.status_code == 200
    assert 'SwaggerUIBundle' in response.text
    # FastAPI's stock page uses an inline bootstrap; CSP must provide a nonce,
    # a matching hash, or another supported way to execute that exact script.
    script_policy = next(v.strip() for v in response.headers['content-security-policy'].split(';') if v.strip().startswith('script-src '))
    assert any(value in script_policy for value in ("'unsafe-inline'", "'nonce-", "'sha256-", "'sha384-", "'sha512-")), script_policy
