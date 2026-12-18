"""Verify an already-restored disposable database; this tool never restores data."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]


def _test_url() -> str:
    value = os.environ.get("IPHONELINK_TEST_POSTGRES_URL", "")
    try:
        parsed = urlparse(value)
        port = parsed.port
    except ValueError as exc:
        raise RuntimeError("Restore validation requires a disposable loopback PostgreSQL URL") from exc
    query = parse_qs(parsed.query, keep_blank_values=True)
    if (parsed.scheme not in {"postgres", "postgresql"}
            or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
            or parsed.path.strip("/") != "forge_test"
            or parsed.fragment
            or any(key in query for key in {"host", "hostname", "server", "target"})
            or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value)
            or (port is not None and not 1 <= port <= 65535)):
        raise RuntimeError("Restore validation requires a disposable loopback PostgreSQL URL for forge_test")
    return value


async def main() -> None:
    url = _test_url()
    try:
        import asyncpg
    except ImportError as exc:
        raise RuntimeError("asyncpg is required; install the locked test dependencies") from exc
    conn = await asyncpg.connect(url)
    try:
        identity = await conn.fetchrow(
            "SELECT current_database() AS db, current_setting('server_version_num')::int AS version"
        )
        if identity["db"] != "forge_test" or identity["version"] < 160000:
            raise RuntimeError("Restore target must be local forge_test on PostgreSQL 16+")
        actual = {str(row["version"]) for row in await conn.fetch(
            "SELECT version FROM supabase_migrations.schema_migrations"
        )}
        expected = {path.stem.split("_", 1)[0]
                    for path in (ROOT / "supabase" / "migrations").glob("*.sql")}
        if not expected or actual != expected:
            raise RuntimeError("Restored migration ledger does not match the source migration set")
        print(f"Restore validation passed: {len(actual)} migration versions in local forge_test")
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
