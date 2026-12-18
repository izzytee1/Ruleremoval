-- Keep phone acknowledgment time distinct from confirmed sent time.
-- Do not infer timestamps for historical records without evidence.
ALTER TABLE public.sms_campaign_recipients
    ADD COLUMN IF NOT EXISTS accepted_at timestamptz;
