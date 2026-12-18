-- Forge CRM authoritative Supabase schema, part 5 of 6.

begin;

CREATE INDEX IF NOT EXISTS ix_mail_messages_in_reply_to ON mail_messages (in_reply_to);

CREATE INDEX IF NOT EXISTS ix_mail_messages_mailbox_id ON mail_messages (mailbox_id);

CREATE INDEX IF NOT EXISTS ix_mail_messages_message_id ON mail_messages (message_id);

CREATE INDEX IF NOT EXISTS ix_mail_messages_received_at ON mail_messages (received_at);

CREATE INDEX IF NOT EXISTS ix_mail_messages_sent_at ON mail_messages (sent_at);

CREATE INDEX IF NOT EXISTS ix_sms_campaigns_owner_user_id ON sms_campaigns (owner_user_id);

CREATE INDEX IF NOT EXISTS ix_sms_campaigns_state ON sms_campaigns (state);

CREATE UNIQUE INDEX IF NOT EXISTS ix_call_recordings_call_session_id ON call_recordings (call_session_id);

CREATE INDEX IF NOT EXISTS ix_call_recordings_transcript_state ON call_recordings (transcript_state);

CREATE INDEX IF NOT EXISTS ix_sms_campaign_recipients_campaign_id ON sms_campaign_recipients (campaign_id);

CREATE INDEX IF NOT EXISTS ix_sms_campaign_recipients_device_id ON sms_campaign_recipients (device_id);

CREATE INDEX IF NOT EXISTS ix_sms_campaign_recipients_lead_id ON sms_campaign_recipients (lead_id);

CREATE INDEX IF NOT EXISTS ix_sms_campaign_recipients_phone_number ON sms_campaign_recipients (phone_number);

CREATE INDEX IF NOT EXISTS ix_sms_campaign_recipients_scheduled_for ON sms_campaign_recipients (scheduled_for);

CREATE INDEX IF NOT EXISTS ix_sms_campaign_recipients_sent_at ON sms_campaign_recipients (sent_at);

CREATE INDEX IF NOT EXISTS ix_sms_campaign_recipients_status ON sms_campaign_recipients (status);

CREATE UNIQUE INDEX IF NOT EXISTS ix_call_transcripts_recording_id ON call_transcripts (recording_id);

alter table public."phone_classifications" enable row level security;

alter table public."phone_classifications" force row level security;

alter table public."sms_opt_outs" enable row level security;

alter table public."sms_opt_outs" force row level security;

alter table public."sms_templates" enable row level security;

alter table public."sms_templates" force row level security;

alter table public."team_conversations" enable row level security;

alter table public."team_conversations" force row level security;

alter table public."users" enable row level security;

alter table public."users" force row level security;

alter table public."activity_events" enable row level security;

alter table public."activity_events" force row level security;

alter table public."lead_sheets" enable row level security;

alter table public."lead_sheets" force row level security;

alter table public."leads" enable row level security;

alter table public."leads" force row level security;

alter table public."mailboxes" enable row level security;

alter table public."mailboxes" force row level security;

alter table public."sessions" enable row level security;

alter table public."sessions" force row level security;

alter table public."team_conversation_members" enable row level security;

alter table public."team_conversation_members" force row level security;

alter table public."team_messages" enable row level security;

alter table public."team_messages" force row level security;

alter table public."user_presence" enable row level security;

alter table public."user_presence" force row level security;

alter table public."email_opt_outs" enable row level security;

alter table public."email_opt_outs" force row level security;

alter table public."email_tracking" enable row level security;

alter table public."email_tracking" force row level security;

alter table public."lead_contact_identities" enable row level security;

alter table public."lead_contact_identities" force row level security;

alter table public."mail_folders" enable row level security;

alter table public."mail_folders" force row level security;

alter table public."lead_documents" enable row level security;

alter table public."lead_documents" force row level security;

alter table public."call_sessions" enable row level security;

alter table public."call_sessions" force row level security;

alter table public."mail_messages" enable row level security;

alter table public."mail_messages" force row level security;

alter table public."sms_campaigns" enable row level security;

alter table public."sms_campaigns" force row level security;

alter table public."call_recordings" enable row level security;

alter table public."call_recordings" force row level security;

alter table public."sms_campaign_recipients" enable row level security;

commit;
