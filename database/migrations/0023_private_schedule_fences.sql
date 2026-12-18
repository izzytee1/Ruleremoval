-- This is a monotonic opaque rollback fence, not a store for private mail.
CREATE TABLE IF NOT EXISTS public.private_schedule_fences (
    organization_id varchar(36) NOT NULL,
    schedule_digest varchar(64) NOT NULL,
    revision integer NOT NULL CHECK (revision >= 1),
    PRIMARY KEY (organization_id, schedule_digest)
);
ALTER TABLE public.private_schedule_fences ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.private_schedule_fences FORCE ROW LEVEL SECURITY;
CREATE POLICY private_schedule_fence_tenant ON public.private_schedule_fences FOR ALL
    USING (organization_id = nullif(current_setting('app.organization_id', true), ''))
    WITH CHECK (organization_id = nullif(current_setting('app.organization_id', true), ''));

-- Only actively scheduled accounts are checked by the background worker.
ALTER TABLE public.mailboxes ADD COLUMN IF NOT EXISTS private_schedule_enabled boolean NOT NULL DEFAULT false;
CREATE FUNCTION public.aurora_disable_private_mail_schedule() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NOT NEW.enabled OR NULLIF(NEW.password_encrypted, '') IS NULL
       OR NEW.owner_user_id IS DISTINCT FROM OLD.owner_user_id
       OR NEW.email_address IS DISTINCT FROM OLD.email_address
       OR NEW.imap_host IS DISTINCT FROM OLD.imap_host
       OR NEW.login_username IS DISTINCT FROM OLD.login_username THEN
        NEW.private_schedule_enabled := false;
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER aurora_disable_private_mail_schedule BEFORE UPDATE ON public.mailboxes
FOR EACH ROW EXECUTE FUNCTION public.aurora_disable_private_mail_schedule();
