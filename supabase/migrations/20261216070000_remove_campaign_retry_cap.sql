-- Remove obsolete automatic preflight retry configuration. Preserve recipient history.
ALTER TABLE public.sms_campaigns DROP COLUMN IF EXISTS max_retries;
