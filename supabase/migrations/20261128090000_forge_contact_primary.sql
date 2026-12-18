ALTER TABLE public.lead_contact_identities
    ADD COLUMN IF NOT EXISTS is_primary boolean NOT NULL DEFAULT false;

-- Keep the oldest stored contact as the initial primary for each lead and kind.
WITH ranked AS (
    SELECT id, row_number() OVER (PARTITION BY lead_id, kind ORDER BY created_at, id) AS position
    FROM public.lead_contact_identities
)
UPDATE public.lead_contact_identities AS contact
SET is_primary = true
FROM ranked
WHERE contact.id = ranked.id AND ranked.position = 1
  AND NOT EXISTS (
      SELECT 1 FROM public.lead_contact_identities AS selected
      WHERE selected.lead_id = contact.lead_id AND selected.kind = contact.kind AND selected.is_primary
  );
