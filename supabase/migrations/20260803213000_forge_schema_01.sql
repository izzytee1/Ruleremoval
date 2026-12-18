-- Forge CRM authoritative Supabase schema, part 1 of 6.

begin;

CREATE TABLE IF NOT EXISTS phone_classifications (
	phone_number VARCHAR(32) NOT NULL, 
	classification VARCHAR(32) NOT NULL, 
	confidence INTEGER NOT NULL, 
	source VARCHAR(80) NOT NULL, 
	verified_at TIMESTAMP WITH TIME ZONE, 
	disconnected BOOLEAN NOT NULL, 
	do_not_sms BOOLEAN NOT NULL, 
	do_not_engage BOOLEAN NOT NULL, 
	PRIMARY KEY (phone_number)
);

CREATE TABLE IF NOT EXISTS sms_opt_outs (
	phone_number VARCHAR(32) NOT NULL, 
	source VARCHAR(40) NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (phone_number)
);

CREATE TABLE IF NOT EXISTS sms_templates (
	id VARCHAR(36) NOT NULL, 
	name VARCHAR(120) NOT NULL, 
	body TEXT NOT NULL, 
	version INTEGER NOT NULL, 
	active BOOLEAN NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (name)
);

CREATE TABLE IF NOT EXISTS team_conversations (
	id VARCHAR(36) NOT NULL, 
	title VARCHAR(160), 
	is_group BOOLEAN NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS users (
	id VARCHAR(36) NOT NULL, 
	email VARCHAR(320) NOT NULL, 
	display_name VARCHAR(120) NOT NULL, 
	password_hash TEXT NOT NULL, 
	role VARCHAR(24) NOT NULL, 
	active BOOLEAN NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS activity_events (
	id VARCHAR(36) NOT NULL, 
	actor_user_id VARCHAR(36) NOT NULL, 
	event_type VARCHAR(80) NOT NULL, 
	summary VARCHAR(500) NOT NULL, 
	lead_id VARCHAR(64), 
	metadata_json JSON NOT NULL, 
	occurred_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(actor_user_id) REFERENCES users (id)
);


CREATE TABLE IF NOT EXISTS lead_sheets (
	id VARCHAR(36) NOT NULL, 
	name VARCHAR(240) NOT NULL, 
	archived BOOLEAN NOT NULL, 
	created_by_user_id VARCHAR(36), 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(created_by_user_id) REFERENCES users (id)
);

CREATE TABLE IF NOT EXISTS leads (
	id VARCHAR(36) NOT NULL, 
	external_id VARCHAR(128) NOT NULL, 
	company_name VARCHAR(320) NOT NULL, 
	contact_name VARCHAR(240) NOT NULL, 
	status VARCHAR(32) NOT NULL, 
	sheet_name VARCHAR(240) NOT NULL, 
	owner_user_id VARCHAR(36), 
	approval_text VARCHAR(80) NOT NULL, 
	revenue_text VARCHAR(80) NOT NULL, 
	statements_json JSON NOT NULL, 
	statement_text TEXT NOT NULL, 
	date_of_birth VARCHAR(40) NOT NULL, 
	address VARCHAR(700) NOT NULL, 
	start_date VARCHAR(40) NOT NULL, 
	ein VARCHAR(40) NOT NULL, 
	ssn VARCHAR(40) NOT NULL, 
	bank_name VARCHAR(240) NOT NULL, 
	bank_account VARCHAR(80) NOT NULL, 
	notes TEXT NOT NULL, 
	favorite BOOLEAN NOT NULL, 
	followup_at TIMESTAMP WITH TIME ZONE, 
	imported BOOLEAN NOT NULL, 
	quality_issues JSON NOT NULL, 
	duplicate_candidates JSON NOT NULL, 
	attempted BOOLEAN NOT NULL, 
	unsubscribed BOOLEAN NOT NULL, 
	do_not_engage BOOLEAN NOT NULL, 
	email_opened BOOLEAN NOT NULL, 
	last_activity_type VARCHAR(160), 
	last_activity_at TIMESTAMP WITH TIME ZONE, 
	revision INTEGER NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(owner_user_id) REFERENCES users (id)
);

CREATE TABLE IF NOT EXISTS mailboxes (
	id VARCHAR(36) NOT NULL, 
	owner_user_id VARCHAR(36) NOT NULL, 
	email_address VARCHAR(320) NOT NULL, 
	display_name VARCHAR(160) NOT NULL, 
	enabled BOOLEAN NOT NULL, 
	initial_sync_days INTEGER NOT NULL, 
	last_sync_at TIMESTAMP WITH TIME ZONE, 
	sync_state VARCHAR(32) NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(owner_user_id) REFERENCES users (id)
);


CREATE TABLE IF NOT EXISTS sessions (
	id VARCHAR(36) NOT NULL, 
	user_id VARCHAR(36) NOT NULL, 
	token_hash VARCHAR(128) NOT NULL, 
	expires_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	revoked_at TIMESTAMP WITH TIME ZONE, 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES users (id), 
	UNIQUE (token_hash)
);

commit;
