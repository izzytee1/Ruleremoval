-- CHAT 2 candidate. Restrictive policies add to (never replace) tenant isolation.
-- Legacy rows stay quarantined until separately authorized maintenance.
begin;
create function public.aurora_company_mailbox(address text) returns boolean
language sql immutable strict security invoker set search_path = pg_catalog
as $$ select lower(btrim(address)) like '%@scottdaleinvestments.com'
    and length(btrim(address)) - length(replace(btrim(address), '@', '')) = 1
    and length(btrim(address)) > length('@scottdaleinvestments.com') $$;

create policy aurora_mailbox_privacy on public.mailboxes as restrictive for all
using (public.aurora_company_mailbox(email_address) or owner_user_id = nullif(current_setting('app.user_id', true), ''))
with check (public.aurora_company_mailbox(email_address) or owner_user_id = nullif(current_setting('app.user_id', true), ''));

create policy aurora_company_folder_storage on public.mail_folders as restrictive for all
using (exists (select 1 from public.mailboxes b where b.id = mail_folders.mailbox_id
    and b.organization_id = mail_folders.organization_id and public.aurora_company_mailbox(b.email_address)))
with check (exists (select 1 from public.mailboxes b where b.id = mail_folders.mailbox_id
    and b.organization_id = mail_folders.organization_id and public.aurora_company_mailbox(b.email_address)));

create policy aurora_company_message_storage on public.mail_messages as restrictive for all
using (exists (select 1 from public.mail_folders f where f.id = mail_messages.folder_id
    and f.mailbox_id = mail_messages.mailbox_id and f.organization_id = mail_messages.organization_id))
with check (exists (select 1 from public.mail_folders f where f.id = mail_messages.folder_id
    and f.mailbox_id = mail_messages.mailbox_id and f.organization_id = mail_messages.organization_id));
commit;
