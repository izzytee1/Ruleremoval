-- Rate-limit automatic WhatsApp profile checks per CRM phone identity.
ALTER TABLE public.lead_contact_identities
  ADD COLUMN IF NOT EXISTS whatsapp_checked_at timestamptz,
  ADD COLUMN IF NOT EXISTS whatsapp_exists boolean;

CREATE INDEX IF NOT EXISTS lead_contact_identities_whatsapp_sweep_idx
  ON public.lead_contact_identities (kind, whatsapp_checked_at, created_at);
