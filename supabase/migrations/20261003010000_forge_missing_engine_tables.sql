-- Tables already used by API/service models but absent from the deployed migration chain.

begin;

set local search_path to public;

CREATE TABLE IF NOT EXISTS phone_call_logs (
	id VARCHAR(36) NOT NULL, 
	device_id VARCHAR(256) NOT NULL, 
	call_key VARCHAR(320) NOT NULL, 
	direction VARCHAR(16) NOT NULL, 
	phone_number VARCHAR(32) NOT NULL, 
	remote_name VARCHAR(240) NOT NULL, 
	occurred_at TIMESTAMP WITH TIME ZONE, 
	imported_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	lead_id VARCHAR(64), 
	inbound_processed_at TIMESTAMP WITH TIME ZONE, 
	PRIMARY KEY (id), 
	UNIQUE (device_id, call_key)
);

CREATE INDEX IF NOT EXISTS ix_phone_call_logs_device_id ON phone_call_logs (device_id);

CREATE INDEX IF NOT EXISTS ix_phone_call_logs_direction ON phone_call_logs (direction);

CREATE INDEX IF NOT EXISTS ix_phone_call_logs_imported_at ON phone_call_logs (imported_at);

CREATE INDEX IF NOT EXISTS ix_phone_call_logs_inbound_processed_at ON phone_call_logs (inbound_processed_at);

CREATE INDEX IF NOT EXISTS ix_phone_call_logs_lead_id ON phone_call_logs (lead_id);

CREATE INDEX IF NOT EXISTS ix_phone_call_logs_occurred_at ON phone_call_logs (occurred_at);

CREATE INDEX IF NOT EXISTS ix_phone_call_logs_phone_number ON phone_call_logs (phone_number);

alter table public.phone_call_logs enable row level security;

alter table public.phone_call_logs force row level security;

CREATE TABLE IF NOT EXISTS ai_draft_settings (
	user_id VARCHAR(36) NOT NULL, 
	mode VARCHAR(20) NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (user_id), 
	FOREIGN KEY(user_id) REFERENCES users (id)
);

alter table public.ai_draft_settings enable row level security;

alter table public.ai_draft_settings force row level security;

CREATE TABLE IF NOT EXISTS api_key_pool_entries (
	id VARCHAR(36) NOT NULL, 
	provider VARCHAR(40) NOT NULL, 
	label VARCHAR(120) NOT NULL, 
	secret_encrypted TEXT NOT NULL, 
	secret_hash VARCHAR(64) NOT NULL, 
	display_hint VARCHAR(24) NOT NULL, 
	active BOOLEAN NOT NULL, 
	added_by_user_id VARCHAR(36) NOT NULL, 
	cooldown_until TIMESTAMP WITH TIME ZONE, 
	consecutive_failures INTEGER NOT NULL, 
	last_used_at TIMESTAMP WITH TIME ZONE, 
	last_failure_reason VARCHAR(300), 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_provider_secret_hash UNIQUE (provider, secret_hash), 
	FOREIGN KEY(added_by_user_id) REFERENCES users (id)
);

CREATE INDEX IF NOT EXISTS ix_api_key_pool_entries_active ON api_key_pool_entries (active);

CREATE INDEX IF NOT EXISTS ix_api_key_pool_entries_added_by_user_id ON api_key_pool_entries (added_by_user_id);

CREATE INDEX IF NOT EXISTS ix_api_key_pool_entries_cooldown_until ON api_key_pool_entries (cooldown_until);

CREATE INDEX IF NOT EXISTS ix_api_key_pool_entries_provider ON api_key_pool_entries (provider);

CREATE INDEX IF NOT EXISTS ix_api_key_pool_entries_secret_hash ON api_key_pool_entries (secret_hash);

alter table public.api_key_pool_entries enable row level security;

alter table public.api_key_pool_entries force row level security;

CREATE TABLE IF NOT EXISTS cascade_user_settings (
	user_id VARCHAR(36) NOT NULL, 
	default_call_enabled BOOLEAN NOT NULL, 
	default_sms_enabled BOOLEAN NOT NULL, 
	default_whatsapp_enabled BOOLEAN NOT NULL, 
	default_email_enabled BOOLEAN NOT NULL, 
	after_call_disposition_enabled BOOLEAN NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (user_id), 
	FOREIGN KEY(user_id) REFERENCES users (id)
);

alter table public.cascade_user_settings enable row level security;

alter table public.cascade_user_settings force row level security;

CREATE TABLE IF NOT EXISTS sender_identities (
	id VARCHAR(36) NOT NULL, 
	user_id VARCHAR(36) NOT NULL, 
	email_address VARCHAR(320) NOT NULL, 
	display_name VARCHAR(160) NOT NULL, 
	is_primary BOOLEAN NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_identity_per_user UNIQUE (user_id, email_address), 
	FOREIGN KEY(user_id) REFERENCES users (id)
);

CREATE INDEX IF NOT EXISTS ix_sender_identities_user_id ON sender_identities (user_id);

alter table public.sender_identities enable row level security;

alter table public.sender_identities force row level security;

CREATE TABLE IF NOT EXISTS voice_pending_actions (
	id VARCHAR(36) NOT NULL, 
	user_id VARCHAR(36) NOT NULL, 
	action_type VARCHAR(40) NOT NULL, 
	payload_json JSON NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	result_json JSON, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	resolved_at TIMESTAMP WITH TIME ZONE, 
	resolved_by_user_id VARCHAR(36), 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES users (id), 
	FOREIGN KEY(resolved_by_user_id) REFERENCES users (id)
);

CREATE INDEX IF NOT EXISTS ix_voice_pending_actions_action_type ON voice_pending_actions (action_type);

CREATE INDEX IF NOT EXISTS ix_voice_pending_actions_created_at ON voice_pending_actions (created_at);

CREATE INDEX IF NOT EXISTS ix_voice_pending_actions_status ON voice_pending_actions (status);

CREATE INDEX IF NOT EXISTS ix_voice_pending_actions_user_id ON voice_pending_actions (user_id);

alter table public.voice_pending_actions enable row level security;

alter table public.voice_pending_actions force row level security;

CREATE TABLE IF NOT EXISTS ai_drafts (
	id VARCHAR(36) NOT NULL, 
	lead_id VARCHAR(36) NOT NULL, 
	requested_by_user_id VARCHAR(36) NOT NULL, 
	channel VARCHAR(16) NOT NULL, 
	inbound_excerpt TEXT NOT NULL, 
	draft_body TEXT NOT NULL, 
	final_body TEXT, 
	provider VARCHAR(40) NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	recommended_action VARCHAR(24) NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	resolved_at TIMESTAMP WITH TIME ZONE, 
	resolved_by_user_id VARCHAR(36), 
	PRIMARY KEY (id), 
	FOREIGN KEY(lead_id) REFERENCES leads (id), 
	FOREIGN KEY(requested_by_user_id) REFERENCES users (id), 
	FOREIGN KEY(resolved_by_user_id) REFERENCES users (id)
);

CREATE INDEX IF NOT EXISTS ix_ai_drafts_channel ON ai_drafts (channel);

CREATE INDEX IF NOT EXISTS ix_ai_drafts_created_at ON ai_drafts (created_at);

CREATE INDEX IF NOT EXISTS ix_ai_drafts_lead_id ON ai_drafts (lead_id);

CREATE INDEX IF NOT EXISTS ix_ai_drafts_requested_by_user_id ON ai_drafts (requested_by_user_id);

CREATE INDEX IF NOT EXISTS ix_ai_drafts_status ON ai_drafts (status);

alter table public.ai_drafts enable row level security;

alter table public.ai_drafts force row level security;

CREATE TABLE IF NOT EXISTS api_key_usage_events (
	id VARCHAR(36) NOT NULL, 
	key_id VARCHAR(36) NOT NULL, 
	provider VARCHAR(40) NOT NULL, 
	event_type VARCHAR(24) NOT NULL, 
	detail VARCHAR(300) NOT NULL, 
	occurred_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(key_id) REFERENCES api_key_pool_entries (id)
);

CREATE INDEX IF NOT EXISTS ix_api_key_usage_events_event_type ON api_key_usage_events (event_type);

CREATE INDEX IF NOT EXISTS ix_api_key_usage_events_key_id ON api_key_usage_events (key_id);

CREATE INDEX IF NOT EXISTS ix_api_key_usage_events_occurred_at ON api_key_usage_events (occurred_at);

CREATE INDEX IF NOT EXISTS ix_api_key_usage_events_provider ON api_key_usage_events (provider);

alter table public.api_key_usage_events enable row level security;

alter table public.api_key_usage_events force row level security;

CREATE TABLE IF NOT EXISTS cascade_runs (
	id VARCHAR(36) NOT NULL, 
	lead_id VARCHAR(36) NOT NULL, 
	triggered_by_user_id VARCHAR(36) NOT NULL, 
	acting_for_user_id VARCHAR(36), 
	state VARCHAR(20) NOT NULL, 
	call_index INTEGER NOT NULL, 
	active_call_session_id VARCHAR(36), 
	outcome VARCHAR(24), 
	started_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	completed_at TIMESTAMP WITH TIME ZONE, 
	PRIMARY KEY (id), 
	FOREIGN KEY(lead_id) REFERENCES leads (id), 
	FOREIGN KEY(triggered_by_user_id) REFERENCES users (id), 
	FOREIGN KEY(acting_for_user_id) REFERENCES users (id)
);

CREATE INDEX IF NOT EXISTS ix_cascade_runs_lead_id ON cascade_runs (lead_id);

CREATE INDEX IF NOT EXISTS ix_cascade_runs_outcome ON cascade_runs (outcome);

CREATE INDEX IF NOT EXISTS ix_cascade_runs_started_at ON cascade_runs (started_at);

CREATE INDEX IF NOT EXISTS ix_cascade_runs_state ON cascade_runs (state);

CREATE INDEX IF NOT EXISTS ix_cascade_runs_triggered_by_user_id ON cascade_runs (triggered_by_user_id);

alter table public.cascade_runs enable row level security;

alter table public.cascade_runs force row level security;

CREATE TABLE IF NOT EXISTS lead_cascade_settings (
	lead_id VARCHAR(36) NOT NULL, 
	enabled BOOLEAN NOT NULL, 
	call_enabled BOOLEAN NOT NULL, 
	sms_enabled BOOLEAN NOT NULL, 
	whatsapp_enabled BOOLEAN NOT NULL, 
	email_enabled BOOLEAN NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (lead_id), 
	FOREIGN KEY(lead_id) REFERENCES leads (id)
);

alter table public.lead_cascade_settings enable row level security;

alter table public.lead_cascade_settings force row level security;

CREATE TABLE IF NOT EXISTS lead_scores (
	lead_id VARCHAR(36) NOT NULL, 
	total INTEGER NOT NULL, 
	breakdown_json JSON NOT NULL, 
	formula_version VARCHAR(20) NOT NULL, 
	computed_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (lead_id), 
	FOREIGN KEY(lead_id) REFERENCES leads (id)
);

CREATE INDEX IF NOT EXISTS ix_lead_scores_computed_at ON lead_scores (computed_at);

CREATE INDEX IF NOT EXISTS ix_lead_scores_total ON lead_scores (total);

alter table public.lead_scores enable row level security;

alter table public.lead_scores force row level security;

CREATE TABLE IF NOT EXISTS cascade_attempts (
	id VARCHAR(36) NOT NULL, 
	run_id VARCHAR(36) NOT NULL, 
	channel VARCHAR(16) NOT NULL, 
	target VARCHAR(320) NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	reason VARCHAR(300), 
	call_session_id VARCHAR(36), 
	attempted_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(run_id) REFERENCES cascade_runs (id)
);

CREATE INDEX IF NOT EXISTS ix_cascade_attempts_attempted_at ON cascade_attempts (attempted_at);

CREATE INDEX IF NOT EXISTS ix_cascade_attempts_channel ON cascade_attempts (channel);

CREATE INDEX IF NOT EXISTS ix_cascade_attempts_run_id ON cascade_attempts (run_id);

CREATE INDEX IF NOT EXISTS ix_cascade_attempts_status ON cascade_attempts (status);

alter table public.cascade_attempts enable row level security;

alter table public.cascade_attempts force row level security;

-- Scanner tables arrived after the earlier RLS migrations.
alter table public.scan_jobs enable row level security;
alter table public.scan_jobs force row level security;
alter table public.scan_documents enable row level security;
alter table public.scan_documents force row level security;
alter table public.scan_company_results enable row level security;
alter table public.scan_company_results force row level security;
alter table public.scan_field_results enable row level security;
alter table public.scan_field_results force row level security;

-- Scanner commit and review lookup paths use these column pairs together.
create index if not exists ix_scan_documents_job_company
    on public.scan_documents(scan_job_id, company_key);
create index if not exists ix_scan_company_results_job_committed
    on public.scan_company_results(scan_job_id, committed);
create index if not exists ix_scan_field_results_company_selected
    on public.scan_field_results(scan_company_result_id, selected);
create index if not exists ix_lead_documents_lead_sha256
    on public.lead_documents(lead_id, sha256);

commit;

