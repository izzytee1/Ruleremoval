create table if not exists public.scan_jobs (
  id text primary key, created_by_user_id text not null references public.users(id), status text not null default 'created',
  total_files integer not null default 0, pdf_files integer not null default 0, application_files integer not null default 0,
  statement_files integer not null default 0, ocr_files integer not null default 0, failures integer not null default 0,
  warnings integer not null default 0, companies_found integer not null default 0, settings_json jsonb not null default '{}'::jsonb,
  error_text text not null default '', created_at timestamptz not null default now(), started_at timestamptz,
  completed_at timestamptz, committed_at timestamptz
);
create index if not exists ix_scan_jobs_status on public.scan_jobs(status);
create index if not exists ix_scan_jobs_created_by_user_id on public.scan_jobs(created_by_user_id);

create table if not exists public.scan_documents (
  id text primary key, scan_job_id text not null references public.scan_jobs(id) on delete cascade,
  lead_document_id text references public.lead_documents(id), source_id text not null, original_filename text not null,
  display_filename text not null default '', document_type text not null default 'unknown', statement_month text,
  mime_type text not null default 'application/pdf', page_count integer, sha256 text not null,
  extraction_status text not null default 'pending', ocr_status text not null default 'not_needed',
  association_status text not null default 'pending', company_key text not null default '', warnings_json jsonb not null default '[]'::jsonb,
  created_at timestamptz not null default now(), unique(scan_job_id, source_id)
);
create index if not exists ix_scan_documents_job on public.scan_documents(scan_job_id);
create index if not exists ix_scan_documents_sha256 on public.scan_documents(sha256);

create table if not exists public.scan_company_results (
  id text primary key, scan_job_id text not null references public.scan_jobs(id) on delete cascade, company_key text not null,
  company_name text not null default '', dba text not null default '', staged_data_json jsonb not null default '{}'::jsonb,
  contacts_json jsonb not null default '[]'::jsonb, statements_json jsonb not null default '[]'::jsonb, score integer not null default 0,
  needs_review boolean not null default false, review_reasons_json jsonb not null default '[]'::jsonb,
  lead_id text references public.leads(id), committed boolean not null default false, created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(), unique(scan_job_id, company_key)
);
create index if not exists ix_scan_company_results_job on public.scan_company_results(scan_job_id);

create table if not exists public.scan_field_results (
  id text primary key, scan_company_result_id text not null references public.scan_company_results(id) on delete cascade,
  field_name text not null, value_text text not null default '', value_number double precision, source_type text not null default '',
  source_document_id text references public.scan_documents(id), extraction_method text not null default 'native_pdf', confidence double precision,
  state text not null default 'found', selected boolean not null default true, created_at timestamptz not null default now()
);
create index if not exists ix_scan_field_results_company on public.scan_field_results(scan_company_result_id);
create index if not exists ix_scan_field_results_field on public.scan_field_results(field_name);
