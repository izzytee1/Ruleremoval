-- Forge CRM authoritative Supabase schema, part 4 of 6.

begin;

CREATE INDEX IF NOT EXISTS ix_leads_do_not_engage ON leads (do_not_engage);

CREATE UNIQUE INDEX IF NOT EXISTS ix_leads_external_id ON leads (external_id);

CREATE INDEX IF NOT EXISTS ix_leads_favorite ON leads (favorite);

CREATE INDEX IF NOT EXISTS ix_leads_followup_at ON leads (followup_at);

CREATE INDEX IF NOT EXISTS ix_leads_last_activity_at ON leads (last_activity_at);

CREATE INDEX IF NOT EXISTS ix_leads_owner_user_id ON leads (owner_user_id);

CREATE INDEX IF NOT EXISTS ix_leads_sheet_name ON leads (sheet_name);

CREATE INDEX IF NOT EXISTS ix_leads_status ON leads (status);

CREATE INDEX IF NOT EXISTS ix_leads_unsubscribed ON leads (unsubscribed);

CREATE INDEX IF NOT EXISTS ix_leads_updated_at ON leads (updated_at);

CREATE UNIQUE INDEX IF NOT EXISTS ix_mailboxes_email_address ON mailboxes (email_address);

CREATE INDEX IF NOT EXISTS ix_mailboxes_last_sync_at ON mailboxes (last_sync_at);

CREATE INDEX IF NOT EXISTS ix_mailboxes_owner_user_id ON mailboxes (owner_user_id);

CREATE INDEX IF NOT EXISTS ix_mailboxes_sync_state ON mailboxes (sync_state);

CREATE INDEX IF NOT EXISTS ix_sessions_expires_at ON sessions (expires_at);

CREATE INDEX IF NOT EXISTS ix_sessions_user_id ON sessions (user_id);

CREATE INDEX IF NOT EXISTS ix_team_messages_conversation_id ON team_messages (conversation_id);

CREATE INDEX IF NOT EXISTS ix_team_messages_sender_user_id ON team_messages (sender_user_id);

CREATE INDEX IF NOT EXISTS ix_team_messages_sent_at ON team_messages (sent_at);

CREATE INDEX IF NOT EXISTS ix_user_presence_last_heartbeat_at ON user_presence (last_heartbeat_at);

CREATE INDEX IF NOT EXISTS ix_email_opt_outs_lead_id ON email_opt_outs (lead_id);

CREATE INDEX IF NOT EXISTS ix_email_tracking_first_opened_at ON email_tracking (first_opened_at);

CREATE INDEX IF NOT EXISTS ix_email_tracking_last_opened_at ON email_tracking (last_opened_at);

CREATE INDEX IF NOT EXISTS ix_email_tracking_lead_id ON email_tracking (lead_id);

CREATE INDEX IF NOT EXISTS ix_email_tracking_message_id ON email_tracking (message_id);

CREATE INDEX IF NOT EXISTS ix_email_tracking_recipient_email ON email_tracking (recipient_email);

CREATE INDEX IF NOT EXISTS ix_lead_contact_identities_kind ON lead_contact_identities (kind);

CREATE INDEX IF NOT EXISTS ix_lead_contact_identities_lead_id ON lead_contact_identities (lead_id);

CREATE INDEX IF NOT EXISTS ix_lead_contact_identities_normalized_value ON lead_contact_identities (normalized_value);

CREATE INDEX IF NOT EXISTS ix_mail_folders_mailbox_id ON mail_folders (mailbox_id);

CREATE INDEX IF NOT EXISTS ix_lead_documents_category ON lead_documents (category);

CREATE INDEX IF NOT EXISTS ix_lead_documents_created_at ON lead_documents (created_at);

CREATE INDEX IF NOT EXISTS ix_lead_documents_deleted_at ON lead_documents (deleted_at);

CREATE INDEX IF NOT EXISTS ix_lead_documents_lead_id ON lead_documents (lead_id);

CREATE INDEX IF NOT EXISTS ix_lead_documents_sha256 ON lead_documents (sha256);

CREATE INDEX IF NOT EXISTS ix_lead_documents_statement_month ON lead_documents (statement_month);

CREATE INDEX IF NOT EXISTS ix_lead_documents_uploaded_by_user_id ON lead_documents (uploaded_by_user_id);

CREATE INDEX IF NOT EXISTS ix_call_sessions_device_id ON call_sessions (device_id);

CREATE INDEX IF NOT EXISTS ix_call_sessions_lead_id ON call_sessions (lead_id);

CREATE INDEX IF NOT EXISTS ix_call_sessions_state ON call_sessions (state);

CREATE INDEX IF NOT EXISTS ix_call_sessions_user_id ON call_sessions (user_id);

CREATE INDEX IF NOT EXISTS ix_mail_messages_folder_id ON mail_messages (folder_id);

CREATE INDEX IF NOT EXISTS ix_mail_messages_imported_at ON mail_messages (imported_at);

commit;
