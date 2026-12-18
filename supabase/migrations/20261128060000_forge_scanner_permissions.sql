-- Extend the existing Scanner role grants. No historical migrations or
-- tenant policies are replaced. Commit also requires the existing lead-write grant.
begin;
insert into public.permissions(id,key,description) values
 ('0d7d25be-d00b-46f2-b49f-9ad857af46ad','scanner.scan','Upload and process scanner jobs'),
 ('92d2973e-30bd-4c7e-9dcf-a49af202ed24','scanner.review','Correct staged scanner results'),
 ('8351f65a-bcf5-4caf-899d-cdc37f5c3a27','scanner.commit','Commit reviewed scanner results to leads')
on conflict (key) do nothing;

insert into public.role_permissions(role_id,permission_id)
select r.id,p.id from public.roles r cross join public.permissions p
where p.key in ('scanner.scan','scanner.review','scanner.commit')
and (r.system_name='owner' or (r.system_name='rep' and exists (
  select 1 from public.role_permissions rp join public.permissions existing on existing.id=rp.permission_id
  where rp.role_id=r.id and existing.key='scanner.use'
)))
on conflict do nothing;
commit;
