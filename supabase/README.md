# Forge CRM Supabase deployment

Apply SQL files in `supabase/migrations/` in filename order.

Production rules:

- Use the configured CRM or Supabase authentication backend; qualify the chosen mode on isolated staging.
- The FastAPI backend is the only business-data API.
- Use a non-superuser database role without `BYPASSRLS`; production startup rejects unsafe roles.
- Business rows are organization-scoped and protected by RLS.
- Browser `anon` and `authenticated` roles do not receive direct business-table access.
- Scanner source files are temporary and are not stored in Supabase Storage or any external object store.
- Team Chat is **not** stored in Supabase. The forward cleanup migration removes the old Team tables and Team storage bucket.

See `../../DEPLOYMENT.md` and `../../REPAIR-REPORT.txt` for the isolated qualification procedure and remaining production gates. The test gate requires PostgreSQL 16+; the inherited Supabase config specifies 15 and must be reviewed for a separate Supabase staging deployment, not changed on a live project. The minimal PostgreSQL Storage fixture is not a Supabase service implementation.

### MCA learning (Master-NEW-10)

Apply `20261130010000_mca_learning_events.sql` on disposable staging before enabling this release. Grant the restricted backend database role `SELECT, INSERT` only on `public.mca_learning_events`; do not grant `UPDATE`, `DELETE`, or browser access. Verify forced RLS, cross-organization isolation, actor binding, and concurrent revision conflicts before deploying. The scanner loads organization-specific learning once per job; existing extraction and financial rules are unchanged. A reviewed fingerprint is not proof of an MCA contract or outstanding balance. Revoke incorrect decisions rather than deleting their audit trail.
