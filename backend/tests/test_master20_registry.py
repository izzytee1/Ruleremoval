"""Check the source-derived feature inventory without claiming coverage."""
import ast
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("feature_registry", ROOT / "tools/build-feature-registry.py")
assert SPEC is not None and SPEC.loader is not None
registry = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(registry)


def test_registry_records_active_routes_and_direct_permissions():
    result = registry.build_registry(ROOT)
    routes = {(row["method"], row["path"]): row for row in result["routes"]}
    create = routes["POST", "/api/v1/leads"]
    assert create["handler"] == "create_manual_lead"
    assert "Depends(current_user)" in create["declared_dependencies"]
    assert "require_permission" not in create["declared_dependencies"]
    # The inventory lists direct known rule calls only; creation delegates to
    # persist_manual_leads, which must retain the registry create-only guard.
    source = ROOT / "backend/src/forge_backend/api/router.py"
    tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
    functions = {node.name: node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    create_calls = [node for node in ast.walk(functions["create_manual_lead"]) if isinstance(node, ast.Call)]
    assert any(isinstance(call.func, ast.Name) and call.func.id == "persist_manual_leads" for call in create_calls)
    persist_calls = [node for node in ast.walk(functions["persist_manual_leads"]) if isinstance(node, ast.Call)]
    assert any(isinstance(call.func, ast.Name) and call.func.id == "upsert_lead_registry"
               and any(keyword.arg == "create_only" and isinstance(keyword.value, ast.Constant)
                       and keyword.value.value is True for keyword in call.keywords)
               for call in persist_calls)
    assert ("PUT", "/api/v1/command/reps/{user_id}/controls") not in routes
    assert not any(row["name"] == "check_send_allowed" for row in result["rule_definitions"])
    assert all(row["review_status"] == "unverified_by_inventory" for row in result["routes"])
    assert any(row["source"].endswith("Settings.tsx") for row in result["frontend_api_call_sites"])
    assert any(name.endswith("test_master20_lead_creation.py") for name in result["test_files"])


def test_removed_admin_dependency_has_no_active_imports_or_calls():
    import ast

    for base in (ROOT / "backend/src", ROOT / "backend/tests"):
        for path in base.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    assert all(alias.name != "admin_or_owner" for alias in node.names), str(path)
                elif isinstance(node, ast.Name):
                    assert node.id != "admin_or_owner", str(path)
                elif isinstance(node, ast.Attribute):
                    assert node.attr != "admin_or_owner", str(path)
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    assert node.name != "admin_or_owner", str(path)
