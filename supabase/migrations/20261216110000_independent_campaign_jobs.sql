-- Distinct queued jobs may intentionally target the same destination.
-- Primary keys and outbound reservation identity remain unchanged.
DO $$
DECLARE target record;
BEGIN
    FOR target IN
        SELECT c.conrelid::regclass AS relation, c.conname
        FROM pg_constraint c
        WHERE c.contype = 'u'
          AND c.conrelid IN ('public.sms_campaign_recipients'::regclass,
                             'public.email_campaign_recipients'::regclass)
          AND (SELECT array_agg(a.attname::text ORDER BY a.attname::text)
               FROM unnest(c.conkey) AS k(attnum)
               JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum)
              IN (ARRAY['campaign_id', 'phone_number'],
                  ARRAY['campaign_id', 'organization_id', 'phone_number'],
                  ARRAY['campaign_id', 'email_address'],
                  ARRAY['campaign_id', 'email_address', 'organization_id'])
    LOOP
        EXECUTE format('ALTER TABLE %s DROP CONSTRAINT %I', target.relation, target.conname);
    END LOOP;
END $$;
