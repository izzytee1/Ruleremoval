-- Production tenant/auth boundary for the CRM.
-- Users are global identities. All business records are scoped to one organization.
begin;

create table if not exists public.organizations (
  id varchar(36) primary key,
  name varchar(160) not null,
  slug varchar(80) not null unique,
  active boolean not null default true,
  created_at timestamptz not null default now()
);

create table if not exists public.permissions (
  id varchar(36) primary key,
  key varchar(120) not null unique,
  description text not null default ''
);

create table if not exists public.roles (
  id varchar(36) primary key,
  organization_id varchar(36) not null references public.organizations(id) on delete cascade,
  name varchar(80) not null,
  system_name varchar(24) not null default 'rep',
  created_at timestamptz not null default now(),
  constraint uq_role_organization_name unique (organization_id, name),
  constraint ck_role_system_name check (system_name in ('owner', 'admin', 'rep'))
);
create index if not exists ix_roles_organization_id on public.roles(organization_id);
create index if not exists ix_roles_system_name on public.roles(system_name);

create table if not exists public.role_permissions (
  role_id varchar(36) not null references public.roles(id) on delete cascade,
  permission_id varchar(36) not null references public.permissions(id) on delete cascade,
  primary key (role_id, permission_id)
);

create table if not exists public.organization_memberships (
  organization_id varchar(36) not null references public.organizations(id) on delete cascade,
  user_id varchar(36) not null references public.users(id) on delete cascade,
  role_id varchar(36) not null references public.roles(id),
  active boolean not null default true,
  created_at timestamptz not null default now(),
  primary key (organization_id, user_id)
);
create index if not exists ix_organization_memberships_user_id on public.organization_memberships(user_id);
create index if not exists ix_organization_memberships_role_id on public.organization_memberships(role_id);
create unique index if not exists uq_roles_organization_id_id on public.roles(organization_id, id);
do $$
begin
  if not exists (
    select 1 from pg_constraint
    where conrelid = 'public.organization_memberships'::regclass
      and conname = 'fk_membership_role_organization'
  ) then
    alter table public.organization_memberships
      add constraint fk_membership_role_organization
      foreign key (organization_id, role_id)
      references public.roles(organization_id, id);
  end if;
end $$;

alter table public.users add column if not exists supabase_user_id varchar(36);
create unique index if not exists uq_users_supabase_user_id
  on public.users(supabase_user_id) where supabase_user_id is not null;

-- Link existing CRM users to existing Supabase Auth users by exact email.
do $$
begin
  if to_regclass('auth.users') is not null then
    execute $link$
      update public.users u
      set supabase_user_id = a.id::text
      from auth.users a
      where u.supabase_user_id is null
        and a.email is not null
        and lower(u.email) = lower(a.email)
    $link$;
  end if;
end $$;

-- Preserve existing single-tenant data in a deterministic legacy organization.
insert into public.organizations(id, name, slug)
values ('00000000-0000-4000-8000-000000000001', 'CRM', 'crm')
on conflict (id) do nothing;

insert into public.roles(id, organization_id, name, system_name) values
  ('00000000-0000-4000-8000-000000000011', '00000000-0000-4000-8000-000000000001', 'Owner', 'owner'),
  ('00000000-0000-4000-8000-000000000012', '00000000-0000-4000-8000-000000000001', 'Administrator', 'admin'),
  ('00000000-0000-4000-8000-000000000013', '00000000-0000-4000-8000-000000000001', 'Representative', 'rep')
on conflict (id) do nothing;

insert into public.permissions(id, key, description) values
  ('00000000-0000-4000-8000-000000000101', 'leads.read', 'Read leads'),
  ('00000000-0000-4000-8000-000000000102', 'leads.write', 'Change leads'),
  ('00000000-0000-4000-8000-000000000103', 'email.read', 'Read connected mail'),
  ('00000000-0000-4000-8000-000000000104', 'email.send', 'Send email'),
  ('00000000-0000-4000-8000-000000000105', 'scanner.use', 'Use scanner'),
  ('00000000-0000-4000-8000-000000000106', 'campaigns.read', 'Read campaigns'),
  ('00000000-0000-4000-8000-000000000107', 'campaigns.manage', 'Manage campaigns'),
  ('00000000-0000-4000-8000-000000000108', 'activity.read', 'Read activity'),
  ('00000000-0000-4000-8000-000000000109', 'notifications.read', 'Read notifications'),
  ('00000000-0000-4000-8000-000000000110', 'organization.manage', 'Manage organization members and roles')
on conflict (id) do nothing;

-- Owner/admin receive all current permissions. Reps receive day-to-day CRM permissions.
insert into public.role_permissions(role_id, permission_id)
select r.id, p.id from public.roles r cross join public.permissions p
where r.organization_id = '00000000-0000-4000-8000-000000000001'
  and r.system_name in ('owner', 'admin')
on conflict do nothing;

insert into public.role_permissions(role_id, permission_id)
select r.id, p.id from public.roles r join public.permissions p on p.key in (
  'leads.read','leads.write','email.read','email.send','scanner.use',
  'campaigns.read','activity.read','notifications.read'
)
where r.organization_id = '00000000-0000-4000-8000-000000000001'
  and r.system_name = 'rep'
on conflict do nothing;

insert into public.organization_memberships(organization_id, user_id, role_id)
select
  '00000000-0000-4000-8000-000000000001',
  u.id,
  case
    when u.role = 'owner' then '00000000-0000-4000-8000-000000000011'
    when u.role = 'admin' then '00000000-0000-4000-8000-000000000012'
    else '00000000-0000-4000-8000-000000000013'
  end
from public.users u
on conflict (organization_id, user_id) do nothing;

-- Every persisted CRM/business table gets a required organization id. The
-- default comes only from backend request/job context; the browser cannot
-- choose a row's tenant by posting an organization_id field.
do $$
declare
  table_name text;
  business_tables text[] := array[
    'user_presence','activity_events','message_templates','sms_templates',
    'sms_campaigns','sms_campaign_recipients','sms_opt_outs','lead_sheets',
    'leads','lead_contact_identities','lead_documents','email_opt_outs',
    'email_tracking','call_sessions','phone_classifications','mailboxes',
    'mailbox_grants','mail_folders','mail_messages','phone_messages',
    'phone_call_logs','notifications','send_log','sending_policy','wa_engine_state',
    'call_recordings','call_transcripts','cascade_user_settings','lead_cascade_settings',
    'sender_identities','cascade_runs','cascade_attempts','ai_draft_settings','ai_drafts',
    'voice_pending_actions','bridge_keys','rep_sending_controls','api_key_pool_entries',
    'api_key_usage_events','lead_scores','scan_jobs','scan_documents',
    'scan_company_results','scan_field_results'
  ];
begin
  foreach table_name in array business_tables loop
    if to_regclass('public.' || table_name) is null then
      continue;
    end if;
    execute format('alter table public.%I add column if not exists organization_id varchar(36)', table_name);
    execute format(
      'update public.%I set organization_id = %L where organization_id is null',
      table_name, '00000000-0000-4000-8000-000000000001'
    );
    execute format(
      'alter table public.%I alter column organization_id set default nullif(current_setting(''app.organization_id'', true), '''')',
      table_name
    );
    execute format('alter table public.%I alter column organization_id set not null', table_name);
    if not exists (
      select 1
      from pg_constraint c
      where c.conrelid = to_regclass('public.' || table_name)
        and c.conname = left('fk_' || table_name || '_organization_id', 63)
    ) then
      execute format(
        'alter table public.%I add constraint %I foreign key (organization_id) references public.organizations(id) on delete cascade',
        table_name, left('fk_' || table_name || '_organization_id', 63)
      );
    end if;
    execute format(
      'create index if not exists %I on public.%I(organization_id)',
      left('ix_' || table_name || '_organization_id', 63), table_name
    );
    execute format('alter table public.%I enable row level security', table_name);
    execute format('alter table public.%I force row level security', table_name);
    execute format('drop policy if exists tenant_isolation on public.%I', table_name);
    execute format(
      'create policy tenant_isolation on public.%I for all using (organization_id = nullif(current_setting(''app.organization_id'', true), '''')) with check (organization_id = nullif(current_setting(''app.organization_id'', true), ''''))',
      table_name
    );
  end loop;
end $$;

-- Convert business UNIQUE constraints to tenant-local uniqueness. Primary ids
-- remain globally unique; natural-key primary keys are handled separately.
do $$
declare
  rec record;
  column_list text;
  new_name text;
  business_tables text[] := array[
    'user_presence','activity_events','message_templates','sms_templates',
    'sms_campaigns','sms_campaign_recipients','sms_opt_outs','lead_sheets',
    'leads','lead_contact_identities','lead_documents','email_opt_outs',
    'email_tracking','call_sessions','phone_classifications','mailboxes',
    'mailbox_grants','mail_folders','mail_messages','phone_messages',
    'phone_call_logs','notifications','send_log','sending_policy','wa_engine_state',
    'call_recordings','call_transcripts','cascade_user_settings','lead_cascade_settings',
    'sender_identities','cascade_runs','cascade_attempts','ai_draft_settings','ai_drafts',
    'voice_pending_actions','bridge_keys','rep_sending_controls','api_key_pool_entries',
    'api_key_usage_events','lead_scores','scan_jobs','scan_documents',
    'scan_company_results','scan_field_results'
  ];
begin
  for rec in
    select c.oid, c.conname, t.relname as table_name, c.conkey
    from pg_constraint c
    join pg_class t on t.oid = c.conrelid
    join pg_namespace n on n.oid = t.relnamespace
    where n.nspname = 'public'
      and c.contype = 'u'
      and t.relname = any(business_tables)
      and not exists (
        select 1 from unnest(c.conkey) key(attnum)
        join pg_attribute a on a.attrelid = t.oid and a.attnum = key.attnum
        where a.attname = 'organization_id'
      )
  loop
    select string_agg(format('%I', a.attname), ', ' order by key.ordinality)
    into column_list
    from unnest(rec.conkey) with ordinality key(attnum, ordinality)
    join pg_class t on t.relname = rec.table_name
    join pg_namespace n on n.oid = t.relnamespace and n.nspname = 'public'
    join pg_attribute a on a.attrelid = t.oid and a.attnum = key.attnum;

    new_name := left('uq_tenant_' || rec.table_name || '_' || rec.conname, 63);
    execute format('alter table public.%I drop constraint %I', rec.table_name, rec.conname);
    execute format(
      'alter table public.%I add constraint %I unique (organization_id, %s)',
      rec.table_name, new_name, column_list
    );
  end loop;
end $$;

-- Earlier migrations also created standalone UNIQUE indexes. Those are not
-- pg_constraint rows, so convert them explicitly to tenant-local uniqueness.
drop index if exists public.ix_leads_external_id;
create unique index if not exists ix_leads_external_id
  on public.leads(organization_id, external_id);

drop index if exists public.ix_mailboxes_email_address;
create unique index if not exists ix_mailboxes_email_address
  on public.mailboxes(organization_id, email_address);

drop index if exists public.ix_lead_sheets_name;
create unique index if not exists ix_lead_sheets_name
  on public.lead_sheets(organization_id, name);

drop index if exists public.ix_call_recordings_call_session_id;
create unique index if not exists ix_call_recordings_call_session_id
  on public.call_recordings(organization_id, call_session_id);

drop index if exists public.ix_call_transcripts_recording_id;
create unique index if not exists ix_call_transcripts_recording_id
  on public.call_transcripts(organization_id, recording_id);

-- Relay credentials must never resolve to two organizations. Other unique
-- constraints become tenant-local above; bridge token hashes are intentionally global.
create unique index if not exists uq_bridge_keys_global_token_hash
  on public.bridge_keys(kind, key_hash);

-- These tables use a natural business key as their ORM identity. Add the
-- organization to the database primary key so the same natural key can exist
-- independently in two tenants. RLS means an ORM session still sees only one.
do $$
declare
  table_name text;
  rec record;
  column_list text;
  natural_pk_tables text[] := array[
    'user_presence','sms_opt_outs','email_opt_outs','phone_classifications',
    'mailbox_grants','sending_policy','wa_engine_state','ai_draft_settings',
    'cascade_user_settings','lead_cascade_settings','lead_scores','rep_sending_controls'
  ];
begin
  foreach table_name in array natural_pk_tables loop
    if to_regclass('public.' || table_name) is null then continue; end if;
    select c.conname, c.conkey into rec
    from pg_constraint c
    join pg_class t on t.oid = c.conrelid
    join pg_namespace n on n.oid = t.relnamespace
    where n.nspname = 'public' and t.relname = table_name and c.contype = 'p';
    if not found then continue; end if;
    if exists (
      select 1 from unnest(rec.conkey) key(attnum)
      join pg_class t on t.relname = table_name
      join pg_namespace n on n.oid=t.relnamespace and n.nspname='public'
      join pg_attribute a on a.attrelid=t.oid and a.attnum=key.attnum
      where a.attname='organization_id'
    ) then continue; end if;

    select string_agg(format('%I', a.attname), ', ' order by key.ordinality)
    into column_list
    from unnest(rec.conkey) with ordinality key(attnum, ordinality)
    join pg_class t on t.relname = table_name
    join pg_namespace n on n.oid=t.relnamespace and n.nspname='public'
    join pg_attribute a on a.attrelid=t.oid and a.attnum=key.attnum;

    execute format('alter table public.%I drop constraint %I', table_name, rec.conname);
    execute format('alter table public.%I add primary key (organization_id, %s)', table_name, column_list);
  end loop;
end $$;

-- Identity and tenancy metadata policies.
alter table public.users enable row level security;
alter table public.users force row level security;
drop policy if exists users_tenant_identity on public.users;
create policy users_tenant_identity on public.users for all
using (
  supabase_user_id = nullif(current_setting('app.supabase_user_id', true), '')
  or (
    supabase_user_id is null
    and lower(email) = lower(nullif(current_setting('app.supabase_email', true), ''))
  )
  or exists (
    select 1 from public.organization_memberships m
    where m.user_id = users.id
      and m.organization_id = nullif(current_setting('app.organization_id', true), '')
      and m.active
  )
)
with check (
  supabase_user_id = nullif(current_setting('app.supabase_user_id', true), '')
  or exists (
    select 1 from public.organization_memberships m
    where m.user_id = users.id
      and m.organization_id = nullif(current_setting('app.organization_id', true), '')
      and m.active
  )
);

alter table public.organization_memberships enable row level security;
alter table public.organization_memberships force row level security;
drop policy if exists membership_scope on public.organization_memberships;
create policy membership_scope on public.organization_memberships for all
using (
  user_id = nullif(current_setting('app.user_id', true), '')
  or organization_id = nullif(current_setting('app.organization_id', true), '')
)
with check (organization_id = nullif(current_setting('app.organization_id', true), ''));

alter table public.organizations enable row level security;
alter table public.organizations force row level security;
drop policy if exists organization_read on public.organizations;
create policy organization_read on public.organizations for select
using (
  nullif(current_setting('app.system_job', true), '') = 'true'
  or id = nullif(current_setting('app.organization_id', true), '')
  or exists (
    select 1 from public.organization_memberships m
    where m.organization_id = organizations.id
      and m.user_id = nullif(current_setting('app.user_id', true), '')
      and m.active
  )
);
drop policy if exists organization_write on public.organizations;
create policy organization_write on public.organizations for all
using (id = nullif(current_setting('app.organization_id', true), ''))
with check (id = nullif(current_setting('app.organization_id', true), ''));

alter table public.roles enable row level security;
alter table public.roles force row level security;
drop policy if exists role_scope on public.roles;
create policy role_scope on public.roles for select
using (
  organization_id = nullif(current_setting('app.organization_id', true), '')
  or exists (
    select 1 from public.organization_memberships m
    where m.user_id = nullif(current_setting('app.user_id', true), '')
      and m.role_id = roles.id
      and m.active
  )
);

alter table public.permissions enable row level security;
alter table public.permissions force row level security;
drop policy if exists permissions_authenticated on public.permissions;
create policy permissions_authenticated on public.permissions for select
using (nullif(current_setting('app.user_id', true), '') is not null);

alter table public.role_permissions enable row level security;
alter table public.role_permissions force row level security;
drop policy if exists role_permission_scope on public.role_permissions;
create policy role_permission_scope on public.role_permissions for select
using (
  exists (
    select 1 from public.roles r
    where r.id = role_permissions.role_id
      and (
        r.organization_id = nullif(current_setting('app.organization_id', true), '')
        or exists (
          select 1 from public.organization_memberships m
          where m.user_id = nullif(current_setting('app.user_id', true), '')
            and m.role_id = r.id
            and m.active
        )
      )
  )
);

-- Browser clients authenticate with Supabase Auth but do not access business
-- tables through PostgREST. The backend is the only data API.
do $$
declare
  role_name text;
  table_name text;
  protected_tables text[] := array[
    'organizations','permissions','roles','role_permissions','organization_memberships',
    'users','user_presence','activity_events','message_templates','sms_templates',
    'sms_campaigns','sms_campaign_recipients','sms_opt_outs','lead_sheets','leads',
    'lead_contact_identities','lead_documents','email_opt_outs','email_tracking',
    'call_sessions','phone_classifications','mailboxes','mailbox_grants','mail_folders',
    'mail_messages','phone_messages','phone_call_logs','notifications','send_log',
    'sending_policy','wa_engine_state','call_recordings','call_transcripts',
    'cascade_user_settings','lead_cascade_settings','sender_identities','cascade_runs',
    'cascade_attempts','ai_draft_settings','ai_drafts','voice_pending_actions',
    'bridge_keys','rep_sending_controls','api_key_pool_entries','api_key_usage_events',
    'lead_scores','scan_jobs','scan_documents','scan_company_results','scan_field_results'
  ];
begin
  foreach role_name in array array['anon','authenticated'] loop
    if exists (select 1 from pg_roles where rolname = role_name) then
      foreach table_name in array protected_tables loop
        if to_regclass('public.' || table_name) is not null then
          execute format('revoke all on table public.%I from %I', table_name, role_name);
        end if;
      end loop;
    end if;
  end loop;
end $$;

commit;
