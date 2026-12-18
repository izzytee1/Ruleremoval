BEGIN;
CREATE TABLE public.mca_learning_events (
    organization_id varchar(36) NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    originator_name varchar(80) NOT NULL,
    originator_id varchar(10) NOT NULL CHECK (originator_id ~ '^[A-Z0-9]{10}$'),
    revision integer NOT NULL CHECK (revision > 0),
    decision varchar(16) NOT NULL CHECK (decision IN ('confirmed_mca','rejected_mca','revoked')),
    funder_name varchar(120) NOT NULL DEFAULT '',
    reviewed_by_user_id varchar(36) NOT NULL REFERENCES public.users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (organization_id, originator_name, originator_id, revision),
    CHECK ((decision = 'confirmed_mca' AND length(trim(funder_name)) > 0) OR (decision <> 'confirmed_mca' AND funder_name = ''))
);
ALTER TABLE public.mca_learning_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.mca_learning_events FORCE ROW LEVEL SECURITY;
CREATE POLICY mca_learning_select ON public.mca_learning_events FOR SELECT
    USING (organization_id = nullif(current_setting('app.organization_id', true), ''));
CREATE POLICY mca_learning_insert ON public.mca_learning_events FOR INSERT
    WITH CHECK (organization_id = nullif(current_setting('app.organization_id', true), '')
      AND reviewed_by_user_id = nullif(current_setting('app.user_id', true), ''));
REVOKE ALL ON public.mca_learning_events FROM PUBLIC;
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN REVOKE ALL ON public.mca_learning_events FROM anon; END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN REVOKE ALL ON public.mca_learning_events FROM authenticated; END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'service_role') THEN REVOKE ALL ON public.mca_learning_events FROM service_role; END IF;
END $$;
-- Grant only SELECT and INSERT to the restricted CRM backend role at deployment.
COMMIT;
