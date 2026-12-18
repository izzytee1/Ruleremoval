-- Mailboxes could previously only be created by owner by hand, pointed at one
-- shared IONOS SMTP account configured in the environment (FORGE_SMTP_*).
-- There was no IMAP anywhere: nothing ever fetched incoming mail, and every
-- provider that wasn't that one IONOS account was unsupported. This adds
-- the columns a rep's own connect-with-email-and-password flow needs: real
-- per-mailbox IMAP/SMTP settings (auto-detected, not just IONOS) and an
-- encrypted copy of their password so the backend can keep syncing without
-- asking again. initial_sync_days moves from 20 to 10 days, per how far
-- back a first connect should pull.
ALTER TABLE public.mailboxes
  ALTER COLUMN initial_sync_days SET DEFAULT 10,
  ADD COLUMN IF NOT EXISTS last_sync_error TEXT,
  ADD COLUMN IF NOT EXISTS provider_label TEXT NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS login_username TEXT NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS password_encrypted TEXT NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS imap_host TEXT NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS imap_port INTEGER NOT NULL DEFAULT 993,
  ADD COLUMN IF NOT EXISTS imap_use_ssl BOOLEAN NOT NULL DEFAULT TRUE,
  ADD COLUMN IF NOT EXISTS smtp_host TEXT NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS smtp_port INTEGER NOT NULL DEFAULT 587,
  ADD COLUMN IF NOT EXISTS smtp_use_tls BOOLEAN NOT NULL DEFAULT TRUE;
