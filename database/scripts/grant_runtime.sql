\set ON_ERROR_STOP on
-- Run as the schema owner after creating a separate LOGIN role. Supply its
-- identifier with psql -v runtime_role=..., without placing passwords here.
BEGIN;
SELECT set_config('aurora.provision_runtime_role', :'runtime_role', true);
DO $$
DECLARE runtime_oid oid; runtime_name text := current_setting('aurora.provision_runtime_role');
BEGIN
  SELECT oid INTO runtime_oid FROM pg_roles
    WHERE rolname = runtime_name AND rolcanlogin AND NOT rolsuper AND NOT rolbypassrls
      AND NOT rolcreatedb AND NOT rolcreaterole AND NOT rolreplication;
  IF runtime_oid IS NULL THEN
    RAISE EXCEPTION 'Runtime role must exist, allow login and have no elevated role attributes';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'S') AND c.relowner = runtime_oid)
     OR EXISTS (SELECT 1 FROM pg_roles r WHERE r.oid <> runtime_oid AND pg_has_role(runtime_oid, r.oid, 'MEMBER')) THEN
    RAISE EXCEPTION 'Runtime role must not own schema objects or inherit other roles';
  END IF;
  EXECUTE format('GRANT USAGE ON SCHEMA public TO %I', runtime_name);
  EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO %I', runtime_name);
  EXECUTE format('REVOKE ALL ON public.outbound_reservations FROM %I', runtime_name);
  EXECUTE format('GRANT SELECT, INSERT, UPDATE (state) ON public.outbound_reservations TO %I', runtime_name);
END $$;
COMMIT;
