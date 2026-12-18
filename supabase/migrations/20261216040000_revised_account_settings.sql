-- New installations default to shared owner leads; preserve prior explicit privacy state on upgrade.
ALTER TABLE public.organizations RENAME COLUMN share_owner_leads TO owner_leads_private;
UPDATE public.organizations SET owner_leads_private = NOT owner_leads_private;
ALTER TABLE public.organizations ALTER COLUMN owner_leads_private SET DEFAULT false;
ALTER TABLE public.organization_memberships ADD COLUMN personal_email_allowed boolean NOT NULL DEFAULT false;
-- Existing personal connections cannot remain active under the new default-off policy.
-- Apply with the migration administrator, not a representative session.
UPDATE public.mailboxes SET enabled=false, password_encrypted='', login_username='', last_sync_at=NULL, last_sync_error=NULL, sync_state='not_configured'
WHERE NOT public.aurora_company_mailbox(email_address);
