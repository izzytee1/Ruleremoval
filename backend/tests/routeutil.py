"""Version-agnostic FastAPI route introspection.

FastAPI flattened included routers into ``app.routes`` up to 0.11x. From 0.14x
an ``include_router`` call installs a single wrapper route that keeps the
original router nested, so a flat scan of ``app.routes`` finds only the routes
declared directly on the application. Every route-matrix and contract test walks
the tree through this helper instead, so the suite reports the real surface on
both layouts.
"""

from fastapi.routing import APIRoute


def iter_api_routes(router, _seen=None):
    seen = set() if _seen is None else _seen
    if id(router) in seen:
        return
    seen.add(id(router))
    for route in getattr(router, "routes", []):
        if isinstance(route, APIRoute):
            yield route
        nested = getattr(route, "original_router", None) or getattr(route, "app", None)
        if nested is not None and hasattr(nested, "routes"):
            yield from iter_api_routes(nested, seen)


def api_v1_routes(app):
    return [route for route in iter_api_routes(app) if route.path.startswith("/api/v1")]


def method_paths(app, prefix="/api/v1"):
    return {
        (method, route.path)
        for route in iter_api_routes(app)
        if route.path.startswith(prefix)
        for method in route.methods
    }
