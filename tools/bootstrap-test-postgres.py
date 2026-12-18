"""Apply the source migration chain to a disposable local forge_test database."""
from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "supabase" / "migrations"


def _test_url() -> str:
    value = os.environ.get("IPHONELINK_TEST_POSTGRES_URL", "")
    try:
        parsed = urlparse(value)
        port = parsed.port
    except ValueError as exc:
        raise SystemExit("Migration bootstrap requires a disposable loopback PostgreSQL URL") from exc
    query = parse_qs(parsed.query, keep_blank_values=True)
    if (parsed.scheme not in {"postgres", "postgresql"}
            or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
            or parsed.path.strip("/") != "forge_test"
            or parsed.fragment
            or any(key in query for key in {"host", "hostname", "server", "target"})
            or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value)
            or (port is not None and not 1 <= port <= 65535)):
        raise SystemExit("Migration bootstrap requires a disposable loopback PostgreSQL URL for forge_test")
    return value


def migration_body(path: Path) -> str:
    """Let the runner commit the SQL and its ledger row in one transaction."""
    sql = path.read_text(encoding="utf-8")
    wrapper = re.fullmatch(
        r"((?:(?:\s+)|(?:--[^\n]*(?:\n|$)))*)BEGIN\s*;(.*)\bCOMMIT\s*;(\s*)",
        sql, flags=re.IGNORECASE | re.DOTALL,
    )
    if wrapper:
        sql = "".join(wrapper.groups())
    if re.search(r"^\s*(?:BEGIN|COMMIT|ROLLBACK)\s*;", sql, re.MULTILINE | re.IGNORECASE):
        raise ValueError(f"Unsupported transaction boundary in {path.name}")
    return sql


async def main() -> None:
    url = _test_url()
    try:
        import asyncpg
    except ImportError as exc:
        raise SystemExit("asyncpg is required; install the locked test dependencies") from exc
    conn = await asyncpg.connect(url)
    try:
        identity = await conn.fetchrow(
            "SELECT current_database() AS db, current_setting('server_version_num')::int AS version"
        )
        if identity["db"] != "forge_test" or identity["version"] < 160000:
            raise SystemExit("Only a local PostgreSQL 16+ forge_test database may be initialized")
        # Plain PostgreSQL has no Supabase Storage metadata. These tables are
        # only a disposable database fixture, never a live storage service.
        await conn.execute("""CREATE SCHEMA IF NOT EXISTS supabase_migrations;
            CREATE SCHEMA IF NOT EXISTS storage;
            CREATE TABLE IF NOT EXISTS storage.buckets (
                id text PRIMARY KEY, name text NOT NULL UNIQUE,
                public boolean DEFAULT false, file_size_limit bigint,
                allowed_mime_types text[]
            );
            CREATE TABLE IF NOT EXISTS storage.objects (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                bucket_id text NOT NULL REFERENCES storage.buckets(id),
                name text NOT NULL, UNIQUE (bucket_id, name)
            );
            ALTER TABLE storage.buckets ENABLE ROW LEVEL SECURITY;
            ALTER TABLE storage.objects ENABLE ROW LEVEL SECURITY;
        """)
        await conn.execute("""CREATE TABLE IF NOT EXISTS supabase_migrations.schema_migrations (
            version text PRIMARY KEY
        )""")
        applied = {str(row["version"]) for row in await conn.fetch(
            "SELECT version FROM supabase_migrations.schema_migrations"
        )}
        migrations = sorted(MIGRATIONS.glob("*.sql"))
        if not migrations:
            raise SystemExit(f"No migration files found at {MIGRATIONS}")
        for path in migrations:
            version = path.stem.split("_", 1)[0]
            if version in applied:
                continue
            try:
                async with conn.transaction():
                    await conn.execute(migration_body(path))
                    await conn.fetchval(
                        "INSERT INTO supabase_migrations.schema_migrations(version) VALUES($1) RETURNING version",
                        version,
                    )
                print(f"Applied migration: {version}", flush=True)
            except Exception as exc:
                raise SystemExit(f"Migration blocked: {version}: {exc}") from exc
        recorded = {str(row["version"]) for row in await conn.fetch(
            "SELECT version FROM supabase_migrations.schema_migrations"
        )}
        expected = {path.stem.split("_", 1)[0] for path in migrations}
        if recorded != expected or len(expected) != len(migrations):
            raise SystemExit("Migration ledger does not exactly match source files")
        print(f"Verified migration ledger: {len(expected)}/{len(migrations)}", flush=True)
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
