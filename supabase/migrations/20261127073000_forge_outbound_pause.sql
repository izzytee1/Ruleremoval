-- Tenant-local sending_policy already has forced RLS and a composite tenant key.
alter table public.sending_policy
  add column outbound_paused boolean not null default false;
