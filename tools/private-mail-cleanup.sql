-- CHAT 2 CANDIDATE: offline maintenance only. No provider operations.
-- Review counts first. Explicitly supply organization_id and comma-separated reviewed mailbox IDs.
-- psql -X -v ON_ERROR_STOP=1 -v organization_id=... -v approved_mailbox_ids=... -f tools/private-mail-cleanup.sql
-- Defaults to dry run. Only after review: add -v apply=true. Run against disposable synthetic DB first.
\set ON_ERROR_STOP on
\if :{?apply}
\else
\set apply false
\endif
begin;
set local row_security = off; -- raises instead of silently filtering if maintenance role lacks authority
create temporary table approved_private_mailboxes on commit drop as
select id, organization_id from public.mailboxes
where organization_id = :'organization_id'
  and id = any(string_to_array(:'approved_mailbox_ids', ','))
  and not public.aurora_company_mailbox(email_address);

-- Return counts only; no message content, addresses, provider secrets, or subject lines.
select 'approved private mailboxes' as category, count(*) from approved_private_mailboxes
union all select 'messages with matching folder', count(*) from public.mail_messages m
join approved_private_mailboxes b on (m.organization_id, m.mailbox_id) = (b.organization_id,b.id)
join public.mail_folders f on (m.organization_id,m.folder_id,m.mailbox_id) = (f.organization_id,f.id,f.mailbox_id)
union all select 'ambiguous folder association (manual review)', count(*) from public.mail_messages m
join approved_private_mailboxes b on (m.organization_id,m.mailbox_id)=(b.organization_id,b.id)
where not exists (select 1 from public.mail_folders f where (m.organization_id,m.folder_id,m.mailbox_id)=(f.organization_id,f.id,f.mailbox_id))
union all select 'private folders', count(*) from public.mail_folders f join approved_private_mailboxes b
on (f.organization_id,f.mailbox_id)=(b.organization_id,b.id)
union all select 'attributed email activity', count(*) from public.activity_events e join approved_private_mailboxes b
on e.organization_id=b.organization_id and e.metadata_json->>'mailbox_id'=b.id
where e.event_type like 'email\_%' escape '\' or e.event_type like 'mailbox\_%' escape '\'
union all select 'attributed email notifications', count(*) from public.notifications n join approved_private_mailboxes b
on n.organization_id=b.organization_id and n.metadata_json->>'mailbox_id'=b.id where n.channel='email'
union all select 'attributed send log', count(*) from public.send_log s join approved_private_mailboxes b
on (s.organization_id,s.mailbox_id)=(b.organization_id,b.id) where s.channel='email'
union all select 'tracking candidates (manual review)', count(*) from public.email_tracking t where exists (
select 1 from public.mail_messages m join approved_private_mailboxes b on (m.organization_id,m.mailbox_id)=(b.organization_id,b.id)
where m.organization_id=t.organization_id and m.message_id=t.message_id)
union all select 'legacy campaign primary mailbox (manual review)', count(*) from public.email_campaigns c
join approved_private_mailboxes b on (c.organization_id,c.mailbox_id)=(b.organization_id,b.id);

\if :apply
-- Offline, after explicit approval of exact mailbox attribution and derived-record review.
delete from public.activity_events e using approved_private_mailboxes b where e.organization_id=b.organization_id
and e.metadata_json->>'mailbox_id'=b.id
and (e.event_type like 'email\_%' escape '\' or e.event_type like 'mailbox\_%' escape '\');
delete from public.notifications n using approved_private_mailboxes b where n.organization_id=b.organization_id
and n.metadata_json->>'mailbox_id'=b.id and n.channel='email';
delete from public.send_log s using approved_private_mailboxes b where (s.organization_id,s.mailbox_id)=(b.organization_id,b.id) and s.channel='email';
delete from public.mail_messages m using approved_private_mailboxes b, public.mail_folders f
where (m.organization_id,m.mailbox_id)=(b.organization_id,b.id)
and (m.organization_id,m.folder_id,m.mailbox_id)=(f.organization_id,f.id,f.mailbox_id);
delete from public.mail_folders f using approved_private_mailboxes b where (f.organization_id,f.mailbox_id)=(b.organization_id,b.id)
and not exists (select 1 from public.mail_messages m where m.folder_id=f.id);
update public.mailboxes m set last_sync_at=null,last_sync_error=null from approved_private_mailboxes b
where (m.organization_id,m.id)=(b.organization_id,b.id);
commit;
\else
rollback;
\endif
