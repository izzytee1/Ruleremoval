-- Preserve planned envelope identity before dispatch; no historical guesses.
ALTER TABLE public.outbound_reservations
    ADD COLUMN IF NOT EXISTS sender_user_id varchar(36),
    ADD COLUMN IF NOT EXISTS sender_mailbox_id varchar(36),
    ADD COLUMN IF NOT EXISTS provider_message_id varchar(998);
