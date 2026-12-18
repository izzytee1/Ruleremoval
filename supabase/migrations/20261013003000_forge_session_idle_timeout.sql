ALTER TABLE public.users
  ADD COLUMN IF NOT EXISTS last_session_activity_at timestamptz;

ALTER TABLE public.organizations
  ADD COLUMN IF NOT EXISTS session_idle_timeout_minutes integer NOT NULL DEFAULT 60,
  ADD CONSTRAINT organizations_session_idle_timeout_minutes_check
    CHECK (session_idle_timeout_minutes BETWEEN 1 AND 1440);
