-- The 2026-09-15 inbound/limits/notifications migration added five tables
-- without RLS, unlike every other table in this schema (parts 5/6 enable +
-- force RLS with no policies, since only the backend's privileged
-- service-role/direct-Postgres connection ever touches these tables).
-- Matching that existing convention here; the backend is unaffected because
-- RLS never applies to the table owner or the service_role.
begin;

alter table public.phone_messages enable row level security;
alter table public.phone_messages force row level security;

alter table public.notifications enable row level security;
alter table public.notifications force row level security;

alter table public.send_log enable row level security;
alter table public.send_log force row level security;

alter table public.sending_policy enable row level security;
alter table public.sending_policy force row level security;

alter table public.mailbox_grants enable row level security;
alter table public.mailbox_grants force row level security;

commit;
