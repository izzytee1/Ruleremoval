-- Retire the alternate Supabase human login; keep existing CRM user IDs and RLS.
BEGIN;
-- Use the existing privileged migration context so FORCE RLS cannot hide accounts.
SET LOCAL app.system_job = 'true';
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM public.users WHERE active AND supabase_user_id IS NOT NULL
             AND NOT (CASE WHEN coalesce(password_hash, '') ~ '^pbkdf2_sha256[$][0-9]{1,7}[$][0-9a-fA-F]{32}[$][0-9a-fA-F]{64}$'
                           THEN split_part(password_hash, '$', 2)::integer BETWEEN 1 AND 2000000
                           ELSE false END)) THEN
    RAISE EXCEPTION 'Provision and verify CRM passwords for linked active accounts before retiring alternate login';
  END IF;
END $$;
DROP POLICY IF EXISTS users_tenant_identity ON public.users;
CREATE POLICY users_tenant_identity ON public.users FOR ALL
USING (
  nullif(current_setting('app.system_job', true), '') = 'true'
  OR id = nullif(current_setting('app.user_id', true), '')
  OR EXISTS (SELECT 1 FROM public.organization_memberships m
      WHERE m.user_id = users.id
        AND m.organization_id = nullif(current_setting('app.organization_id', true), '') AND m.active)
)
WITH CHECK (
  nullif(current_setting('app.system_job', true), '') = 'true'
  OR id = nullif(current_setting('app.user_id', true), '')
  OR EXISTS (SELECT 1 FROM public.organization_memberships m
      WHERE m.user_id = users.id
        AND m.organization_id = nullif(current_setting('app.organization_id', true), '') AND m.active)
);
ALTER TABLE public.users DROP COLUMN supabase_user_id;
COMMIT;
