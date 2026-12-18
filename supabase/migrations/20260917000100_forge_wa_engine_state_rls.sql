-- Matches every other table's RLS convention: only the backend's
-- privileged connection touches this table, so RLS is enabled with no
-- policies, same as sending_policy and the rest.
alter table public.wa_engine_state enable row level security;
alter table public.wa_engine_state force row level security;
