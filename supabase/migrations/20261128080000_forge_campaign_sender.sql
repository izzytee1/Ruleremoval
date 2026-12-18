-- The campaign owner manages the campaign; its selected sender owns the outbound bridge.
-- Null preserves existing sender behavior for previously created campaigns.
ALTER TABLE public.sms_campaigns ADD COLUMN IF NOT EXISTS sender_user_id varchar(36) REFERENCES public.users(id);
CREATE INDEX IF NOT EXISTS ix_sms_campaigns_sender_user_id ON public.sms_campaigns(sender_user_id);
