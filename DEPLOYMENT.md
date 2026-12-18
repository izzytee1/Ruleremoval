# iPhoneLink backend V3 deployment and qualification

This guide applies to the `BACKEND-NEXT-V3` source tree only. It is an
operations checklist, not evidence that a host has been provisioned or that a
production release is approved. Keep this backend as the sole active service;
do not copy an older frontend or V2 operations packet over it.

## Runtime

- Use Python 3.12+ and install `backend/requirements.lock` with hashes. Use
  `backend/requirements-test.lock` only in an isolated test environment.
- Use PostgreSQL 16+ with the ordered migrations in `supabase/migrations/`.
  The API runtime role must be restricted and must not own tables or bypass RLS.
  Run `tools/check-validation-environment.py --postgres-only
  --require-migrations` before the database regression suite.
- Run one API process initially. Relay registries, live events, and schedulers
  are process-local. Do not add replicas or multiple scheduler processes until
  distributed relay ownership, event delivery, and duplicate dispatch have
  been qualified.
- The Docker image runs as UID/GID 10001. Its writable local document path is
  `/app/data/documents`; persist it only when local storage is deliberately
  selected. Supabase Storage remains the preferred shared storage option for
  multi-host deployments. The image readiness check calls `/ready`, which
  requires a reachable database.
- The container includes Node.js, Poppler, Tesseract English, and Ghostscript
  for V44 scanner execution. Verify those tools and locked dependencies in the
  built image before staging acceptance.

## Configuration and network

Supply configuration through an approved secret manager or a protected local
`.env` file. For environment-only secrets set `FORGE_CONFIG_FILE` to an empty
value before startup. Use a database URL with verified TLS when the database is
remote. Production requires CRM or Supabase authentication, secure session
cookies, exact HTTPS origins, no development auth bypass, and a strong secret
key. Keep provider and bridge credentials server-side; do not put relay tokens
in the browser or expose engine ports publicly.

Place the API behind an HTTPS reverse proxy. Forward `/api/v1`, `/health`,
`/ready`, WebSocket upgrades for the phone and WhatsApp relay routes, and SSE
without buffering. Apply request limits consistent with the 48 MiB application
upload limit. Do not expose the database, raw bridge ports, or debug routes.

## Isolated installation guard

`backend/run_backend.py` checks `.instance/profile.json` and refuses to start an
initialized instance unless `FORGE_INSTANCE_ID` matches that profile. Use the
guarded launcher from the repository root:

    python tools/instance.py run backend
    python tools/instance.py run voice
    python tools/instance.py run screenshot
    python tools/instance.py run wa
    python tools/instance.py run wa-accounts

The launcher fails closed when the profile is absent or malformed and never
creates an instance or accepts an identity from the command line. Do not remove
or bypass this guard.

## Backup, restore, and release

Use `backend/operations/backup-postgres.sh` with a dedicated restricted backup
role, verified full GPG fingerprint, protected service definition, and
encrypted off-host storage. Test backup and restore against a disposable
PostgreSQL instance before scheduling. A logical dump does not back up object
storage, role configuration, encryption key escrow, or managed PITR/WAL state.
Never run a restore, migration, or test against production.

For each release, record the V3 archive SHA256, application revision, migration
versions, approved configuration revision, and last known good backup. Block
new outbound jobs during upgrades and reconcile uncertain sends before
resuming. Roll back application code only when schema compatibility is known;
do not automatically roll back destructive migrations.

## Acceptance gates

Before any deployment approval, require the locked test suite with isolated
PostgreSQL 16+, all migrations and forced RLS, tenant and role isolation,
session and bridge revocation, Docker build/runtime as non-root, V44 OCR
dependencies, and an isolated backup/restore drill. Then conduct controlled
staging checks for authentication, phone/WhatsApp ownership, email, provider
delivery, and document storage using authorized test accounts and hardware.
No real provider send or production change belongs in automated tests.

Production host, DNS, accounts, retention objectives, Windows hardware, and
provider credentials are not included in this source package. Do not claim
production readiness or deploy until those gates are met and separately
approved.
