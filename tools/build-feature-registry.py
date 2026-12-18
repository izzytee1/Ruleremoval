"""Build a source-derived route and feature inventory for release review."""
from __future__ import annotations

import ast
import json
from pathlib import Path


def _router_prefix(tree: ast.Module) -> str:
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name) and node.value.func.id == "APIRouter":
            for keyword in node.value.keywords:
                if keyword.arg == "prefix" and isinstance(keyword.value, ast.Constant):
                    return str(keyword.value.value).rstrip("/")
    return "/api/v1"


def _routes(source: Path) -> list[dict]:
    tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
    prefix = _router_prefix(tree)
    rows = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            if not isinstance(dec, ast.Call) or not isinstance(dec.func, ast.Attribute):
                continue
            if dec.func.attr not in {"get", "post", "put", "patch", "delete"} or not dec.args:
                continue
            path = dec.args[0].value if isinstance(dec.args[0], ast.Constant) else "<dynamic>"
            full_path = f"{prefix}/{str(path).lstrip('/')}".replace("//", "/")
            rendered = ast.unparse(dec).replace('"', "'")
            parameter_dependencies = " ".join(
                ast.unparse(default).replace('"', "'")
                for default in [*node.args.defaults, *node.args.kw_defaults]
                if default is not None and "Depends(" in ast.unparse(default)
            )
            deps = rendered.split("dependencies=", 1)[-1] if "dependencies=" in rendered else ""
            deps = f"{deps} {parameter_dependencies}".strip()
            body_names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
            rows.append({"method": dec.func.attr.upper(), "path": full_path, "handler": node.name,
                         "declared_dependencies": deps, "direct_rule_calls": sorted(body_names & {"require_active_member", "owner_only", "require_mailbox_connection_allowed", "require_browsable_sheet"}),
                         "review_status": "unverified_by_inventory"})
    return sorted(rows, key=lambda row: (row["path"], row["method"]))


def build_registry(root: Path) -> dict:
    root = root.resolve()
    if not (root / "backend").is_dir():
        raise FileNotFoundError(f"release root must contain backend: {root}")
    src = root / "backend/src/forge_backend/api"
    routes = []
    for path in sorted(src.glob("*.py")):
        routes.extend(_routes(path))
    tests = [str(p.relative_to(root)).replace("\\", "/") for p in (root / "backend/tests").rglob("test_*.py")]
    rule_source = root / "backend/src/forge_backend/services/sending_policy.py"
    rule_tree = ast.parse(rule_source.read_text(encoding="utf-8"), filename=str(rule_source))
    rules = [{"name": n.name, "source": str(rule_source.relative_to(root)).replace("\\", "/")}
             for n in rule_tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    frontend_root = root / "frontend"
    sites = [{"source": str(p.relative_to(root)).replace("\\", "/")} for p in frontend_root.rglob("*.tsx")] if frontend_root.exists() else []
    return {"routes": routes, "test_files": sorted(tests), "rule_definitions": rules,
            
            "frontend_api_call_sites": sites}


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = build_registry(args.root)
    payload = json.dumps(result, indent=2) + "\n"
    if args.output:
        args.output.write_text(payload, encoding="utf-8")
    else:
        print(payload, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
