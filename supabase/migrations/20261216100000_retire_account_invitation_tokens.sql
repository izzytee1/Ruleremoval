-- Retire the obsolete invitation workflow. Preserve historical metadata; no active token survives.
BEGIN;
ALTER TABLE public.account_invitations DROP COLUMN IF EXISTS token_digest;
COMMIT;
