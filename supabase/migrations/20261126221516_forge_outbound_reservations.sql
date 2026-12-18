-- Generated with Supabase CLI; promotes the reviewed MASTER08 draft.
-- Existing hand-applied draft tables require schema reconciliation before applying.
BEGIN;
CREATE TABLE public.outbound_reservations (
    organization_id varchar(36) NOT NULL,
    operation_key varchar(64) NOT NULL,
    scope varchar(16) NOT NULL CONSTRAINT ck_outbound_scope CHECK (scope IN ('campaign','cascade','manual')),
    parent_id varchar(36) NOT NULL,
    item_id varchar(36) NOT NULL,
    state varchar(16) NOT NULL CONSTRAINT ck_outbound_state CHECK (state IN ('reserved','recorded')),
    channel varchar(16) NOT NULL CONSTRAINT ck_outbound_channel CHECK (channel IN ('call','sms','whatsapp','email')),
    created_at timestamptz NOT NULL,
    PRIMARY KEY (organization_id, operation_key)
);
CREATE INDEX ix_outbound_parent_state ON public.outbound_reservations (organization_id, scope, parent_id, state);
ALTER TABLE public.outbound_reservations ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.outbound_reservations FORCE ROW LEVEL SECURITY;
CREATE POLICY outbound_reservations_select ON public.outbound_reservations FOR SELECT
    USING (organization_id = nullif(current_setting('app.organization_id', true), ''));
CREATE POLICY outbound_reservations_insert ON public.outbound_reservations FOR INSERT
    WITH CHECK (organization_id = nullif(current_setting('app.organization_id', true), ''));
CREATE POLICY outbound_reservations_update ON public.outbound_reservations FOR UPDATE
    USING (organization_id = nullif(current_setting('app.organization_id', true), ''))
    WITH CHECK (organization_id = nullif(current_setting('app.organization_id', true), ''));
REVOKE ALL ON public.outbound_reservations FROM PUBLIC;
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON public.outbound_reservations FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON public.outbound_reservations FROM authenticated;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'service_role') THEN
        REVOKE ALL ON public.outbound_reservations FROM service_role;
    END IF;
END $$;
-- Grant ONLY SELECT, INSERT and UPDATE (state) to the actual restricted backend role separately.
-- Do not grant unrestricted UPDATE or DELETE: these reservations must survive replay/retention.
COMMIT;
