-- Persist individual CRM sessions. Existing signed tokens must sign in again.
BEGIN;
CREATE TABLE public.crm_sessions (
    id varchar(36) PRIMARY KEY,
    user_id varchar(36) NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    organization_id varchar(36) REFERENCES public.organizations(id) ON DELETE CASCADE,
    expires_at timestamptz NOT NULL,
    last_activity_at timestamptz NOT NULL,
    revoked_at timestamptz
);
CREATE INDEX ix_crm_sessions_user_id ON public.crm_sessions(user_id);
CREATE INDEX ix_crm_sessions_expires_at ON public.crm_sessions(expires_at);
ALTER TABLE public.crm_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.crm_sessions FORCE ROW LEVEL SECURITY;
CREATE POLICY crm_sessions_owner ON public.crm_sessions FOR ALL
USING (user_id = nullif(current_setting('app.user_id', true), ''))
WITH CHECK (user_id = nullif(current_setting('app.user_id', true), ''));
REVOKE ALL ON public.crm_sessions FROM PUBLIC;
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON public.crm_sessions FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON public.crm_sessions FROM authenticated;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'service_role') THEN
        REVOKE ALL ON public.crm_sessions FROM service_role;
    END IF;
END $$;
COMMIT;
