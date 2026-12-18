-- Dedicated AI draft permission. Preserve normal use for existing owners
-- and lead-reading representatives; existing tenant and ownership rules apply.
begin;
insert into public.permissions(id,key,description)
values ('16b83a93-b975-44cf-9fae-129f948347af','ai.drafts.use','Generate and resolve AI reply drafts')
on conflict (key) do nothing;
insert into public.role_permissions(role_id,permission_id)
select r.id,p.id from public.roles r cross join public.permissions p
where p.key='ai.drafts.use' and (r.system_name='owner' or (r.system_name='rep' and exists (
  select 1 from public.role_permissions rp join public.permissions existing on existing.id=rp.permission_id
  where rp.role_id=r.id and existing.key='leads.read'
)))
on conflict do nothing;
commit;
