-- Tracks how far POST /wa/refresh-inbound has read wa-engine's inbox, so a
-- backend restart doesn't refetch (and re-file, duplicating activity events
-- and notes) every message wa-engine still has buffered in memory.
CREATE TABLE IF NOT EXISTS public.wa_engine_state (
  id TEXT PRIMARY KEY DEFAULT 'default',
  last_polled_at TIMESTAMPTZ NOT NULL DEFAULT '1970-01-01T00:00:00Z'
);
INSERT INTO public.wa_engine_state (id) VALUES ('default') ON CONFLICT (id) DO NOTHING;
