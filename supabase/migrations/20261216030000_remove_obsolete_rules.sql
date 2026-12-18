-- Remove obsolete active rules without altering prior migration history.
ALTER TABLE public.organizations DROP COLUMN IF EXISTS session_idle_timeout_minutes;
ALTER TABLE public.organizations DROP COLUMN IF EXISTS permission_rules;
ALTER TABLE public.organization_memberships DROP COLUMN IF EXISTS permission_rules;
DROP TABLE IF EXISTS public.role_permissions;
DROP TABLE IF EXISTS public.permissions;
DROP TABLE IF EXISTS public.mailbox_grants;
DROP TABLE IF EXISTS public.sending_policy;
DROP TABLE IF EXISTS public.rep_sending_controls;
ALTER TABLE public.sms_campaigns DROP COLUMN IF EXISTS allowed_weekdays, DROP COLUMN IF EXISTS window_start, DROP COLUMN IF EXISTS window_end;
ALTER TABLE public.email_campaigns DROP COLUMN IF EXISTS allowed_weekdays, DROP COLUMN IF EXISTS window_start, DROP COLUMN IF EXISTS window_end;
