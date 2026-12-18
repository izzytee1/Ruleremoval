-- Add a dedicated voice feature grant without changing historical migrations.
-- Backfill roles already entitled to lead operations and owners; other roles
-- fail closed. No automatic privilege is granted to newly created roles.
begin;

insert into public.permissions(id, key, description)
values ('d04d44eb-40a1-4bf8-8a63-ef4f4c7923ce', 'voice.use', 'Use voice assistant and voice provider relay')
on conflict (key) do nothing;

insert into public.role_permissions(role_id, permission_id)
select r.id, voice.id
from public.roles r
cross join public.permissions voice
where voice.key = 'voice.use'
  and (
    r.system_name = 'owner'
    or exists (
      select 1 from public.role_permissions rp
      join public.permissions existing on existing.id = rp.permission_id
      where rp.role_id = r.id and existing.key in ('leads.read', 'leads.write')
    )
  )
on conflict do nothing;

commit;
