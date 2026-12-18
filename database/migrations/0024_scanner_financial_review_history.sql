-- Historical statement values overwritten before this migration are not inferred.
ALTER TABLE public.scan_company_results
    ADD COLUMN IF NOT EXISTS financial_review_history_json json NOT NULL DEFAULT '[]'::json;
