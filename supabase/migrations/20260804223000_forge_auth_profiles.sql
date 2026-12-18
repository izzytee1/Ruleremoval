-- Forward-only authentication profile and sliding-session fields.
begin;

alter table users add column if not exists username varchar(80);
alter table users add column if not exists profile_completed_at timestamptz;

with ranked as (
  select id,
         nullif(regexp_replace(lower(split_part(email, '@', 1)), '[^a-z0-9._-]+', '', 'g'), '') as base_name,
         row_number() over (
           partition by nullif(regexp_replace(lower(split_part(email, '@', 1)), '[^a-z0-9._-]+', '', 'g'), '')
           order by created_at, id
         ) as duplicate_number
  from users
  where username is null
)
update users as target
set username = case
  when ranked.base_name is null then 'user-' || left(target.id, 8)
  when ranked.duplicate_number = 1 then ranked.base_name
  else ranked.base_name || '-' || ranked.duplicate_number::text
end,
profile_completed_at = coalesce(target.profile_completed_at, now())
from ranked
where target.id = ranked.id;

alter table users alter column username set not null;
create unique index if not exists uq_users_username_lower on users (lower(username));

alter table sessions add column if not exists last_activity_at timestamptz;
update sessions set last_activity_at = coalesce(last_activity_at, least(expires_at, now())) where last_activity_at is null;
alter table sessions alter column last_activity_at set default now();
alter table sessions alter column last_activity_at set not null;
create index if not exists ix_sessions_last_activity_at on sessions (last_activity_at);

commit;
