-- forge-documents was PDF-only, which Supabase Storage enforces server-side
-- regardless of what the backend sends. That silently broke the PC
-- screenshot tool and the iPhone screenshot Shortcut, both of which upload
-- PNGs to this same bucket via POST /leads/{id}/documents — a real gap,
-- not just a hypothetical one, caught while reviewing this endpoint's
-- content-type handling for a security finding. Widening to match the
-- application-level allowlist added alongside this
-- (LEAD_DOCUMENT_ALLOWED_CONTENT_TYPES in api/router.py).
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values (
  'forge-documents',
  'forge-documents',
  false,
  50331648,
  array['application/pdf', 'image/png', 'image/jpeg', 'image/webp']::text[]
)
on conflict (id) do update
set
  public = excluded.public,
  file_size_limit = excluded.file_size_limit,
  allowed_mime_types = excluded.allowed_mime_types;
