BEGIN;
ALTER TABLE public.organizations ALTER COLUMN session_idle_timeout_minutes SET DEFAULT 180;
UPDATE public.organizations SET session_idle_timeout_minutes = 180 WHERE session_idle_timeout_minutes = 60;
CREATE TABLE public.account_invitations (
 id varchar(36) PRIMARY KEY,
 organization_id varchar(36) NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
 kind varchar(16) NOT NULL CHECK(kind IN ('rep','reset')),
 username varchar(80) NOT NULL, email varchar(320) NOT NULL, display_name varchar(120) NOT NULL DEFAULT '',
 password_hash varchar(255), receipt_digest varchar(64), target_user_id varchar(36), target_version integer,
 status varchar(16) NOT NULL CHECK(status IN ('pending','approved','rejected','expired')),
 created_at timestamptz NOT NULL, decided_at timestamptz, decided_by varchar(36)
);
CREATE INDEX ix_account_invitations_organization_id ON public.account_invitations(organization_id);
CREATE INDEX ix_account_invitations_created_at ON public.account_invitations(created_at);
ALTER TABLE public.account_invitations ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.account_invitations FORCE ROW LEVEL SECURITY;
CREATE POLICY account_invitation_scope ON public.account_invitations FOR ALL
 USING (organization_id = nullif(current_setting('app.organization_id',true),''))
 WITH CHECK (organization_id = nullif(current_setting('app.organization_id',true),''));
REVOKE ALL ON public.account_invitations FROM PUBLIC;
DO $$ DECLARE r text; BEGIN
 FOREACH r IN ARRAY ARRAY['anon','authenticated','service_role'] LOOP
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname=r) THEN
   EXECUTE format('REVOKE ALL ON public.account_invitations FROM %I',r);
  END IF;
 END LOOP;
END $$;
COMMIT;
