-- Team Chat is intentionally browser-local (IndexedDB).
-- Remove the legacy server persistence path without rewriting migration history.
begin;

delete from storage.objects where bucket_id = 'forge-team';
delete from storage.buckets where id = 'forge-team';

drop table if exists public.team_message_attachments cascade;
drop table if exists public.team_messages cascade;
drop table if exists public.team_conversation_members cascade;
drop table if exists public.team_conversations cascade;

commit;
