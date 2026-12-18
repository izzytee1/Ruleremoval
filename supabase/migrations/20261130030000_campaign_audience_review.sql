-- A prior draft or historical paused campaign is not presumed reviewed.
BEGIN;
ALTER TABLE public.sms_campaigns ADD COLUMN audience_reviewed boolean NOT NULL DEFAULT false;
ALTER TABLE public.email_campaigns ADD COLUMN audience_reviewed boolean NOT NULL DEFAULT false;
COMMIT;
