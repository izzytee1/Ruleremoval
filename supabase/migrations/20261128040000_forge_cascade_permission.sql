-- Dedicated follow-up permission, retaining existing usage for active
-- lead-writing roles and owners. Historical role migrations remain unchanged.
begin;
insert into public.permissions(id,key,description)
values ('9aa7b58a-1694-4c05-a859-7aa664928cf1','cascade.use','Use automated multi-channel follow-up')
on conflict (key) do nothing;
insert into public.role_permissions(role_id,permission_id)
select r.id,p.id from public.roles r cross join public.permissions p
where p.key='cascade.use' and (r.system_name='owner' or exists (
  select 1 from public.role_permissions rp join public.permissions existing on existing.id=rp.permission_id
  where rp.role_id=r.id and existing.key='leads.write'
))
on conflict do nothing;
commit;
