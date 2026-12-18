-- Store call correlation evidence, not handset data unrelated to CRM calls.
ALTER TABLE public.call_sessions
    ADD COLUMN IF NOT EXISTS native_call_id varchar(8),
    ADD COLUMN IF NOT EXISTS native_bridge_connection_id varchar(64),
    ADD COLUMN IF NOT EXISTS native_observed_at timestamptz,
    ADD COLUMN IF NOT EXISTS native_dial_attempt_id varchar(32);
