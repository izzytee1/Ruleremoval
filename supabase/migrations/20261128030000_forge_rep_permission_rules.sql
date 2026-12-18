-- Keep the original role grants as the baseline. Store explicit feature
-- choices and revision metadata on existing tenant-scoped rows, not a
-- parallel role or policy engine. The backend applies its existing identity
-- and owner authorization before any write.
begin;
alter table public.organizations add column permission_rules jsonb not null default '{}'::jsonb;
alter table public.organization_memberships add column permission_rules jsonb not null default '{}'::jsonb;
alter table public.organizations add constraint ck_org_permission_rules_object check (jsonb_typeof(permission_rules) = 'object');
alter table public.organization_memberships add constraint ck_member_permission_rules_object check (jsonb_typeof(permission_rules) = 'object');
commit;
