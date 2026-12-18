-- Old rows have no authenticated actor evidence. Do not backfill.
ALTER TABLE public.phone_messages
    ADD COLUMN IF NOT EXISTS sent_evidence_actor_id varchar(36)
    REFERENCES public.users(id) ON DELETE SET NULL;
