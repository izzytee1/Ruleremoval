-- Email audiences are separate from the existing phone recipient table.
create table public.email_campaigns (
  id varchar(36) primary key,
  name varchar(160) not null,
  owner_user_id varchar(36) not null references public.users(id),
  sender_user_id varchar(36) not null references public.users(id),
  mailbox_id varchar(36) not null references public.mailboxes(id),
  template_id varchar(36) not null references public.message_templates(id),
  state varchar(32) not null default 'draft',
  min_delay_seconds integer not null default 60,
  max_delay_seconds integer not null default 180,
  timezone varchar(64) not null default 'America/New_York',
  start_at timestamptz,
  allowed_weekdays json not null default '[0,1,2,3,4]',
  window_start varchar(5) not null default '09:00',
  window_end varchar(5) not null default '17:00',
  daily_limit_per_rep integer not null default 200,
  campaign_limit integer not null default 1000,
  paused_at timestamptz,
  stopped_at timestamptz,
  completed_at timestamptz,
  created_at timestamptz not null default now(),
  organization_id varchar(36) not null default nullif(current_setting('app.organization_id', true), '') references public.organizations(id)
);
create index ix_email_campaigns_owner_user_id on public.email_campaigns(owner_user_id);
create index ix_email_campaigns_sender_user_id on public.email_campaigns(sender_user_id);
create index ix_email_campaigns_mailbox_id on public.email_campaigns(mailbox_id);
create index ix_email_campaigns_state on public.email_campaigns(state);
create index ix_email_campaigns_organization_id on public.email_campaigns(organization_id);

create table public.email_campaign_recipients (
  id varchar(36) primary key,
  campaign_id varchar(36) not null references public.email_campaigns(id),
  lead_id varchar(64) not null references public.leads(id),
  email_address varchar(320) not null,
  rendered_subject varchar(998) not null,
  rendered_body text not null,
  template_version integer not null default 1,
  status varchar(32) not null default 'pending',
  attempt_count integer not null default 0,
  scheduled_for timestamptz,
  sent_at timestamptz,
  message_id varchar(998),
  failure_reason varchar(500),
  blast_approved boolean not null default false,
  organization_id varchar(36) not null default nullif(current_setting('app.organization_id', true), '') references public.organizations(id),
  constraint uq_email_campaign_recipient_address unique(campaign_id, email_address)
);
create index ix_email_campaign_recipients_campaign_id on public.email_campaign_recipients(campaign_id);
create index ix_email_campaign_recipients_lead_id on public.email_campaign_recipients(lead_id);
create index ix_email_campaign_recipients_email_address on public.email_campaign_recipients(email_address);
create index ix_email_campaign_recipients_status on public.email_campaign_recipients(status);
create index ix_email_campaign_recipients_scheduled_for on public.email_campaign_recipients(scheduled_for);
create index ix_email_campaign_recipients_organization_id on public.email_campaign_recipients(organization_id);

alter table public.email_campaigns enable row level security;
alter table public.email_campaigns force row level security;
create policy tenant_isolation on public.email_campaigns for all
  using (organization_id = nullif(current_setting('app.organization_id', true), ''))
  with check (organization_id = nullif(current_setting('app.organization_id', true), ''));
alter table public.email_campaign_recipients enable row level security;
alter table public.email_campaign_recipients force row level security;
create policy tenant_isolation on public.email_campaign_recipients for all
  using (organization_id = nullif(current_setting('app.organization_id', true), ''))
  with check (organization_id = nullif(current_setting('app.organization_id', true), ''));
do $$
declare role_name text;
begin
  foreach role_name in array array['anon', 'authenticated'] loop
    if exists (select 1 from pg_roles where rolname = role_name) then
      execute format('revoke all on public.email_campaigns, public.email_campaign_recipients from %I', role_name);
    end if;
  end loop;
end $$;
