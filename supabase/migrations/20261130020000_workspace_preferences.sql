-- Typed personal workspace preferences and owner-managed organization search sites.
-- Existing tenant RLS remains in force; the API scopes personal writes to the current member.
BEGIN;
ALTER TABLE public.organization_memberships ADD COLUMN workspace_preferences jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE public.organization_memberships ADD CONSTRAINT ck_member_workspace_preferences_object CHECK (jsonb_typeof(workspace_preferences) = 'object');
ALTER TABLE public.organizations ADD COLUMN quick_search_config jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE public.organizations ADD CONSTRAINT ck_org_quick_search_config_object CHECK (jsonb_typeof(quick_search_config) = 'object');
COMMIT;
