import ast
from pathlib import Path

from fastapi.testclient import TestClient

from forge_backend.main import app
from routeutil import api_v1_routes

ROOT = Path(__file__).resolve().parents[2]


def test_openapi_builds_and_every_api_route_is_documented_once():
    schema = app.openapi()
    assert schema['info']['title'] == 'Forge CRM Backend'
    seen = set()
    for route in api_v1_routes(app):
        for method in route.methods:
            key=(method.lower(),route.path)
            assert key not in seen
            seen.add(key)
            if route.include_in_schema:
                assert route.path in schema['paths']
                assert method.lower() in schema['paths'][route.path]
            else:
                assert key in {("get", "/api/v1/auth/account-settings"), ("get", "/api/v1/auth/account-settings.js")}, key
    assert len(seen) >= 75


def test_health_security_headers_docs_and_unsupported_content_type():
    with TestClient(app) as client:
        health=client.get('/health')
        assert health.status_code==200
        assert health.headers['x-content-type-options']=='nosniff'
        assert health.headers['x-frame-options']=='SAMEORIGIN'
        assert health.headers['referrer-policy']=='no-referrer'
        assert client.get('/docs').status_code==200
        bad=client.post('/api/v1/profile', content='x', headers={'Content-Type':'text/plain'})
        assert bad.status_code==415


BUILD_DIRS={'bin','obj','build','dist','__pycache__','.pytest_cache'}


def checked_in_files():
    for path in ROOT.rglob('*'):
        rel=path.relative_to(ROOT)
        if BUILD_DIRS.intersection(rel.parts):
            continue
        yield path, rel


def test_no_duplicate_source_copy_is_left_behind_and_build_output_is_ignored():
    """`pip install .` leaves backend/build/lib, a full stale duplicate of the package.

    A compiler's own bin/obj is normal in a working tree, so this asserts they are
    ignored rather than absent; only the duplicated Python package is a defect.
    """
    for leftover in ('backend/build', 'backend/dist'):
        assert not (ROOT/leftover).exists(), leftover
    # `pip install -e` (what CI and local dev both use) leaves its own
    # gitignored metadata dir next to the source -- expected, not a defect.
    # Anything else named *.egg-info would mean a stray/duplicate install.
    egg_info = [p.relative_to(ROOT) for p in ROOT.rglob('*.egg-info')]
    assert egg_info in ([], [Path('backend/src/forge_crm_backend.egg-info')]), egg_info
    modules=[p.relative_to(ROOT) for p in ROOT.joinpath('backend').rglob('main.py') if not BUILD_DIRS.intersection(p.relative_to(ROOT).parts)]
    assert modules==[Path('backend/src/forge_backend/main.py')], modules
    ignored=(ROOT/'.gitignore').read_text(encoding='utf-8')
    for pattern in ('**/build/','**/dist/','**/*.egg-info/','**/bin/','**/obj/','**/__pycache__/'):
        assert pattern in ignored, pattern


def test_source_tree_is_headless_clean_and_has_no_runtime_artifacts():
    prohibited_ext={'.html','.css','.svg','.png','.jpg','.jpeg','.webp','.ico','.gif'}
    prohibited_dirs={'node_modules','.build-venv','.pyinstaller'}
    for path, rel in checked_in_files():
        if rel.parts[0] != "backend":
            continue
        assert not prohibited_dirs.intersection(rel.parts), rel
        if path.is_file():
            assert path.suffix.lower() not in prohibited_ext, rel
    source='\n'.join(p.read_text(encoding='utf-8',errors='ignore') for p, rel in checked_in_files() if rel.parts[0] == 'backend' and p.is_file() and p.suffix.lower() in {'.py','.cs','.md','.toml','.yaml','.yml','.sql','.cmd','.ps1','.example'})
    lowered=source.lower()
    assert ('qik' + 'reach') not in lowered
    assert ('qik ' + 'reach') not in lowered


def test_all_python_functions_parse_and_no_duplicate_top_level_function_names_per_module():
    for path in ROOT.joinpath('backend').rglob('*.py'):
        if BUILD_DIRS.intersection(path.relative_to(ROOT).parts):
            continue
        tree=ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        names=[]
        for node in tree.body:
            if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):
                names.append(node.name)
        assert len(names)==len(set(names)), path


def test_phone_engine_source_has_expected_headless_contracts_only():
    root=ROOT/'phone-engine'
    cs='\n'.join(p.read_text(encoding='utf-8') for p in root.rglob('*.cs') if not BUILD_DIRS.intersection(p.relative_to(root).parts))
    bridge=(root/'src/PhoneEngine/Services/BridgeServer.cs').read_text(encoding='utf-8')
    # Path routing lives in the command router shared by the local HTTP
    # bridge and the outbound relay (RelayClient), not in BridgeServer itself.
    command_router=(root/'src/PhoneEngine/Services/BridgeCommandRouter.cs').read_text(encoding='utf-8')
    program=(root/'src/PhoneEngine/Program.cs').read_text(encoding='utf-8')
    for endpoint in ('/health','/devices','/refresh-devices','/messages','/refresh-inbox','/contacts','/refresh-contacts','/calls','/refresh-calls','/send-sms','/call','/hangup','/hold'):
        assert endpoint in command_router
    for feature in ('HfpDialerClient','MapSessionClient','PbapDataClient','MessageHistoryStore','BluetoothDiagnosticService','BridgeServer','RelayClient'):
        assert feature in cs or feature in program
    assert 'X-Phone-Engine-Token' in bridge
    assert 'FixedTimeEquals' in bridge
    assert not any(p.suffix.lower() in {'.html','.css','.svg','.png','.jpg','.jpeg','.webp','.ico'} for p in root.rglob('*') if p.is_file() and not BUILD_DIRS.intersection(p.relative_to(root).parts))


def test_migrations_are_ordered_unique_and_nonempty():
    migrations=sorted((ROOT/'supabase/migrations').glob('*.sql'))
    names=[p.name for p in migrations]
    assert names==sorted(names) and len(names)==len(set(names)) and len(names)>=10
    for p in migrations:
        text=p.read_text(encoding='utf-8').strip()
        assert text and p.name[:14].isdigit()
