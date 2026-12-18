"""Copy a source database into an empty, local disposable Aurora *_test database.

The source is read under a read-only repeatable-read transaction. Only columns
present in the new schema are copied. Removed outbound-policy fields and channel
grants are intentionally discarded; formerly running campaigns are paused.
Document files and encryption keys are external and must be migrated separately.
"""
import asyncio
from getpass import getpass
import re
from urllib.parse import urlsplit


class PrivateMailImportReviewRequired(ValueError):
    """Legacy private mailbox data must not be copied into CRM storage."""


REMOVED_TABLES = {'mailbox_grants', 'rep_sending_controls', 'role_permissions', 'permissions', 'sending_policy'}
REMOVED_COLUMNS = {
    'users': {'supabase_user_id'},
    'mailboxes': {'initial_sync_days'},
    'organizations': {'permission_rules', 'session_idle_timeout_minutes', 'share_owner_leads'},
    'organization_memberships': {'permission_rules'},
    'sms_campaigns': {'max_retries', 'daily_limit_per_phone', 'daily_limit_per_rep', 'campaign_limit', 'allowed_weekdays', 'window_start', 'window_end', 'audience_reviewed'},
    'email_campaigns': {'daily_limit_per_rep', 'campaign_limit', 'allowed_weekdays', 'window_start', 'window_end', 'audience_reviewed'},
    'sms_campaign_recipients': {'blast_approved'},
    'email_campaign_recipients': {'blast_approved'},
}
DEFAULTED_COLUMNS = {'users': {'token_version'}, 'organizations': {'owner_leads_private'},
                     'organization_memberships': {'personal_email_allowed'}}


def identifier(value: str) -> str:
    if not re.fullmatch(r'[a-z_][a-z0-9_]*', value):
        raise ValueError('Unexpected database identifier')
    return '"' + value + '"'


def validate_urls(source_url: str, destination_url: str) -> None:
    source, destination = urlsplit(source_url), urlsplit(destination_url)
    if source.scheme not in {'postgres', 'postgresql'}:
        raise ValueError('Source must be PostgreSQL')
    if (destination.scheme not in {'postgres', 'postgresql'} or destination.hostname not in {'localhost', '127.0.0.1'}
            or not re.fullmatch(r'/[A-Za-z0-9_]+_test', destination.path)
            or destination.query or destination.fragment):
        raise ValueError('Destination must be an isolated local PostgreSQL database ending in _test')
    if (source.hostname, source.port or 5432, source.path) == (destination.hostname, destination.port or 5432, destination.path):
        raise ValueError('Source and destination must differ')


async def columns(connection):
    rows = await connection.fetch("""SELECT table_name, column_name FROM information_schema.columns
        WHERE table_schema='public' ORDER BY table_name, ordinal_position""")
    result = {}
    for row in rows:
        result.setdefault(row['table_name'], []).append(row['column_name'])
    return result


async def table_order(connection, tables):
    rows = await connection.fetch("""SELECT c.relname AS child, p.relname AS parent
        FROM pg_constraint f JOIN pg_class c ON c.oid=f.conrelid JOIN pg_class p ON p.oid=f.confrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE f.contype='f' AND n.nspname='public' AND c.oid<>p.oid""")
    dependencies = {table: set() for table in tables}
    for row in rows:
        if row['child'] in dependencies and row['parent'] in dependencies:
            dependencies[row['child']].add(row['parent'])
    ordered = []
    while dependencies:
        ready = sorted(table for table, parents in dependencies.items() if not parents)
        if not ready:
            raise ValueError('Schema contains cyclic table dependencies; import requires an explicit mapping')
        for table in ready:
            ordered.append(table)
            del dependencies[table]
        for parents in dependencies.values():
            parents.difference_update(ready)
    return ordered


def transform(table, column, value, row):
    if table == 'organizations' and column == 'owner_leads_private' and 'share_owner_leads' in row:
        return not row['share_owner_leads']
    if table == 'organization_memberships' and column == 'personal_email_allowed':
        return False
    if table in {'sms_campaigns', 'email_campaigns'}:
        if column == 'state' and value in {'running', 'scheduled'}:
            return 'paused'
    if table in {'sms_campaign_recipients', 'email_campaign_recipients'} and row['status'] == 'needs_approval':
        if column == 'status':
            return 'cancelled'
        if column == 'failure_reason':
            return 'Legacy approval retired; review before creating new work'
    return value


async def copy(source_url: str, destination_url: str, *, encrypted_keys_verified: bool) -> dict[str, int]:
    validate_urls(source_url, destination_url)
    if not encrypted_keys_verified:
        raise ValueError('Verify encryption-key compatibility and retained document storage before import')
    import asyncpg
    source = await asyncpg.connect(source_url)
    try:
        destination = await asyncpg.connect(destination_url)
        try:
            source_role = await source.fetchrow('SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname=current_user')
            destination_role = await destination.fetchrow('SELECT rolsuper FROM pg_roles WHERE rolname=current_user')
            if not (source_role['rolsuper'] or source_role['rolbypassrls']) or not destination_role['rolsuper']:
                raise ValueError('Complete source visibility and a disposable destination administrator are required')
            async with source.transaction(isolation='repeatable_read', readonly=True), destination.transaction():
                old, new = await columns(source), await columns(destination)
                if (set(old) - set(new)) - REMOVED_TABLES or set(new) - set(old):
                    raise ValueError('Unexpected source or destination tables; update the mapping before import')
                if set(new) & REMOVED_TABLES or any(set(new.get(table, ())) & fields for table, fields in REMOVED_COLUMNS.items()):
                    raise ValueError('Destination must have the current authorization migrations applied')
                if 'owner_leads_private' not in new.get('organizations', ()):
                    raise ValueError('Destination is missing the team lead visibility migration')
                if 'supabase_user_id' in old.get('users', ()):
                    if await source.fetchval("SELECT EXISTS (SELECT 1 FROM public.users WHERE active AND supabase_user_id IS NOT NULL AND NOT (CASE WHEN coalesce(password_hash, '') ~ '^pbkdf2_sha256[$][0-9]{1,7}[$][0-9a-fA-F]{32}[$][0-9a-fA-F]{64}$' THEN split_part(password_hash, '$', 2)::integer BETWEEN 1 AND 2000000 ELSE false END))"):
                        raise ValueError('Provision CRM passwords for linked active accounts before import')
                # The privileged bulk copier cannot distinguish every historical private-content reference.
                # Reject before any write rather than copy private data or silently drop work records.
                if 'email_address' in old.get('mailboxes', ()) and await source.fetchval("""SELECT EXISTS (
                    SELECT 1 FROM public.mailboxes WHERE email_address IS NULL OR
                    lower(btrim(email_address)) !~ '^[^@]+@scottdaleinvestments[.]com$')"""):
                    raise PrivateMailImportReviewRequired('Review legacy personal mailbox data before importing')
                ordered = await table_order(destination, set(new))
                for table in ordered:
                    if await destination.fetchval(f'SELECT EXISTS (SELECT 1 FROM public.{identifier(table)})'):
                        raise ValueError('Destination must be empty')
                    ignored = set(old[table]) - set(new[table])
                    if ignored - REMOVED_COLUMNS.get(table, set()):
                        raise ValueError('Unexpected removed columns; update the mapping before import')
                    missing = set(new[table]) - set(old[table])
                    if missing - DEFAULTED_COLUMNS.get(table, set()):
                        raise ValueError('Destination has unmapped columns')
                counts = {}
                for table in ordered:
                    names = [name for name in new[table] if name in old[table]]
                    source_names = list(names)
                    if table == 'organizations' and 'share_owner_leads' in old[table] and 'owner_leads_private' not in old[table]:
                        names.append('owner_leads_private')
                        source_names.append('share_owner_leads')
                    column_sql = ', '.join(identifier(name) for name in names)
                    source_sql = ', '.join(identifier(name) for name in source_names)
                    placeholders = ', '.join(f'${index}' for index in range(1, len(names) + 1))
                    query = f'INSERT INTO public.{identifier(table)} ({column_sql}) VALUES ({placeholders})'
                    count = 0
                    async for row in source.cursor(f'SELECT {source_sql} FROM public.{identifier(table)}'):
                        await destination.execute(query, *(transform(table, name, row[source_name], row) for name, source_name in zip(names, source_names)))
                        count += 1
                    counts[table] = count
                for table, expected in counts.items():
                    actual = await destination.fetchval(f'SELECT count(*) FROM public.{identifier(table)}')
                    if actual != expected:
                        raise ValueError('Destination row counts did not match the imported rows')
                return counts
        finally:
            await destination.close()
    finally:
        await source.close()


def main():
    source_url = getpass('Source PostgreSQL URL (read-only transaction): ')
    destination_url = getpass('Empty local test destination PostgreSQL URL: ')
    verified = input('Have encryption-key compatibility and retained document storage been verified? Type YES: ') == 'YES'
    try:
        counts = asyncio.run(copy(source_url, destination_url, encrypted_keys_verified=verified))
    except PrivateMailImportReviewRequired:
        raise SystemExit("Import stopped before copying: legacy personal mailbox data requires a separate privacy-safe mapping. Source unchanged.") from None
    except Exception as exc:
        raise SystemExit(f'Import failed ({type(exc).__name__}); the destination transaction was rolled back.') from None
    for table, count in sorted(counts.items()):
        print(f'{table}: {count}')


if __name__ == '__main__':
    main()
