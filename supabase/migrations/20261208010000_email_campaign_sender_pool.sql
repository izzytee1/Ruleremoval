-- Persist authorized sender rotation and the actual sender used per recipient.
ALTER TABLE public.email_campaigns
  ADD COLUMN IF NOT EXISTS sender_pool_json jsonb NOT NULL DEFAULT '[]'::jsonb,
  ADD COLUMN IF NOT EXISTS routing_index integer NOT NULL DEFAULT 0;

ALTER TABLE public.email_campaign_recipients
  ADD COLUMN IF NOT EXISTS sender_user_id text NULL,
  ADD COLUMN IF NOT EXISTS sender_mailbox_id text NULL;

CREATE INDEX IF NOT EXISTS email_campaign_recipients_sender_user_idx
  ON public.email_campaign_recipients(sender_user_id);
CREATE INDEX IF NOT EXISTS email_campaign_recipients_sender_mailbox_idx
  ON public.email_campaign_recipients(sender_mailbox_id);
