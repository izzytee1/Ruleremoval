import ast
from pathlib import Path

from fastapi.testclient import TestClient

from forge_backend.main import app
from routeutil import api_v1_routes, iter_api_routes, method_paths

ROOT = Path(__file__).resolve().parents[2]


def test_health_is_headless():
    client = TestClient(app)
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["service"] == "forge-crm-backend"
    assert client.get("/").status_code == 404
    assert client.get("/assets/anything.css").status_code == 404


def test_phone_bridge_routes_exist_and_require_identity():
    expected = {
        ("GET", "/api/v1/phone/health"),
        ("GET", "/api/v1/phone/devices"),
        ("POST", "/api/v1/phone/devices/refresh"),
        ("GET", "/api/v1/phone/messages"),
        ("POST", "/api/v1/phone/messages/refresh"),
        ("GET", "/api/v1/phone/contacts"),
        ("POST", "/api/v1/phone/contacts/refresh"),
        ("GET", "/api/v1/phone/calls"),
        ("POST", "/api/v1/phone/calls/refresh"),
    }
    assert expected.issubset(method_paths(app))


def test_removed_extraction_engine_is_absent():
    source = "\n".join(path.read_text(encoding="utf-8") for path in ROOT.joinpath("backend/src").rglob("*.py"))
    lowered = source.lower()
    assert "offline_" + "scan" not in lowered
    assert ("py" + "tesseract") not in lowered
    assert ("pymu" + "pdf") not in lowered


def test_no_frontend_visual_assets_are_packaged():
    prohibited = {".html", ".css", ".svg", ".png", ".jpg", ".jpeg", ".webp", ".ico"}
    bad = [path for path in (ROOT / "backend/src").rglob("*") if path.is_file() and path.suffix.lower() in prohibited]
    assert bad == []




def test_team_chat_has_no_server_persistence_surface():
    routes = method_paths(app)
    assert not any("/team/" in path or path.endswith("/live-team") or path.endswith("/team-chat") for _method, path in routes)
    source = "\n".join(path.read_text(encoding="utf-8") for path in ROOT.joinpath("backend/src").rglob("*.py"))
    for name in ("TeamAttachment", "TeamConversation", "TeamMessage", "get_team_object_storage"):
        assert name not in source


def test_route_tree_walk_finds_the_whole_api_surface():
    # Guards the FastAPI-version-dependent nesting the helper normalizes.
    routes = api_v1_routes(app)
    assert len(routes) >= 75
    assert {route.path for route in routes if route.include_in_schema} <= set(app.openapi()["paths"])
    assert any(route.path == "/health" for route in iter_api_routes(app))


def test_python_sources_parse():
    for path in ROOT.joinpath("backend").rglob("*.py"):
        ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _dependency_names(route):
    names = set()
    def walk(node):
        for dependency in node.dependencies:
            name = getattr(dependency.call, "__name__", "")
            if name:
                names.add(name)
            walk(dependency)
    walk(route.dependant)
    return names


def test_api_routes_are_unique_and_identity_scoped():
    identity = {"identity_user", "current_user", "owner_only"}
    public = {
        ("GET", "/api/v1/email/tracking/{token}.gif"),
        ("POST", "/api/v1/auth/login"),  # you can't require a login to log in
        ("POST", "/api/v1/auth/bridge/start"),  # starts a challenge; no provider access
        ("POST", "/api/v1/auth/bridge/poll"),  # requires challenge secret and approval
        ("POST", "/api/v1/auth/logout"),  # clears a stale cookie even if it is invalid
        ("GET", "/api/v1/auth/account-settings"),
        ("GET", "/api/v1/auth/account-settings.js"),
    }
    seen = set()
    for route in api_v1_routes(app):
        for method in route.methods:
            key = (method, route.path)
            assert key not in seen, key
            seen.add(key)
            if key not in public:
                assert _dependency_names(route).intersection(identity), key


def test_raw_phone_mutation_routes_are_not_exposed():
    routes = method_paths(app)
    assert ("POST", "/api/v1/phone/sms") not in routes
    assert ("POST", "/api/v1/phone/calls") not in routes
    assert ("POST", "/api/v1/phone/hangup") not in routes
    assert ("POST", "/api/v1/communications/sms") in routes
    assert ("POST", "/api/v1/communications/calls/start") in routes
