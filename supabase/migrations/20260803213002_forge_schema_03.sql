-- Forge CRM authoritative Supabase schema, part 3 of 6.

begin;


CREATE TABLE IF NOT EXISTS mail_messages (
	id VARCHAR(36) NOT NULL, 
	mailbox_id VARCHAR(36) NOT NULL, 
	folder_id VARCHAR(36) NOT NULL, 
	remote_uid VARCHAR(80) NOT NULL, 
	message_id VARCHAR(500), 
	in_reply_to VARCHAR(500), 
	references_json JSON NOT NULL, 
	sender_json JSON NOT NULL, 
	recipients_json JSON NOT NULL, 
	subject TEXT NOT NULL, 
	body_text TEXT NOT NULL, 
	body_html TEXT NOT NULL, 
	flags_json JSON NOT NULL, 
	attachments_json JSON NOT NULL, 
	sent_at TIMESTAMP WITH TIME ZONE, 
	received_at TIMESTAMP WITH TIME ZONE, 
	imported_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (folder_id, remote_uid), 
	FOREIGN KEY(mailbox_id) REFERENCES mailboxes (id), 
	FOREIGN KEY(folder_id) REFERENCES mail_folders (id)
);

CREATE TABLE IF NOT EXISTS sms_campaigns (
	id VARCHAR(36) NOT NULL, 
	name VARCHAR(160) NOT NULL, 
	owner_user_id VARCHAR(36) NOT NULL, 
	template_id VARCHAR(36) NOT NULL, 
	state VARCHAR(32) NOT NULL, 
	min_delay_seconds INTEGER NOT NULL, 
	max_delay_seconds INTEGER NOT NULL, 
	timezone VARCHAR(64) NOT NULL, 
	start_at TIMESTAMP WITH TIME ZONE, 
	allowed_weekdays JSON NOT NULL, 
	window_start VARCHAR(5) NOT NULL, 
	window_end VARCHAR(5) NOT NULL, 
	daily_limit_per_phone INTEGER NOT NULL, 
	daily_limit_per_rep INTEGER NOT NULL, 
	campaign_limit INTEGER NOT NULL, 
	max_retries INTEGER NOT NULL, 
	routing_mode VARCHAR(32) NOT NULL, 
	fixed_device_id VARCHAR(256), 
	paused_at TIMESTAMP WITH TIME ZONE, 
	stopped_at TIMESTAMP WITH TIME ZONE, 
	completed_at TIMESTAMP WITH TIME ZONE, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(owner_user_id) REFERENCES users (id), 
	FOREIGN KEY(template_id) REFERENCES sms_templates (id)
);

CREATE TABLE IF NOT EXISTS call_recordings (
	id VARCHAR(36) NOT NULL, 
	call_session_id VARCHAR(36) NOT NULL, 
	storage_path TEXT NOT NULL, 
	checksum_sha256 VARCHAR(64) NOT NULL, 
	uploaded_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	transcript_state VARCHAR(32) NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(call_session_id) REFERENCES call_sessions (id), 
	UNIQUE (checksum_sha256)
);

CREATE TABLE IF NOT EXISTS sms_campaign_recipients (
	id VARCHAR(36) NOT NULL, 
	campaign_id VARCHAR(36) NOT NULL, 
	lead_id VARCHAR(64) NOT NULL, 
	phone_number VARCHAR(32) NOT NULL, 
	mobile_classification VARCHAR(32) NOT NULL, 
	rendered_message TEXT NOT NULL, 
	status VARCHAR(32) NOT NULL, 
	template_version INTEGER NOT NULL, 
	attempt_count INTEGER NOT NULL, 
	device_id VARCHAR(256), 
	scheduled_for TIMESTAMP WITH TIME ZONE, 
	sent_at TIMESTAMP WITH TIME ZONE, 
	failure_reason VARCHAR(500), 
	PRIMARY KEY (id), 
	UNIQUE (campaign_id, phone_number), 
	FOREIGN KEY(campaign_id) REFERENCES sms_campaigns (id)
);

CREATE TABLE IF NOT EXISTS call_transcripts (
	id VARCHAR(36) NOT NULL, 
	recording_id VARCHAR(36) NOT NULL, 
	text TEXT NOT NULL, 
	segments_json JSON NOT NULL, 
	summary TEXT NOT NULL, 
	action_items_json JSON NOT NULL, 
	confidence INTEGER NOT NULL, 
	completed_at TIMESTAMP WITH TIME ZONE, 
	PRIMARY KEY (id), 
	FOREIGN KEY(recording_id) REFERENCES call_recordings (id)
);

CREATE INDEX IF NOT EXISTS ix_phone_classifications_classification ON phone_classifications (classification);

CREATE INDEX IF NOT EXISTS ix_phone_classifications_verified_at ON phone_classifications (verified_at);

CREATE UNIQUE INDEX IF NOT EXISTS ix_users_email ON users (email);

CREATE INDEX IF NOT EXISTS ix_users_role ON users (role);

CREATE INDEX IF NOT EXISTS ix_activity_events_actor_user_id ON activity_events (actor_user_id);

CREATE INDEX IF NOT EXISTS ix_activity_events_event_type ON activity_events (event_type);

CREATE INDEX IF NOT EXISTS ix_activity_events_lead_id ON activity_events (lead_id);

CREATE INDEX IF NOT EXISTS ix_activity_events_occurred_at ON activity_events (occurred_at);

CREATE INDEX IF NOT EXISTS ix_lead_sheets_archived ON lead_sheets (archived);

CREATE INDEX IF NOT EXISTS ix_lead_sheets_created_by_user_id ON lead_sheets (created_by_user_id);

CREATE UNIQUE INDEX IF NOT EXISTS ix_lead_sheets_name ON lead_sheets (name);

CREATE INDEX IF NOT EXISTS ix_lead_sheets_updated_at ON lead_sheets (updated_at);

commit;
