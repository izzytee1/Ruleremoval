insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values (
  'forge-documents',
  'forge-documents',
  false,
  50331648,
  array['application/pdf']::text[]
)
on conflict (id) do update
set
  public = excluded.public,
  file_size_limit = excluded.file_size_limit,
  allowed_mime_types = excluded.allowed_mime_types;
