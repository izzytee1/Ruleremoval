alter table public.scan_documents add column if not exists object_key text unique;
alter table public.scan_documents add column if not exists storage_backend text;
alter table public.scan_documents add column if not exists size_bytes integer not null default 0;
