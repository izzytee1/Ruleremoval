-- Forge CRM authoritative Supabase schema, part 2 of 6.

begin;

CREATE TABLE IF NOT EXISTS team_conversation_members (
	conversation_id VARCHAR(36) NOT NULL, 
	user_id VARCHAR(36) NOT NULL, 
	PRIMARY KEY (conversation_id, user_id), 
	FOREIGN KEY(conversation_id) REFERENCES team_conversations (id), 
	FOREIGN KEY(user_id) REFERENCES users (id)
);

CREATE TABLE IF NOT EXISTS team_messages (
	id VARCHAR(36) NOT NULL, 
	conversation_id VARCHAR(36) NOT NULL, 
	sender_user_id VARCHAR(36) NOT NULL, 
	body TEXT NOT NULL, 
	sent_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	edited_at TIMESTAMP WITH TIME ZONE, 
	attachment_json JSON NOT NULL, 
	read_by_json JSON NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(conversation_id) REFERENCES team_conversations (id), 
	FOREIGN KEY(sender_user_id) REFERENCES users (id)
);

CREATE TABLE IF NOT EXISTS user_presence (
	user_id VARCHAR(36) NOT NULL, 
	state VARCHAR(32) NOT NULL, 
	current_page VARCHAR(40), 
	current_lead_id VARCHAR(64), 
	current_call_id VARCHAR(36), 
	last_heartbeat_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (user_id), 
	FOREIGN KEY(user_id) REFERENCES users (id)
);

CREATE TABLE IF NOT EXISTS email_opt_outs (
	email_address VARCHAR(320) NOT NULL, 
	lead_id VARCHAR(36), 
	source VARCHAR(40) NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (email_address), 
	FOREIGN KEY(lead_id) REFERENCES leads (id)
);

CREATE TABLE IF NOT EXISTS email_tracking (
	token VARCHAR(64) NOT NULL, 
	lead_id VARCHAR(36) NOT NULL, 
	message_id VARCHAR(500), 
	recipient_email VARCHAR(320) NOT NULL, 
	first_opened_at TIMESTAMP WITH TIME ZONE, 
	last_opened_at TIMESTAMP WITH TIME ZONE, 
	open_count INTEGER NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (token), 
	FOREIGN KEY(lead_id) REFERENCES leads (id)
);

CREATE TABLE IF NOT EXISTS lead_contact_identities (
	id VARCHAR(36) NOT NULL, 
	lead_id VARCHAR(36) NOT NULL, 
	kind VARCHAR(16) NOT NULL, 
	normalized_value VARCHAR(320) NOT NULL, 
	display_value VARCHAR(320) NOT NULL, 
	verified BOOLEAN NOT NULL, 
	source VARCHAR(40) NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (kind, normalized_value), 
	FOREIGN KEY(lead_id) REFERENCES leads (id)
);

CREATE TABLE IF NOT EXISTS mail_folders (
	id VARCHAR(36) NOT NULL, 
	mailbox_id VARCHAR(36) NOT NULL, 
	remote_name VARCHAR(500) NOT NULL, 
	display_name VARCHAR(160) NOT NULL, 
	uid_validity VARCHAR(80), 
	special_use VARCHAR(40), 
	PRIMARY KEY (id), 
	UNIQUE (mailbox_id, remote_name), 
	FOREIGN KEY(mailbox_id) REFERENCES mailboxes (id)
);


CREATE TABLE IF NOT EXISTS lead_documents (
	id VARCHAR(36) NOT NULL, 
	lead_id VARCHAR(36) NOT NULL, 
	uploaded_by_user_id VARCHAR(36) NOT NULL, 
	object_key VARCHAR(900) NOT NULL, 
	storage_backend VARCHAR(20) NOT NULL, 
	original_name VARCHAR(500) NOT NULL, 
	display_name VARCHAR(240) NOT NULL, 
	category VARCHAR(32) NOT NULL, 
	statement_month VARCHAR(20), 
	mime_type VARCHAR(160) NOT NULL, 
	size_bytes INTEGER NOT NULL, 
	sha256 VARCHAR(64) NOT NULL, 
	page_count INTEGER, 
	source_name VARCHAR(500), 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	deleted_at TIMESTAMP WITH TIME ZONE, 
	PRIMARY KEY (id), 
	UNIQUE (lead_id, sha256), 
	FOREIGN KEY(lead_id) REFERENCES leads (id), 
	FOREIGN KEY(uploaded_by_user_id) REFERENCES users (id), 
	UNIQUE (object_key)
);


CREATE TABLE IF NOT EXISTS call_sessions (
	id VARCHAR(36) NOT NULL, 
	user_id VARCHAR(36) NOT NULL, 
	device_id VARCHAR(256) NOT NULL, 
	lead_id VARCHAR(64), 
	remote_number VARCHAR(32) NOT NULL, 
	state VARCHAR(32) NOT NULL, 
	started_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	connected_at TIMESTAMP WITH TIME ZONE, 
	ended_at TIMESTAMP WITH TIME ZONE, 
	connected_duration_seconds INTEGER NOT NULL, 
	disposition VARCHAR(80), 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES users (id)
);

commit;
