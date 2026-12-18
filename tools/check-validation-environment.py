"""Validate a disposable PostgreSQL gate without leaking credentials.

This is intentionally a preflight checker: it never falls back to SQLite and
never connects when the URL is unsafe or missing. It is used by the PostgreSQL
regression tests and can be run with ``--postgres-only --require-migrations``.
"""
from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
problems: list[str] = []


def _safe_url(value: str | None, key: str) -> str | None:
    if not value:
        problems.append(f"{key} is not set")
        return None
    try:
        parsed = urlparse(value)
        port = parsed.port
    except ValueError:
        problems.append(f"{key} has an invalid port")
        return None
    if parsed.scheme not in {"postgresql", "postgres"} or not parsed.hostname:
        problems.append(f"{key} must be a PostgreSQL URL")
        return None
    host = parsed.hostname.lower()
    db = parsed.path.lstrip("/").lower()
    query = parse_qs(parsed.query, keep_blank_values=True)
    if host not in {"127.0.0.1", "localhost", "::1"} or db in {"", "production", "prod"}:
        problems.append(f"{key} must target a local disposable database")
        return None
    if any(name in query for name in {"host", "hostname", "server", "target"}):
        problems.append(f"{key} contains an unsafe host override")
        return None
    if port is not None and not (1 <= port <= 65535):
        problems.append(f"{key} has an invalid port")
        return None
    return value


async def check_postgres(require_migrations: bool = False) -> None:
    problems.clear()
    urls = [_safe_url(os.getenv("IPHONELINK_TEST_POSTGRES_URL"), "IPHONELINK_TEST_POSTGRES_URL"),
            _safe_url(os.getenv("IPHONELINK_ROUTE_POSTGRES_URL"), "IPHONELINK_ROUTE_POSTGRES_URL")]
    if any(url is None for url in urls):
        return
    try:
        import asyncpg
    except ImportError:
        problems.append("asyncpg is not installed")
        return
    for connection_index, url in enumerate(urls):
        conn = None
        try:
            conn = await asyncpg.connect(url)
            row = await conn.fetchrow("SELECT current_database() AS db, current_setting('server_version_num')::int AS server_version, rolsuper, rolcreatedb, rolcreaterole FROM pg_roles WHERE rolname = current_user")
            if not row:
                problems.append("current database role could not be inspected")
                continue
            if row["db"] != "forge_test":
                problems.append("database does not match forge_test")
            if row["server_version"] < 160000:
                problems.append("PostgreSQL 16 or newer is required")
            if not row["rolcreatedb"]:
                problems.append("test role must have CREATEDB")
            if not row["rolcreaterole"]:
                problems.append("test role must have CREATEROLE")
            if require_migrations and connection_index == 0:
                rows = await conn.fetch("SELECT version FROM supabase_migrations.schema_migrations")
                expected = {p.stem.split("_", 1)[0] for p in (ROOT / "supabase/migrations").glob("*.sql")}
                actual = {str(row["version"]) for row in rows}
                missing = expected - actual
                if missing:
                    problems.append(f"missing migrations: {', '.join(sorted(missing))}")
                probes = [
                    "SELECT current_database() = 'forge_test'",
                    "SELECT current_setting('server_version_num')::int >= 160000",
                    "SELECT NOT rolsuper FROM pg_roles WHERE rolname = current_user",
                    "SELECT rolcreatedb FROM pg_roles WHERE rolname = current_user",
                    "SELECT rolcreaterole FROM pg_roles WHERE rolname = current_user",
                    "SELECT has_schema_privilege(current_user, 'public', 'USAGE')",
                    "SELECT has_schema_privilege(current_user, 'public', 'CREATE')",
                    "SELECT has_table_privilege(current_user, 'supabase_migrations.schema_migrations', 'SELECT')",
                    "SELECT to_regclass('supabase_migrations.schema_migrations') IS NOT NULL",
                    "SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'public')",
                    "SELECT current_user IS NOT NULL",
                    "SELECT count(*) = 0 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE c.relrowsecurity AND NOT c.relforcerowsecurity AND n.nspname='public'",
                ]
                probe_results = [await conn.fetchval(query) for query in probes]
                forced = probe_results[-1]
                if not forced:
                    problems.append("one or more public tables do not have forced RLS")
        except Exception as exc:  # sanitized: URL/credentials are never included
            problems.append(f"{type(exc).__name__}: database connection failed")
        finally:
            if conn is not None:
                await conn.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--postgres-only", action="store_true")
    parser.add_argument("--require-migrations", action="store_true")
    args = parser.parse_args()
    asyncio.run(check_postgres(args.require_migrations))
    for problem in problems:
        print(problem)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
