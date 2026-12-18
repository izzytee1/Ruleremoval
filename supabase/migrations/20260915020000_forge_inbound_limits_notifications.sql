-- Inbound texts and email replies had nowhere to land and nothing to file
-- them against a lead; outbound sending had no shared budget, so a campaign
-- and a one-off send each counted separately and neither knew about the
-- other. This adds the storage those need.

-- Texts pulled off a connected phone. Unique on (device, handle) so the
-- poller can run as often as it likes without re-filing the same message.
CREATE TABLE IF NOT EXISTS public.phone_messages (
  id TEXT PRIMARY KEY,
  device_id TEXT NOT NULL,
  remote_handle TEXT NOT NULL,
  folder TEXT NOT NULL DEFAULT 'Inbox',
  direction TEXT NOT NULL DEFAULT 'inbound',
  phone_number TEXT NOT NULL,
  body TEXT NOT NULL DEFAULT '',
  occurred_at TIMESTAMPTZ,
  imported_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  lead_id TEXT,
  inbound_processed_at TIMESTAMPTZ,
  UNIQUE (device_id, remote_handle)
);
CREATE INDEX IF NOT EXISTS phone_messages_device_idx ON public.phone_messages (device_id);
CREATE INDEX IF NOT EXISTS phone_messages_phone_idx ON public.phone_messages (phone_number);
CREATE INDEX IF NOT EXISTS phone_messages_unprocessed_idx ON public.phone_messages (inbound_processed_at);

-- Email replies get the same two columns so the matcher can find the ones it
-- has not looked at yet.
ALTER TABLE public.mail_messages
  ADD COLUMN IF NOT EXISTS lead_id TEXT,
  ADD COLUMN IF NOT EXISTS inbound_processed_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS mail_messages_unprocessed_idx ON public.mail_messages (inbound_processed_at);

CREATE TABLE IF NOT EXISTS public.notifications (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES public.users (id),
  kind TEXT NOT NULL,
  title TEXT NOT NULL,
  body TEXT NOT NULL DEFAULT '',
  channel TEXT,
  lead_id TEXT,
  metadata_json JSONB NOT NULL DEFAULT '{}'::jsonb,
  read_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS notifications_user_unread_idx ON public.notifications (user_id, read_at);

-- One row per successful outbound message, whatever sent it.
CREATE TABLE IF NOT EXISTS public.send_log (
  id TEXT PRIMARY KEY,
  channel TEXT NOT NULL,
  user_id TEXT NOT NULL REFERENCES public.users (id),
  lead_id TEXT,
  destination TEXT NOT NULL,
  device_id TEXT,
  mailbox_id TEXT,
  is_blast BOOLEAN NOT NULL DEFAULT FALSE,
  sent_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS send_log_device_day_idx ON public.send_log (device_id, sent_at);
CREATE INDEX IF NOT EXISTS send_log_mailbox_day_idx ON public.send_log (mailbox_id, sent_at);
CREATE INDEX IF NOT EXISTS send_log_lead_idx ON public.send_log (lead_id, channel, sent_at);

-- owner's guardrails. Single row; the defaults are the conservative starting
-- point, raised from the CRM once a domain and numbers have a track record.
CREATE TABLE IF NOT EXISTS public.sending_policy (
  id TEXT PRIMARY KEY DEFAULT 'default',
  sms_daily_limit_per_device INTEGER NOT NULL DEFAULT 100,
  email_daily_limit_per_mailbox INTEGER NOT NULL DEFAULT 200,
  lead_cooldown_hours INTEGER NOT NULL DEFAULT 4,
  blast_repeat_hours INTEGER NOT NULL DEFAULT 24,
  sms_blast_approval_required BOOLEAN NOT NULL DEFAULT TRUE,
  email_blast_approval_required BOOLEAN NOT NULL DEFAULT TRUE,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO public.sending_policy (id) VALUES ('default') ON CONFLICT (id) DO NOTHING;

-- owner controls who may send from which address.
CREATE TABLE IF NOT EXISTS public.mailbox_grants (
  mailbox_id TEXT NOT NULL REFERENCES public.mailboxes (id),
  user_id TEXT NOT NULL REFERENCES public.users (id),
  granted_by_user_id TEXT NOT NULL REFERENCES public.users (id),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (mailbox_id, user_id)
);

-- A mailbox owner adds purely to send from is never polled for incoming mail.
ALTER TABLE public.mailboxes
  ADD COLUMN IF NOT EXISTS send_only BOOLEAN NOT NULL DEFAULT FALSE;

-- owner waiving the repeat-blast hold for one campaign recipient.
ALTER TABLE public.sms_campaign_recipients
  ADD COLUMN IF NOT EXISTS blast_approved BOOLEAN NOT NULL DEFAULT FALSE;
