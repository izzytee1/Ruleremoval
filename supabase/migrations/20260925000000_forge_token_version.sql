-- Apply before deploying the backend. Tokens issued before this change expire.
ALTER TABLE public.users ADD COLUMN IF NOT EXISTS token_version integer NOT NULL DEFAULT 0;

-- Protect password changes outside SQLAlchemy as well.
CREATE OR REPLACE FUNCTION public.forge_revoke_password_sessions()
RETURNS trigger LANGUAGE plpgsql SET search_path = public AS $$
BEGIN
  IF NEW.password_hash IS DISTINCT FROM OLD.password_hash THEN
    NEW.token_version := OLD.token_version + 1;
  END IF;
  RETURN NEW;
END;
$$;
DROP TRIGGER IF EXISTS forge_revoke_password_sessions ON public.users;
CREATE TRIGGER forge_revoke_password_sessions
BEFORE UPDATE OF password_hash ON public.users
FOR EACH ROW EXECUTE FUNCTION public.forge_revoke_password_sessions();
