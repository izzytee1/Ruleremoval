-- Forward-only role migration. Apply with the corresponding backend release.
-- Preserve all identity, membership and role IDs, assignments and history.
-- Existing grants on former administrator roles are reduced to the ordinary
-- rep baseline (intersection, never privilege expansion). Revoke affected CRM
-- sessions and tokens; the user must sign in again.
begin;

create temporary table migrated_role_users (user_id varchar(36) primary key) on commit drop;
insert into migrated_role_users(user_id)
select id from public.users where role = 'admin'
union
select m.user_id from public.organization_memberships m
join public.roles r on r.id = m.role_id where r.system_name = 'admin';

delete from public.role_permissions rp
using public.roles r, public.permissions p
where rp.role_id = r.id and rp.permission_id = p.id
  and r.system_name = 'admin'
  and p.key not in ('leads.read','leads.write','email.read','email.send','scanner.use',
                    'campaigns.read','activity.read','notifications.read','voice.use');

update public.roles
set system_name = 'rep', name = 'Representative (migrated ' || id || ')'
where system_name = 'admin';

update public.users set role = 'rep' where role = 'admin';

update public.users u set token_version = token_version + 1
where exists (select 1 from migrated_role_users m where m.user_id = u.id);

update public.crm_sessions s set revoked_at = now()
where s.revoked_at is null
  and exists (select 1 from migrated_role_users m where m.user_id = s.user_id);

alter table public.roles drop constraint ck_role_system_name;
alter table public.roles add constraint ck_role_system_name check (system_name in ('owner','rep'));
alter table public.users add constraint ck_users_owner_rep_role check (role in ('owner','rep'));

commit;
