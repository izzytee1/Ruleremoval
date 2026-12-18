-- CRM-managed password login needs a narrowly backend-scoped lookup before a
-- user session exists. Browser clients have no direct table privileges.
BEGIN;

DROP POLICY IF EXISTS users_tenant_identity ON public.users;
CREATE POLICY users_tenant_identity ON public.users FOR ALL
USING (
  nullif(current_setting('app.system_job', true), '') = 'true'
  OR supabase_user_id = nullif(current_setting('app.supabase_user_id', true), '')
  OR (
    supabase_user_id IS NULL
    AND lower(email) = lower(nullif(current_setting('app.supabase_email', true), ''))
  )
  OR id = nullif(current_setting('app.user_id', true), '')
  OR EXISTS (
    SELECT 1 FROM public.organization_memberships m
    WHERE m.user_id = users.id
      AND m.organization_id = nullif(current_setting('app.organization_id', true), '')
      AND m.active
  )
)
WITH CHECK (
  nullif(current_setting('app.system_job', true), '') = 'true'
  OR supabase_user_id = nullif(current_setting('app.supabase_user_id', true), '')
  OR id = nullif(current_setting('app.user_id', true), '')
  OR EXISTS (
    SELECT 1 FROM public.organization_memberships m
    WHERE m.user_id = users.id
      AND m.organization_id = nullif(current_setting('app.organization_id', true), '')
      AND m.active
  )
);

COMMIT;
