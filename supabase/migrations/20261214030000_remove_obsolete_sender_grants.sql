-- Supersede obsolete sender-access grants without changing migration history.
-- Apply only after backing up and validating the upgraded application.
begin;
drop table if exists public.mailbox_grants;
drop table if exists public.rep_sending_controls;
commit;
