BEGIN;
-- Preserve user IDs, memberships, passwords and role IDs; rename the role only.
ALTER TABLE public.roles DROP CONSTRAINT ck_role_system_name;
ALTER TABLE public.users DROP CONSTRAINT ck_users_owner_rep_role;
UPDATE public.roles SET system_name = 'owner' WHERE system_name = 'owner';
UPDATE public.users SET role = 'owner', token_version = token_version + 1 WHERE role = 'owner';
ALTER TABLE public.roles ADD CONSTRAINT ck_role_system_name CHECK (system_name IN ('owner','rep'));
ALTER TABLE public.users ADD CONSTRAINT ck_users_owner_rep_role CHECK (role IN ('owner','rep'));
-- Retire old request passwords/codes; preserve previous activity audit records.
DELETE FROM public.notifications WHERE kind = 'account_invitation';
DELETE FROM public.account_invitations;
ALTER TABLE public.account_invitations DROP COLUMN kind, DROP COLUMN username, DROP COLUMN email,
 DROP COLUMN display_name, DROP COLUMN password_hash, DROP COLUMN receipt_digest,
 DROP COLUMN target_user_id, DROP COLUMN target_version, DROP COLUMN status,
 DROP COLUMN decided_at, DROP COLUMN decided_by;
ALTER TABLE public.account_invitations ADD COLUMN user_id varchar(36) NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
 ADD COLUMN token_digest varchar(64), ADD COLUMN token_version integer NOT NULL,
 ADD COLUMN expires_at timestamptz NOT NULL, ADD COLUMN consumed_at timestamptz;
ALTER TABLE public.account_invitations ADD CONSTRAINT uq_invitation_member UNIQUE (organization_id,user_id);
CREATE INDEX ix_account_invitations_user_id ON public.account_invitations(user_id);
-- Existing forced RLS policy and table grants are retained on the same table.
COMMIT;
