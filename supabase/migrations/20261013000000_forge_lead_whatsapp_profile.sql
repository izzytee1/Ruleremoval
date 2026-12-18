begin;
set local search_path to public;
alter table public.leads add column if not exists whatsapp_profile_json json not null default '{}'::json;
commit;
