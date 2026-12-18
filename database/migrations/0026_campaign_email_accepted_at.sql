-- SMTP acceptance is distinct from provider Sent evidence. No historical backfill.
ALTER TABLE public.email_campaign_recipients
    ADD COLUMN IF NOT EXISTS accepted_at timestamptz;
