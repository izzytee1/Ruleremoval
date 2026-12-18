-- Retire the separate saved-audience approval. Individual campaign controls remain.
ALTER TABLE public.sms_campaigns DROP COLUMN IF EXISTS audience_reviewed;
ALTER TABLE public.email_campaigns DROP COLUMN IF EXISTS audience_reviewed;
