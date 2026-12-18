-- Nothing detected a bad email address before this: a hard bounce or a
-- "no such recipient" rejection at send time both just vanished, and the
-- CRM kept trying the same dead address forever. This adds the tracking an
-- invalid address needs — flagged, never deleted, so the lead's history
-- stays intact and a rep can see it was tried.
ALTER TABLE public.lead_contact_identities
  ADD COLUMN IF NOT EXISTS invalid BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS invalid_reason TEXT,
  ADD COLUMN IF NOT EXISTS invalid_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS lead_contact_identities_invalid_idx ON public.lead_contact_identities (invalid);

-- Bounce details captured while the raw message is still in hand (the
-- structured delivery-status part is not part of body_text/body_html, so it
-- has to be pulled out at fetch time or it's gone for good).
ALTER TABLE public.mail_messages
  ADD COLUMN IF NOT EXISTS bounce_json JSONB;
