# V3 backup and recovery gate

The backup script streams `pg_dump` directly into GPG encryption. It never reads
Forge's application `.env`, writes a plaintext dump file or overwrites an existing
archive. It fails if either command fails. Use a private directory on encrypted
storage, a restricted backup service account with access to the required schemas,
and a trusted, separately verified full GPG public-key fingerprint. The private
key must be held separately from the backup host. Configure `PGSERVICE`,
`PGSERVICEFILE` and an appropriate protected PostgreSQL password file or identity
through the host secret manager. Require server certificate verification for the
PostgreSQL connection (e.g. sslmode=verify-full). Do not use the live application
role for this task or disable RLS to make a failed backup appear successful.

Example (paths and fingerprint are environment-specific, not provided credentials):

```sh
export PGSERVICE=crm_backup PGSERVICEFILE=/secure/pg_service.conf
operations/backup-postgres.sh "/secure/backups/crm-$(date -u +%Y%m%dT%H%M%SZ).dump.gpg" "$BACKUP_GPG_FINGERPRINT"
```

Schedule this command with the existing host scheduler after an isolated test;
monitor its exit status, encrypted archive size and backup freshness. Transfer
the archive to access-controlled off-host storage and apply the approved retention
policy there. Do not automatically delete the last known good backup. Record the
backup timestamp and deployed application/schema version. PostgreSQL roles,
object storage, external mailbox content and encryption key escrow require their
own coordinated backup and restore procedures; the logical dump alone does not
provide point-in-time recovery or a complete service backup.

Restore drill: use a disposable isolated PostgreSQL instance, verify the expected
backup key and archive integrity, decrypt into `pg_restore --exit-on-error` using
an explicitly selected staging connection. Never restore to production as a test.
Check schema migrations, row counts, constraints, two-tenant access, encrypted
lead fields, document storage and a sample of sessions/communications before
signing off. Test provider traffic with test accounts only. For point-in-time
recovery, separately configure and test the managed PostgreSQL backup/WAL service.
No backup or restore execution evidence is included in the V3 source archive.
Run the disposable backup/restore drill in `../../DEPLOYMENT.md` before
scheduling backups. Production backups, schedules, object-storage recovery,
key escrow and production migrations remain unqualified until that work is
completed in the approved environment.
