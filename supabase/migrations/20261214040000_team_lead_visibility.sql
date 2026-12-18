-- Default to keeping owner leads private. Existing tenant RLS remains in force.
alter table public.organizations add column share_owner_leads boolean not null default false;
alter table public.organizations drop column permission_rules;
alter table public.organization_memberships drop column permission_rules;
