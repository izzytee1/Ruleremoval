-- Forge CRM authoritative Supabase schema, part 6 of 6.

begin;

alter table public."sms_campaign_recipients" force row level security;

alter table public."call_transcripts" enable row level security;

alter table public."call_transcripts" force row level security;

commit;
