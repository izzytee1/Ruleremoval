-- Per-rep PC bridges (each rep's own WhatsApp / phone engine connects to the
-- relay as that rep), owner's per-rep sending switches, and WhatsApp blasts.

CREATE TABLE IF NOT EXISTS public.bridge_keys (
  id VARCHAR(36) PRIMARY KEY,
  user_id VARCHAR(36) NOT NULL REFERENCES public.users(id),
  kind VARCHAR(16) NOT NULL,
  key_hash VARCHAR(64) NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_seen_at TIMESTAMPTZ,
  revoked_at TIMESTAMPTZ,
  CONSTRAINT bridge_keys_kind_key_hash_key UNIQUE (kind, key_hash)
);
CREATE INDEX IF NOT EXISTS ix_bridge_keys_user_id ON public.bridge_keys (user_id);
CREATE INDEX IF NOT EXISTS ix_bridge_keys_kind ON public.bridge_keys (kind);
CREATE INDEX IF NOT EXISTS ix_bridge_keys_key_hash ON public.bridge_keys (key_hash);

CREATE TABLE IF NOT EXISTS public.rep_sending_controls (
  user_id VARCHAR(36) PRIMARY KEY REFERENCES public.users(id),
  sms_enabled BOOLEAN NOT NULL DEFAULT true,
  whatsapp_enabled BOOLEAN NOT NULL DEFAULT true,
  blasts_enabled BOOLEAN NOT NULL DEFAULT true,
  updated_by_user_id VARCHAR(36) REFERENCES public.users(id),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE public.sms_campaigns ADD COLUMN IF NOT EXISTS channel VARCHAR(16) NOT NULL DEFAULT 'sms';

-- Backend-only tables, same RLS convention as the rest.
ALTER TABLE public.bridge_keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.bridge_keys FORCE ROW LEVEL SECURITY;
ALTER TABLE public.rep_sending_controls ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.rep_sending_controls FORCE ROW LEVEL SECURITY;
