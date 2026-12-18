BEGIN;
--
-- PostgreSQL database dump
--


-- Dumped from database version 16.16
-- Dumped by pg_dump version 16.16

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- Name: public; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA IF NOT EXISTS public;


--
-- Name: SCHEMA public; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON SCHEMA public IS 'Aurora CRM schema 0001';


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: account_invitations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.account_invitations (
    id character varying(36) NOT NULL,
    organization_id character varying(36) NOT NULL,
    kind character varying(16) NOT NULL,
    username character varying(80) NOT NULL,
    email character varying(320) NOT NULL,
    display_name character varying(120) DEFAULT ''::character varying NOT NULL,
    password_hash character varying(255),
    receipt_digest character varying(64),
    target_user_id character varying(36),
    target_version integer,
    status character varying(16) NOT NULL,
    created_at timestamp with time zone NOT NULL,
    decided_at timestamp with time zone,
    decided_by character varying(36),
    CONSTRAINT account_invitations_kind_check CHECK (((kind)::text = ANY ((ARRAY['rep'::character varying, 'reset'::character varying])::text[]))),
    CONSTRAINT account_invitations_status_check CHECK (((status)::text = ANY ((ARRAY['pending'::character varying, 'approved'::character varying, 'rejected'::character varying, 'expired'::character varying])::text[])))
);

ALTER TABLE ONLY public.account_invitations FORCE ROW LEVEL SECURITY;


--
-- Name: activity_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.activity_events (
    id character varying(36) NOT NULL,
    actor_user_id character varying(36) NOT NULL,
    event_type character varying(80) NOT NULL,
    summary character varying(500) NOT NULL,
    lead_id character varying(64),
    metadata_json json NOT NULL,
    occurred_at timestamp with time zone NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.activity_events FORCE ROW LEVEL SECURITY;


--
-- Name: ai_draft_settings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ai_draft_settings (
    user_id character varying(36) NOT NULL,
    mode character varying(20) NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.ai_draft_settings FORCE ROW LEVEL SECURITY;


--
-- Name: ai_drafts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ai_drafts (
    id character varying(36) NOT NULL,
    lead_id character varying(36) NOT NULL,
    requested_by_user_id character varying(36) NOT NULL,
    channel character varying(16) NOT NULL,
    inbound_excerpt text NOT NULL,
    draft_body text NOT NULL,
    final_body text,
    provider character varying(40) NOT NULL,
    status character varying(16) NOT NULL,
    recommended_action character varying(24) NOT NULL,
    created_at timestamp with time zone NOT NULL,
    resolved_at timestamp with time zone,
    resolved_by_user_id character varying(36),
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.ai_drafts FORCE ROW LEVEL SECURITY;


--
-- Name: api_key_pool_entries; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.api_key_pool_entries (
    id character varying(36) NOT NULL,
    provider character varying(40) NOT NULL,
    label character varying(120) NOT NULL,
    secret_encrypted text NOT NULL,
    secret_hash character varying(64) NOT NULL,
    display_hint character varying(24) NOT NULL,
    active boolean NOT NULL,
    added_by_user_id character varying(36) NOT NULL,
    cooldown_until timestamp with time zone,
    consecutive_failures integer NOT NULL,
    last_used_at timestamp with time zone,
    last_failure_reason character varying(300),
    created_at timestamp with time zone NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.api_key_pool_entries FORCE ROW LEVEL SECURITY;


--
-- Name: api_key_usage_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.api_key_usage_events (
    id character varying(36) NOT NULL,
    key_id character varying(36) NOT NULL,
    provider character varying(40) NOT NULL,
    event_type character varying(24) NOT NULL,
    detail character varying(300) NOT NULL,
    occurred_at timestamp with time zone NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.api_key_usage_events FORCE ROW LEVEL SECURITY;


--
-- Name: bridge_keys; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bridge_keys (
    id character varying(36) NOT NULL,
    user_id character varying(36) NOT NULL,
    kind character varying(16) NOT NULL,
    key_hash character varying(64) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    last_seen_at timestamp with time zone,
    revoked_at timestamp with time zone,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.bridge_keys FORCE ROW LEVEL SECURITY;


--
-- Name: call_recordings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.call_recordings (
    id character varying(36) NOT NULL,
    call_session_id character varying(36) NOT NULL,
    storage_path text NOT NULL,
    checksum_sha256 character varying(64) NOT NULL,
    uploaded_at timestamp with time zone NOT NULL,
    transcript_state character varying(32) NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.call_recordings FORCE ROW LEVEL SECURITY;


--
-- Name: call_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.call_sessions (
    id character varying(36) NOT NULL,
    user_id character varying(36) NOT NULL,
    device_id character varying(256) NOT NULL,
    lead_id character varying(64),
    remote_number character varying(32) NOT NULL,
    state character varying(32) NOT NULL,
    started_at timestamp with time zone NOT NULL,
    connected_at timestamp with time zone,
    ended_at timestamp with time zone,
    connected_duration_seconds integer NOT NULL,
    disposition character varying(80),
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.call_sessions FORCE ROW LEVEL SECURITY;


--
-- Name: call_transcripts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.call_transcripts (
    id character varying(36) NOT NULL,
    recording_id character varying(36) NOT NULL,
    text text NOT NULL,
    segments_json json NOT NULL,
    summary text NOT NULL,
    action_items_json json NOT NULL,
    confidence integer NOT NULL,
    completed_at timestamp with time zone,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.call_transcripts FORCE ROW LEVEL SECURITY;


--
-- Name: cascade_attempts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cascade_attempts (
    id character varying(36) NOT NULL,
    run_id character varying(36) NOT NULL,
    channel character varying(16) NOT NULL,
    target character varying(320) NOT NULL,
    status character varying(16) NOT NULL,
    reason character varying(300),
    call_session_id character varying(36),
    attempted_at timestamp with time zone NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.cascade_attempts FORCE ROW LEVEL SECURITY;


--
-- Name: cascade_runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cascade_runs (
    id character varying(36) NOT NULL,
    lead_id character varying(36) NOT NULL,
    triggered_by_user_id character varying(36) NOT NULL,
    acting_for_user_id character varying(36),
    state character varying(20) NOT NULL,
    call_index integer NOT NULL,
    active_call_session_id character varying(36),
    outcome character varying(24),
    started_at timestamp with time zone NOT NULL,
    completed_at timestamp with time zone,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.cascade_runs FORCE ROW LEVEL SECURITY;


--
-- Name: cascade_user_settings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cascade_user_settings (
    user_id character varying(36) NOT NULL,
    default_call_enabled boolean NOT NULL,
    default_sms_enabled boolean NOT NULL,
    default_whatsapp_enabled boolean NOT NULL,
    default_email_enabled boolean NOT NULL,
    after_call_disposition_enabled boolean NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.cascade_user_settings FORCE ROW LEVEL SECURITY;


--
-- Name: crm_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crm_sessions (
    id character varying(36) NOT NULL,
    user_id character varying(36) NOT NULL,
    organization_id character varying(36),
    expires_at timestamp with time zone NOT NULL,
    last_activity_at timestamp with time zone NOT NULL,
    revoked_at timestamp with time zone
);

ALTER TABLE ONLY public.crm_sessions FORCE ROW LEVEL SECURITY;


--
-- Name: email_campaign_recipients; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.email_campaign_recipients (
    id character varying(36) NOT NULL,
    campaign_id character varying(36) NOT NULL,
    lead_id character varying(64) NOT NULL,
    email_address character varying(320) NOT NULL,
    rendered_subject character varying(998) NOT NULL,
    rendered_body text NOT NULL,
    template_version integer DEFAULT 1 NOT NULL,
    status character varying(32) DEFAULT 'pending'::character varying NOT NULL,
    attempt_count integer DEFAULT 0 NOT NULL,
    scheduled_for timestamp with time zone,
    sent_at timestamp with time zone,
    message_id character varying(998),
    failure_reason character varying(500),
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL,
    sender_user_id text,
    sender_mailbox_id text
);

ALTER TABLE ONLY public.email_campaign_recipients FORCE ROW LEVEL SECURITY;


--
-- Name: email_campaigns; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.email_campaigns (
    id character varying(36) NOT NULL,
    name character varying(160) NOT NULL,
    owner_user_id character varying(36) NOT NULL,
    sender_user_id character varying(36) NOT NULL,
    mailbox_id character varying(36) NOT NULL,
    template_id character varying(36) NOT NULL,
    state character varying(32) DEFAULT 'draft'::character varying NOT NULL,
    min_delay_seconds integer DEFAULT 60 NOT NULL,
    max_delay_seconds integer DEFAULT 180 NOT NULL,
    timezone character varying(64) DEFAULT 'America/New_York'::character varying NOT NULL,
    start_at timestamp with time zone,
    paused_at timestamp with time zone,
    stopped_at timestamp with time zone,
    completed_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL,
    sender_pool_json jsonb DEFAULT '[]'::jsonb NOT NULL,
    routing_index integer DEFAULT 0 NOT NULL
);

ALTER TABLE ONLY public.email_campaigns FORCE ROW LEVEL SECURITY;


--
-- Name: email_opt_outs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.email_opt_outs (
    email_address character varying(320) NOT NULL,
    lead_id character varying(36),
    source character varying(40) NOT NULL,
    created_at timestamp with time zone NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.email_opt_outs FORCE ROW LEVEL SECURITY;


--
-- Name: email_tracking; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.email_tracking (
    token character varying(64) NOT NULL,
    lead_id character varying(36) NOT NULL,
    message_id character varying(500),
    recipient_email character varying(320) NOT NULL,
    first_opened_at timestamp with time zone,
    last_opened_at timestamp with time zone,
    open_count integer NOT NULL,
    created_at timestamp with time zone NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.email_tracking FORCE ROW LEVEL SECURITY;


--
-- Name: lead_cascade_settings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.lead_cascade_settings (
    lead_id character varying(36) NOT NULL,
    enabled boolean NOT NULL,
    call_enabled boolean NOT NULL,
    sms_enabled boolean NOT NULL,
    whatsapp_enabled boolean NOT NULL,
    email_enabled boolean NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.lead_cascade_settings FORCE ROW LEVEL SECURITY;


--
-- Name: lead_contact_identities; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.lead_contact_identities (
    id character varying(36) NOT NULL,
    lead_id character varying(36) NOT NULL,
    kind character varying(16) NOT NULL,
    normalized_value character varying(320) NOT NULL,
    display_value character varying(320) NOT NULL,
    verified boolean NOT NULL,
    source character varying(40) NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    invalid boolean DEFAULT false NOT NULL,
    invalid_reason text,
    invalid_at timestamp with time zone,
    contact_name text DEFAULT ''::text NOT NULL,
    phone_type text DEFAULT ''::text NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL,
    whatsapp_checked_at timestamp with time zone,
    whatsapp_exists boolean,
    is_primary boolean DEFAULT false NOT NULL
);

ALTER TABLE ONLY public.lead_contact_identities FORCE ROW LEVEL SECURITY;


--
-- Name: lead_documents; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.lead_documents (
    id character varying(36) NOT NULL,
    lead_id character varying(36) NOT NULL,
    uploaded_by_user_id character varying(36) NOT NULL,
    object_key character varying(900) NOT NULL,
    storage_backend character varying(20) NOT NULL,
    original_name character varying(500) NOT NULL,
    display_name character varying(240) NOT NULL,
    category character varying(32) NOT NULL,
    statement_month character varying(20),
    mime_type character varying(160) NOT NULL,
    size_bytes integer NOT NULL,
    sha256 character varying(64) NOT NULL,
    page_count integer,
    source_name character varying(500),
    created_at timestamp with time zone NOT NULL,
    deleted_at timestamp with time zone,
    scan_job_id text,
    extraction_status text DEFAULT 'complete'::text NOT NULL,
    ocr_status text DEFAULT 'not_needed'::text NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.lead_documents FORCE ROW LEVEL SECURITY;


--
-- Name: lead_scores; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.lead_scores (
    lead_id character varying(36) NOT NULL,
    total integer NOT NULL,
    breakdown_json json NOT NULL,
    formula_version character varying(20) NOT NULL,
    computed_at timestamp with time zone NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.lead_scores FORCE ROW LEVEL SECURITY;


--
-- Name: lead_sheets; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.lead_sheets (
    id character varying(36) NOT NULL,
    name character varying(240) NOT NULL,
    archived boolean NOT NULL,
    created_by_user_id character varying(36),
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.lead_sheets FORCE ROW LEVEL SECURITY;


--
-- Name: leads; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.leads (
    id character varying(36) NOT NULL,
    external_id character varying(128) NOT NULL,
    company_name character varying(320) NOT NULL,
    contact_name character varying(240) NOT NULL,
    status character varying(32) NOT NULL,
    sheet_name character varying(240) NOT NULL,
    owner_user_id character varying(36),
    approval_text character varying(80) NOT NULL,
    revenue_text character varying(80) NOT NULL,
    statements_json json NOT NULL,
    statement_text text NOT NULL,
    date_of_birth text NOT NULL,
    address character varying(700) NOT NULL,
    start_date character varying(40) NOT NULL,
    ein text NOT NULL,
    ssn text NOT NULL,
    bank_name character varying(240) NOT NULL,
    bank_account text NOT NULL,
    notes text NOT NULL,
    favorite boolean NOT NULL,
    followup_at timestamp with time zone,
    imported boolean NOT NULL,
    quality_issues json NOT NULL,
    duplicate_candidates json NOT NULL,
    attempted boolean NOT NULL,
    unsubscribed boolean NOT NULL,
    do_not_engage boolean NOT NULL,
    email_opened boolean NOT NULL,
    last_activity_type character varying(160),
    last_activity_at timestamp with time zone,
    revision integer NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    revenue_amount double precision,
    revenue_source text DEFAULT ''::text NOT NULL,
    approval_amount double precision,
    dba text DEFAULT ''::text NOT NULL,
    city text DEFAULT ''::text NOT NULL,
    state text DEFAULT ''::text NOT NULL,
    zip_code text DEFAULT ''::text NOT NULL,
    routing_number text DEFAULT ''::text NOT NULL,
    monthly_deposits_amount double precision,
    ending_balance_amount double precision,
    mca_json jsonb DEFAULT '[]'::jsonb NOT NULL,
    scanner_score integer,
    scanner_provenance_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL,
    whatsapp_profile_json json DEFAULT '{}'::json NOT NULL
);

ALTER TABLE ONLY public.leads FORCE ROW LEVEL SECURITY;


--
-- Name: mail_folders; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mail_folders (
    id character varying(36) NOT NULL,
    mailbox_id character varying(36) NOT NULL,
    remote_name character varying(500) NOT NULL,
    display_name character varying(160) NOT NULL,
    uid_validity character varying(80),
    special_use character varying(40),
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.mail_folders FORCE ROW LEVEL SECURITY;


--
-- Name: mail_messages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mail_messages (
    id character varying(36) NOT NULL,
    mailbox_id character varying(36) NOT NULL,
    folder_id character varying(36) NOT NULL,
    remote_uid character varying(80) NOT NULL,
    message_id character varying(500),
    in_reply_to character varying(500),
    references_json json NOT NULL,
    sender_json json NOT NULL,
    recipients_json json NOT NULL,
    subject text NOT NULL,
    body_text text NOT NULL,
    body_html text NOT NULL,
    flags_json json NOT NULL,
    attachments_json json NOT NULL,
    sent_at timestamp with time zone,
    received_at timestamp with time zone,
    imported_at timestamp with time zone NOT NULL,
    tracking_pixels_blocked integer DEFAULT 0 NOT NULL,
    lead_id text,
    inbound_processed_at timestamp with time zone,
    bounce_json jsonb,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL,
    CONSTRAINT mail_messages_tracking_pixels_blocked_check CHECK ((tracking_pixels_blocked >= 0))
);

ALTER TABLE ONLY public.mail_messages FORCE ROW LEVEL SECURITY;


--
-- Name: mailboxes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mailboxes (
    id character varying(36) NOT NULL,
    owner_user_id character varying(36) NOT NULL,
    email_address character varying(320) NOT NULL,
    display_name character varying(160) NOT NULL,
    enabled boolean NOT NULL,
    initial_sync_days integer DEFAULT 10 NOT NULL,
    last_sync_at timestamp with time zone,
    sync_state character varying(32) NOT NULL,
    last_sync_error text,
    provider_label text DEFAULT ''::text NOT NULL,
    login_username text DEFAULT ''::text NOT NULL,
    password_encrypted text DEFAULT ''::text NOT NULL,
    imap_host text DEFAULT ''::text NOT NULL,
    imap_port integer DEFAULT 993 NOT NULL,
    imap_use_ssl boolean DEFAULT true NOT NULL,
    smtp_host text DEFAULT ''::text NOT NULL,
    smtp_port integer DEFAULT 587 NOT NULL,
    smtp_use_tls boolean DEFAULT true NOT NULL,
    send_only boolean DEFAULT false NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.mailboxes FORCE ROW LEVEL SECURITY;


--
-- Name: mca_learning_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mca_learning_events (
    organization_id character varying(36) NOT NULL,
    originator_name character varying(80) NOT NULL,
    originator_id character varying(10) NOT NULL,
    revision integer NOT NULL,
    decision character varying(16) NOT NULL,
    funder_name character varying(120) DEFAULT ''::character varying NOT NULL,
    reviewed_by_user_id character varying(36) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT mca_learning_events_check CHECK (((((decision)::text = 'confirmed_mca'::text) AND (length(TRIM(BOTH FROM funder_name)) > 0)) OR (((decision)::text <> 'confirmed_mca'::text) AND ((funder_name)::text = ''::text)))),
    CONSTRAINT mca_learning_events_decision_check CHECK (((decision)::text = ANY ((ARRAY['confirmed_mca'::character varying, 'rejected_mca'::character varying, 'revoked'::character varying])::text[]))),
    CONSTRAINT mca_learning_events_originator_id_check CHECK (((originator_id)::text ~ '^[A-Z0-9]{10}$'::text)),
    CONSTRAINT mca_learning_events_revision_check CHECK ((revision > 0))
);

ALTER TABLE ONLY public.mca_learning_events FORCE ROW LEVEL SECURITY;


--
-- Name: message_templates; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.message_templates (
    id character varying(36) NOT NULL,
    channel text NOT NULL,
    name text NOT NULL,
    subject text DEFAULT ''::text NOT NULL,
    body text NOT NULL,
    ai_default boolean DEFAULT false NOT NULL,
    published boolean DEFAULT false NOT NULL,
    archived boolean DEFAULT false NOT NULL,
    version integer DEFAULT 1 NOT NULL,
    created_by_user_id character varying(36) NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL,
    CONSTRAINT message_templates_channel_check CHECK ((channel = ANY (ARRAY['email'::text, 'sms'::text]))),
    CONSTRAINT message_templates_version_check CHECK ((version > 0))
);

ALTER TABLE ONLY public.message_templates FORCE ROW LEVEL SECURITY;


--
-- Name: notifications; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.notifications (
    id text NOT NULL,
    user_id text NOT NULL,
    kind text NOT NULL,
    title text NOT NULL,
    body text DEFAULT ''::text NOT NULL,
    channel text,
    lead_id text,
    metadata_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    read_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.notifications FORCE ROW LEVEL SECURITY;


--
-- Name: organization_memberships; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.organization_memberships (
    organization_id character varying(36) NOT NULL,
    user_id character varying(36) NOT NULL,
    role_id character varying(36) NOT NULL,
    active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    personal_email_allowed boolean DEFAULT false NOT NULL,
    workspace_preferences jsonb DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT ck_member_workspace_preferences_object CHECK ((jsonb_typeof(workspace_preferences) = 'object'::text))
);

ALTER TABLE ONLY public.organization_memberships FORCE ROW LEVEL SECURITY;


--
-- Name: organizations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.organizations (
    id character varying(36) NOT NULL,
    name character varying(160) NOT NULL,
    slug character varying(80) NOT NULL,
    active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    owner_leads_private boolean DEFAULT false NOT NULL,
    quick_search_config jsonb DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT ck_org_quick_search_config_object CHECK ((jsonb_typeof(quick_search_config) = 'object'::text))
);

ALTER TABLE ONLY public.organizations FORCE ROW LEVEL SECURITY;


--
-- Name: outbound_reservations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.outbound_reservations (
    organization_id character varying(36) NOT NULL,
    operation_key character varying(64) NOT NULL,
    scope character varying(16) NOT NULL,
    parent_id character varying(36) NOT NULL,
    item_id character varying(36) NOT NULL,
    state character varying(16) NOT NULL,
    channel character varying(16) NOT NULL,
    created_at timestamp with time zone NOT NULL,
    CONSTRAINT ck_outbound_channel CHECK (((channel)::text = ANY ((ARRAY['call'::character varying, 'sms'::character varying, 'whatsapp'::character varying, 'email'::character varying])::text[]))),
    CONSTRAINT ck_outbound_scope CHECK (((scope)::text = ANY ((ARRAY['campaign'::character varying, 'cascade'::character varying, 'manual'::character varying])::text[]))),
    CONSTRAINT ck_outbound_state CHECK (((state)::text = ANY ((ARRAY['reserved'::character varying, 'recorded'::character varying])::text[])))
);

ALTER TABLE ONLY public.outbound_reservations FORCE ROW LEVEL SECURITY;


--
-- Name: phone_call_logs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.phone_call_logs (
    id character varying(36) NOT NULL,
    device_id character varying(256) NOT NULL,
    call_key character varying(320) NOT NULL,
    direction character varying(16) NOT NULL,
    phone_number character varying(32) NOT NULL,
    remote_name character varying(240) NOT NULL,
    occurred_at timestamp with time zone,
    imported_at timestamp with time zone NOT NULL,
    lead_id character varying(64),
    inbound_processed_at timestamp with time zone,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.phone_call_logs FORCE ROW LEVEL SECURITY;


--
-- Name: phone_classifications; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.phone_classifications (
    phone_number character varying(32) NOT NULL,
    classification character varying(32) NOT NULL,
    confidence integer NOT NULL,
    source character varying(80) NOT NULL,
    verified_at timestamp with time zone,
    disconnected boolean NOT NULL,
    do_not_sms boolean NOT NULL,
    do_not_engage boolean NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.phone_classifications FORCE ROW LEVEL SECURITY;


--
-- Name: phone_messages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.phone_messages (
    id text NOT NULL,
    device_id text NOT NULL,
    remote_handle text NOT NULL,
    folder text DEFAULT 'Inbox'::text NOT NULL,
    direction text DEFAULT 'inbound'::text NOT NULL,
    phone_number text NOT NULL,
    body text DEFAULT ''::text NOT NULL,
    occurred_at timestamp with time zone,
    imported_at timestamp with time zone DEFAULT now() NOT NULL,
    lead_id text,
    inbound_processed_at timestamp with time zone,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.phone_messages FORCE ROW LEVEL SECURITY;


--
-- Name: roles; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.roles (
    id character varying(36) NOT NULL,
    organization_id character varying(36) NOT NULL,
    name character varying(80) NOT NULL,
    system_name character varying(24) DEFAULT 'rep'::character varying NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_role_system_name CHECK (((system_name)::text = ANY ((ARRAY['owner'::character varying, 'rep'::character varying])::text[])))
);

ALTER TABLE ONLY public.roles FORCE ROW LEVEL SECURITY;


--
-- Name: scan_company_results; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.scan_company_results (
    id text NOT NULL,
    scan_job_id text NOT NULL,
    company_key text NOT NULL,
    company_name text DEFAULT ''::text NOT NULL,
    dba text DEFAULT ''::text NOT NULL,
    staged_data_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    contacts_json jsonb DEFAULT '[]'::jsonb NOT NULL,
    statements_json jsonb DEFAULT '[]'::jsonb NOT NULL,
    score integer DEFAULT 0 NOT NULL,
    needs_review boolean DEFAULT false NOT NULL,
    review_reasons_json jsonb DEFAULT '[]'::jsonb NOT NULL,
    lead_id text,
    committed boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.scan_company_results FORCE ROW LEVEL SECURITY;


--
-- Name: scan_documents; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.scan_documents (
    id text NOT NULL,
    scan_job_id text NOT NULL,
    lead_document_id text,
    source_id text NOT NULL,
    original_filename text NOT NULL,
    display_filename text DEFAULT ''::text NOT NULL,
    document_type text DEFAULT 'unknown'::text NOT NULL,
    statement_month text,
    mime_type text DEFAULT 'application/pdf'::text NOT NULL,
    page_count integer,
    sha256 text NOT NULL,
    extraction_status text DEFAULT 'pending'::text NOT NULL,
    ocr_status text DEFAULT 'not_needed'::text NOT NULL,
    association_status text DEFAULT 'pending'::text NOT NULL,
    company_key text DEFAULT ''::text NOT NULL,
    warnings_json jsonb DEFAULT '[]'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    object_key text,
    storage_backend text,
    size_bytes integer DEFAULT 0 NOT NULL,
    extracted_text text DEFAULT ''::text NOT NULL,
    first_page_text text DEFAULT ''::text NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.scan_documents FORCE ROW LEVEL SECURITY;


--
-- Name: scan_field_results; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.scan_field_results (
    id text NOT NULL,
    scan_company_result_id text NOT NULL,
    field_name text NOT NULL,
    value_text text DEFAULT ''::text NOT NULL,
    value_number double precision,
    source_type text DEFAULT ''::text NOT NULL,
    source_document_id text,
    extraction_method text DEFAULT 'native_pdf'::text NOT NULL,
    confidence double precision,
    state text DEFAULT 'found'::text NOT NULL,
    selected boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.scan_field_results FORCE ROW LEVEL SECURITY;


--
-- Name: scan_jobs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.scan_jobs (
    id text NOT NULL,
    created_by_user_id text NOT NULL,
    status text DEFAULT 'created'::text NOT NULL,
    total_files integer DEFAULT 0 NOT NULL,
    pdf_files integer DEFAULT 0 NOT NULL,
    application_files integer DEFAULT 0 NOT NULL,
    statement_files integer DEFAULT 0 NOT NULL,
    ocr_files integer DEFAULT 0 NOT NULL,
    failures integer DEFAULT 0 NOT NULL,
    warnings integer DEFAULT 0 NOT NULL,
    companies_found integer DEFAULT 0 NOT NULL,
    settings_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    error_text text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    started_at timestamp with time zone,
    completed_at timestamp with time zone,
    committed_at timestamp with time zone,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.scan_jobs FORCE ROW LEVEL SECURITY;


--
-- Name: send_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.send_log (
    id text NOT NULL,
    channel text NOT NULL,
    user_id text NOT NULL,
    lead_id text,
    destination text NOT NULL,
    device_id text,
    mailbox_id text,
    is_blast boolean DEFAULT false NOT NULL,
    sent_at timestamp with time zone DEFAULT now() NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.send_log FORCE ROW LEVEL SECURITY;


--
-- Name: sender_identities; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sender_identities (
    id character varying(36) NOT NULL,
    user_id character varying(36) NOT NULL,
    email_address character varying(320) NOT NULL,
    display_name character varying(160) NOT NULL,
    is_primary boolean NOT NULL,
    created_at timestamp with time zone NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.sender_identities FORCE ROW LEVEL SECURITY;


--
-- Name: sms_campaign_recipients; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sms_campaign_recipients (
    id character varying(36) NOT NULL,
    campaign_id character varying(36) NOT NULL,
    lead_id character varying(64) NOT NULL,
    phone_number character varying(32) NOT NULL,
    mobile_classification character varying(32) NOT NULL,
    rendered_message text NOT NULL,
    status character varying(32) NOT NULL,
    template_version integer NOT NULL,
    attempt_count integer NOT NULL,
    device_id character varying(256),
    scheduled_for timestamp with time zone,
    sent_at timestamp with time zone,
    failure_reason character varying(500),
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.sms_campaign_recipients FORCE ROW LEVEL SECURITY;


--
-- Name: sms_campaigns; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sms_campaigns (
    id character varying(36) NOT NULL,
    name character varying(160) NOT NULL,
    owner_user_id character varying(36) NOT NULL,
    template_id character varying(36) NOT NULL,
    state character varying(32) NOT NULL,
    min_delay_seconds integer NOT NULL,
    max_delay_seconds integer NOT NULL,
    timezone character varying(64) NOT NULL,
    start_at timestamp with time zone,
    max_retries integer NOT NULL,
    routing_mode character varying(32) NOT NULL,
    fixed_device_id character varying(256),
    paused_at timestamp with time zone,
    stopped_at timestamp with time zone,
    completed_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL,
    channel character varying(16) DEFAULT 'sms'::character varying NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL,
    sender_user_id character varying(36)
);

ALTER TABLE ONLY public.sms_campaigns FORCE ROW LEVEL SECURITY;


--
-- Name: sms_opt_outs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sms_opt_outs (
    phone_number character varying(32) NOT NULL,
    source character varying(40) NOT NULL,
    created_at timestamp with time zone NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.sms_opt_outs FORCE ROW LEVEL SECURITY;


--
-- Name: sms_templates; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sms_templates (
    id character varying(36) NOT NULL,
    name character varying(120) NOT NULL,
    body text NOT NULL,
    version integer NOT NULL,
    active boolean NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.sms_templates FORCE ROW LEVEL SECURITY;


--
-- Name: user_presence; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.user_presence (
    user_id character varying(36) NOT NULL,
    state character varying(32) NOT NULL,
    current_page character varying(40),
    current_lead_id character varying(64),
    current_call_id character varying(36),
    last_heartbeat_at timestamp with time zone NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.user_presence FORCE ROW LEVEL SECURITY;


--
-- Name: users; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.users (
    id character varying(36) NOT NULL,
    email character varying(320) NOT NULL,
    display_name character varying(120) NOT NULL,
    role character varying(24) NOT NULL,
    active boolean NOT NULL,
    created_at timestamp with time zone NOT NULL,
    username character varying(80) NOT NULL,
    profile_completed_at timestamp with time zone,
    password_hash text DEFAULT ''::text NOT NULL,
    supabase_user_id character varying(36),
    last_session_activity_at timestamp with time zone,
    token_version integer DEFAULT 0 NOT NULL,
    CONSTRAINT ck_users_owner_rep_role CHECK (((role)::text = ANY ((ARRAY['owner'::character varying, 'rep'::character varying])::text[])))
);

ALTER TABLE ONLY public.users FORCE ROW LEVEL SECURITY;


--
-- Name: voice_pending_actions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.voice_pending_actions (
    id character varying(36) NOT NULL,
    user_id character varying(36) NOT NULL,
    action_type character varying(40) NOT NULL,
    payload_json json NOT NULL,
    status character varying(16) NOT NULL,
    result_json json,
    created_at timestamp with time zone NOT NULL,
    resolved_at timestamp with time zone,
    resolved_by_user_id character varying(36),
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.voice_pending_actions FORCE ROW LEVEL SECURITY;


--
-- Name: wa_engine_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.wa_engine_state (
    id text DEFAULT 'default'::text NOT NULL,
    last_polled_at timestamp with time zone DEFAULT '1970-01-01 00:00:00+00'::timestamp with time zone NOT NULL,
    organization_id character varying(36) DEFAULT NULLIF(current_setting('app.organization_id'::text, true), ''::text) NOT NULL
);

ALTER TABLE ONLY public.wa_engine_state FORCE ROW LEVEL SECURITY;


--
-- Name: account_invitations account_invitations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_invitations
    ADD CONSTRAINT account_invitations_pkey PRIMARY KEY (id);


--
-- Name: activity_events activity_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.activity_events
    ADD CONSTRAINT activity_events_pkey PRIMARY KEY (id);


--
-- Name: ai_draft_settings ai_draft_settings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ai_draft_settings
    ADD CONSTRAINT ai_draft_settings_pkey PRIMARY KEY (organization_id, user_id);


--
-- Name: ai_drafts ai_drafts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ai_drafts
    ADD CONSTRAINT ai_drafts_pkey PRIMARY KEY (id);


--
-- Name: api_key_pool_entries api_key_pool_entries_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.api_key_pool_entries
    ADD CONSTRAINT api_key_pool_entries_pkey PRIMARY KEY (id);


--
-- Name: api_key_usage_events api_key_usage_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.api_key_usage_events
    ADD CONSTRAINT api_key_usage_events_pkey PRIMARY KEY (id);


--
-- Name: bridge_keys bridge_keys_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bridge_keys
    ADD CONSTRAINT bridge_keys_pkey PRIMARY KEY (id);


--
-- Name: call_recordings call_recordings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.call_recordings
    ADD CONSTRAINT call_recordings_pkey PRIMARY KEY (id);


--
-- Name: call_sessions call_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.call_sessions
    ADD CONSTRAINT call_sessions_pkey PRIMARY KEY (id);


--
-- Name: call_transcripts call_transcripts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.call_transcripts
    ADD CONSTRAINT call_transcripts_pkey PRIMARY KEY (id);


--
-- Name: cascade_attempts cascade_attempts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cascade_attempts
    ADD CONSTRAINT cascade_attempts_pkey PRIMARY KEY (id);


--
-- Name: cascade_runs cascade_runs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cascade_runs
    ADD CONSTRAINT cascade_runs_pkey PRIMARY KEY (id);


--
-- Name: cascade_user_settings cascade_user_settings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cascade_user_settings
    ADD CONSTRAINT cascade_user_settings_pkey PRIMARY KEY (organization_id, user_id);


--
-- Name: crm_sessions crm_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_sessions
    ADD CONSTRAINT crm_sessions_pkey PRIMARY KEY (id);


--
-- Name: email_campaign_recipients email_campaign_recipients_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.email_campaign_recipients
    ADD CONSTRAINT email_campaign_recipients_pkey PRIMARY KEY (id);


--
-- Name: email_campaigns email_campaigns_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.email_campaigns
    ADD CONSTRAINT email_campaigns_pkey PRIMARY KEY (id);


--
-- Name: email_opt_outs email_opt_outs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.email_opt_outs
    ADD CONSTRAINT email_opt_outs_pkey PRIMARY KEY (organization_id, email_address);


--
-- Name: email_tracking email_tracking_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.email_tracking
    ADD CONSTRAINT email_tracking_pkey PRIMARY KEY (token);


--
-- Name: lead_cascade_settings lead_cascade_settings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_cascade_settings
    ADD CONSTRAINT lead_cascade_settings_pkey PRIMARY KEY (organization_id, lead_id);


--
-- Name: lead_contact_identities lead_contact_identities_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_contact_identities
    ADD CONSTRAINT lead_contact_identities_pkey PRIMARY KEY (id);


--
-- Name: lead_documents lead_documents_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_documents
    ADD CONSTRAINT lead_documents_pkey PRIMARY KEY (id);


--
-- Name: lead_scores lead_scores_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_scores
    ADD CONSTRAINT lead_scores_pkey PRIMARY KEY (organization_id, lead_id);


--
-- Name: lead_sheets lead_sheets_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_sheets
    ADD CONSTRAINT lead_sheets_pkey PRIMARY KEY (id);


--
-- Name: leads leads_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.leads
    ADD CONSTRAINT leads_pkey PRIMARY KEY (id);


--
-- Name: mail_folders mail_folders_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mail_folders
    ADD CONSTRAINT mail_folders_pkey PRIMARY KEY (id);


--
-- Name: mail_messages mail_messages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mail_messages
    ADD CONSTRAINT mail_messages_pkey PRIMARY KEY (id);


--
-- Name: mailboxes mailboxes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mailboxes
    ADD CONSTRAINT mailboxes_pkey PRIMARY KEY (id);


--
-- Name: mca_learning_events mca_learning_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mca_learning_events
    ADD CONSTRAINT mca_learning_events_pkey PRIMARY KEY (organization_id, originator_name, originator_id, revision);


--
-- Name: message_templates message_templates_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.message_templates
    ADD CONSTRAINT message_templates_pkey PRIMARY KEY (id);


--
-- Name: notifications notifications_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notifications
    ADD CONSTRAINT notifications_pkey PRIMARY KEY (id);


--
-- Name: organization_memberships organization_memberships_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organization_memberships
    ADD CONSTRAINT organization_memberships_pkey PRIMARY KEY (organization_id, user_id);


--
-- Name: organizations organizations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organizations
    ADD CONSTRAINT organizations_pkey PRIMARY KEY (id);


--
-- Name: organizations organizations_slug_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organizations
    ADD CONSTRAINT organizations_slug_key UNIQUE (slug);


--
-- Name: outbound_reservations outbound_reservations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.outbound_reservations
    ADD CONSTRAINT outbound_reservations_pkey PRIMARY KEY (organization_id, operation_key);


--
-- Name: phone_call_logs phone_call_logs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.phone_call_logs
    ADD CONSTRAINT phone_call_logs_pkey PRIMARY KEY (id);


--
-- Name: phone_classifications phone_classifications_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.phone_classifications
    ADD CONSTRAINT phone_classifications_pkey PRIMARY KEY (organization_id, phone_number);


--
-- Name: phone_messages phone_messages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.phone_messages
    ADD CONSTRAINT phone_messages_pkey PRIMARY KEY (id);


--
-- Name: roles roles_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.roles
    ADD CONSTRAINT roles_pkey PRIMARY KEY (id);


--
-- Name: scan_company_results scan_company_results_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.scan_company_results
    ADD CONSTRAINT scan_company_results_pkey PRIMARY KEY (id);


--
-- Name: scan_documents scan_documents_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.scan_documents
    ADD CONSTRAINT scan_documents_pkey PRIMARY KEY (id);


--
-- Name: scan_field_results scan_field_results_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.scan_field_results
    ADD CONSTRAINT scan_field_results_pkey PRIMARY KEY (id);


--
-- Name: scan_jobs scan_jobs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.scan_jobs
    ADD CONSTRAINT scan_jobs_pkey PRIMARY KEY (id);


--
-- Name: send_log send_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.send_log
    ADD CONSTRAINT send_log_pkey PRIMARY KEY (id);


--
-- Name: sender_identities sender_identities_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sender_identities
    ADD CONSTRAINT sender_identities_pkey PRIMARY KEY (id);


--
-- Name: sms_campaign_recipients sms_campaign_recipients_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sms_campaign_recipients
    ADD CONSTRAINT sms_campaign_recipients_pkey PRIMARY KEY (id);


--
-- Name: sms_campaigns sms_campaigns_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sms_campaigns
    ADD CONSTRAINT sms_campaigns_pkey PRIMARY KEY (id);


--
-- Name: sms_opt_outs sms_opt_outs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sms_opt_outs
    ADD CONSTRAINT sms_opt_outs_pkey PRIMARY KEY (organization_id, phone_number);


--
-- Name: sms_templates sms_templates_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sms_templates
    ADD CONSTRAINT sms_templates_pkey PRIMARY KEY (id);



--
-- Name: roles uq_role_organization_name; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.roles
    ADD CONSTRAINT uq_role_organization_name UNIQUE (organization_id, name);


--
-- Name: api_key_pool_entries uq_tenant_api_key_pool_entries_uq_provider_secret_hash; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.api_key_pool_entries
    ADD CONSTRAINT uq_tenant_api_key_pool_entries_uq_provider_secret_hash UNIQUE (organization_id, provider, secret_hash);


--
-- Name: bridge_keys uq_tenant_bridge_keys_bridge_keys_kind_key_hash_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bridge_keys
    ADD CONSTRAINT uq_tenant_bridge_keys_bridge_keys_kind_key_hash_key UNIQUE (organization_id, kind, key_hash);


--
-- Name: call_recordings uq_tenant_call_recordings_call_recordings_checksum_sha256_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.call_recordings
    ADD CONSTRAINT uq_tenant_call_recordings_call_recordings_checksum_sha256_key UNIQUE (organization_id, checksum_sha256);


--
-- Name: lead_contact_identities uq_tenant_lead_contact_identities_lead_contact_identities_kind_; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_contact_identities
    ADD CONSTRAINT uq_tenant_lead_contact_identities_lead_contact_identities_kind_ UNIQUE (organization_id, kind, normalized_value);


--
-- Name: lead_documents uq_tenant_lead_documents_lead_documents_lead_id_sha256_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_documents
    ADD CONSTRAINT uq_tenant_lead_documents_lead_documents_lead_id_sha256_key UNIQUE (organization_id, lead_id, sha256);


--
-- Name: lead_documents uq_tenant_lead_documents_lead_documents_object_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_documents
    ADD CONSTRAINT uq_tenant_lead_documents_lead_documents_object_key_key UNIQUE (organization_id, object_key);


--
-- Name: mail_folders uq_tenant_mail_folders_mail_folders_mailbox_id_remote_name_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mail_folders
    ADD CONSTRAINT uq_tenant_mail_folders_mail_folders_mailbox_id_remote_name_key UNIQUE (organization_id, mailbox_id, remote_name);


--
-- Name: mail_messages uq_tenant_mail_messages_mail_messages_folder_id_remote_uid_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mail_messages
    ADD CONSTRAINT uq_tenant_mail_messages_mail_messages_folder_id_remote_uid_key UNIQUE (organization_id, folder_id, remote_uid);


--
-- Name: message_templates uq_tenant_message_templates_message_templates_channel_name_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.message_templates
    ADD CONSTRAINT uq_tenant_message_templates_message_templates_channel_name_key UNIQUE (organization_id, channel, name);


--
-- Name: phone_call_logs uq_tenant_phone_call_logs_phone_call_logs_device_id_call_key_ke; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.phone_call_logs
    ADD CONSTRAINT uq_tenant_phone_call_logs_phone_call_logs_device_id_call_key_ke UNIQUE (organization_id, device_id, call_key);


--
-- Name: phone_messages uq_tenant_phone_messages_phone_messages_device_id_remote_handle; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.phone_messages
    ADD CONSTRAINT uq_tenant_phone_messages_phone_messages_device_id_remote_handle UNIQUE (organization_id, device_id, remote_handle);


--
-- Name: scan_company_results uq_tenant_scan_company_results_scan_company_results_scan_job_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.scan_company_results
    ADD CONSTRAINT uq_tenant_scan_company_results_scan_company_results_scan_job_id UNIQUE (organization_id, scan_job_id, company_key);


--
-- Name: scan_documents uq_tenant_scan_documents_scan_documents_object_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.scan_documents
    ADD CONSTRAINT uq_tenant_scan_documents_scan_documents_object_key_key UNIQUE (organization_id, object_key);


--
-- Name: scan_documents uq_tenant_scan_documents_scan_documents_scan_job_id_source_id_k; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.scan_documents
    ADD CONSTRAINT uq_tenant_scan_documents_scan_documents_scan_job_id_source_id_k UNIQUE (organization_id, scan_job_id, source_id);


--
-- Name: sender_identities uq_tenant_sender_identities_uq_identity_per_user; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sender_identities
    ADD CONSTRAINT uq_tenant_sender_identities_uq_identity_per_user UNIQUE (organization_id, user_id, email_address);



--
-- Name: sms_templates uq_tenant_sms_templates_sms_templates_name_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sms_templates
    ADD CONSTRAINT uq_tenant_sms_templates_sms_templates_name_key UNIQUE (organization_id, name);


--
-- Name: user_presence user_presence_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_presence
    ADD CONSTRAINT user_presence_pkey PRIMARY KEY (organization_id, user_id);


--
-- Name: users users_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_pkey PRIMARY KEY (id);


--
-- Name: voice_pending_actions voice_pending_actions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.voice_pending_actions
    ADD CONSTRAINT voice_pending_actions_pkey PRIMARY KEY (id);


--
-- Name: wa_engine_state wa_engine_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.wa_engine_state
    ADD CONSTRAINT wa_engine_state_pkey PRIMARY KEY (organization_id, id);


--
-- Name: email_campaign_recipients_sender_mailbox_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX email_campaign_recipients_sender_mailbox_idx ON public.email_campaign_recipients USING btree (sender_mailbox_id);


--
-- Name: email_campaign_recipients_sender_user_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX email_campaign_recipients_sender_user_idx ON public.email_campaign_recipients USING btree (sender_user_id);


--
-- Name: ix_account_invitations_created_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_account_invitations_created_at ON public.account_invitations USING btree (created_at);


--
-- Name: ix_account_invitations_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_account_invitations_organization_id ON public.account_invitations USING btree (organization_id);


--
-- Name: ix_activity_events_actor_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_activity_events_actor_user_id ON public.activity_events USING btree (actor_user_id);


--
-- Name: ix_activity_events_event_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_activity_events_event_type ON public.activity_events USING btree (event_type);


--
-- Name: ix_activity_events_lead_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_activity_events_lead_id ON public.activity_events USING btree (lead_id);


--
-- Name: ix_activity_events_occurred_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_activity_events_occurred_at ON public.activity_events USING btree (occurred_at);


--
-- Name: ix_activity_events_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_activity_events_organization_id ON public.activity_events USING btree (organization_id);


--
-- Name: ix_ai_draft_settings_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ai_draft_settings_organization_id ON public.ai_draft_settings USING btree (organization_id);


--
-- Name: ix_ai_drafts_channel; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ai_drafts_channel ON public.ai_drafts USING btree (channel);


--
-- Name: ix_ai_drafts_created_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ai_drafts_created_at ON public.ai_drafts USING btree (created_at);


--
-- Name: ix_ai_drafts_lead_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ai_drafts_lead_id ON public.ai_drafts USING btree (lead_id);


--
-- Name: ix_ai_drafts_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ai_drafts_organization_id ON public.ai_drafts USING btree (organization_id);


--
-- Name: ix_ai_drafts_requested_by_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ai_drafts_requested_by_user_id ON public.ai_drafts USING btree (requested_by_user_id);


--
-- Name: ix_ai_drafts_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ai_drafts_status ON public.ai_drafts USING btree (status);


--
-- Name: ix_api_key_pool_entries_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_api_key_pool_entries_active ON public.api_key_pool_entries USING btree (active);


--
-- Name: ix_api_key_pool_entries_added_by_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_api_key_pool_entries_added_by_user_id ON public.api_key_pool_entries USING btree (added_by_user_id);


--
-- Name: ix_api_key_pool_entries_cooldown_until; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_api_key_pool_entries_cooldown_until ON public.api_key_pool_entries USING btree (cooldown_until);


--
-- Name: ix_api_key_pool_entries_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_api_key_pool_entries_organization_id ON public.api_key_pool_entries USING btree (organization_id);


--
-- Name: ix_api_key_pool_entries_provider; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_api_key_pool_entries_provider ON public.api_key_pool_entries USING btree (provider);


--
-- Name: ix_api_key_pool_entries_secret_hash; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_api_key_pool_entries_secret_hash ON public.api_key_pool_entries USING btree (secret_hash);


--
-- Name: ix_api_key_usage_events_event_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_api_key_usage_events_event_type ON public.api_key_usage_events USING btree (event_type);


--
-- Name: ix_api_key_usage_events_key_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_api_key_usage_events_key_id ON public.api_key_usage_events USING btree (key_id);


--
-- Name: ix_api_key_usage_events_occurred_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_api_key_usage_events_occurred_at ON public.api_key_usage_events USING btree (occurred_at);


--
-- Name: ix_api_key_usage_events_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_api_key_usage_events_organization_id ON public.api_key_usage_events USING btree (organization_id);


--
-- Name: ix_api_key_usage_events_provider; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_api_key_usage_events_provider ON public.api_key_usage_events USING btree (provider);


--
-- Name: ix_bridge_keys_key_hash; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_bridge_keys_key_hash ON public.bridge_keys USING btree (key_hash);


--
-- Name: ix_bridge_keys_kind; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_bridge_keys_kind ON public.bridge_keys USING btree (kind);


--
-- Name: ix_bridge_keys_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_bridge_keys_organization_id ON public.bridge_keys USING btree (organization_id);


--
-- Name: ix_bridge_keys_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_bridge_keys_user_id ON public.bridge_keys USING btree (user_id);


--
-- Name: ix_call_recordings_call_session_id; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_call_recordings_call_session_id ON public.call_recordings USING btree (organization_id, call_session_id);


--
-- Name: ix_call_recordings_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_call_recordings_organization_id ON public.call_recordings USING btree (organization_id);


--
-- Name: ix_call_recordings_transcript_state; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_call_recordings_transcript_state ON public.call_recordings USING btree (transcript_state);


--
-- Name: ix_call_sessions_device_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_call_sessions_device_id ON public.call_sessions USING btree (device_id);


--
-- Name: ix_call_sessions_lead_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_call_sessions_lead_id ON public.call_sessions USING btree (lead_id);


--
-- Name: ix_call_sessions_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_call_sessions_organization_id ON public.call_sessions USING btree (organization_id);


--
-- Name: ix_call_sessions_state; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_call_sessions_state ON public.call_sessions USING btree (state);


--
-- Name: ix_call_sessions_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_call_sessions_user_id ON public.call_sessions USING btree (user_id);


--
-- Name: ix_call_transcripts_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_call_transcripts_organization_id ON public.call_transcripts USING btree (organization_id);


--
-- Name: ix_call_transcripts_recording_id; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_call_transcripts_recording_id ON public.call_transcripts USING btree (organization_id, recording_id);


--
-- Name: ix_cascade_attempts_attempted_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cascade_attempts_attempted_at ON public.cascade_attempts USING btree (attempted_at);


--
-- Name: ix_cascade_attempts_channel; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cascade_attempts_channel ON public.cascade_attempts USING btree (channel);


--
-- Name: ix_cascade_attempts_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cascade_attempts_organization_id ON public.cascade_attempts USING btree (organization_id);


--
-- Name: ix_cascade_attempts_run_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cascade_attempts_run_id ON public.cascade_attempts USING btree (run_id);


--
-- Name: ix_cascade_attempts_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cascade_attempts_status ON public.cascade_attempts USING btree (status);


--
-- Name: ix_cascade_runs_lead_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cascade_runs_lead_id ON public.cascade_runs USING btree (lead_id);


--
-- Name: ix_cascade_runs_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cascade_runs_organization_id ON public.cascade_runs USING btree (organization_id);


--
-- Name: ix_cascade_runs_outcome; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cascade_runs_outcome ON public.cascade_runs USING btree (outcome);


--
-- Name: ix_cascade_runs_started_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cascade_runs_started_at ON public.cascade_runs USING btree (started_at);


--
-- Name: ix_cascade_runs_state; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cascade_runs_state ON public.cascade_runs USING btree (state);


--
-- Name: ix_cascade_runs_triggered_by_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cascade_runs_triggered_by_user_id ON public.cascade_runs USING btree (triggered_by_user_id);


--
-- Name: ix_cascade_user_settings_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cascade_user_settings_organization_id ON public.cascade_user_settings USING btree (organization_id);


--
-- Name: ix_crm_sessions_expires_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_crm_sessions_expires_at ON public.crm_sessions USING btree (expires_at);


--
-- Name: ix_crm_sessions_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_crm_sessions_user_id ON public.crm_sessions USING btree (user_id);


--
-- Name: ix_email_campaign_recipients_campaign_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_email_campaign_recipients_campaign_id ON public.email_campaign_recipients USING btree (campaign_id);


--
-- Name: ix_email_campaign_recipients_email_address; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_email_campaign_recipients_email_address ON public.email_campaign_recipients USING btree (email_address);


--
-- Name: ix_email_campaign_recipients_lead_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_email_campaign_recipients_lead_id ON public.email_campaign_recipients USING btree (lead_id);


--
-- Name: ix_email_campaign_recipients_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_email_campaign_recipients_organization_id ON public.email_campaign_recipients USING btree (organization_id);


--
-- Name: ix_email_campaign_recipients_scheduled_for; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_email_campaign_recipients_scheduled_for ON public.email_campaign_recipients USING btree (scheduled_for);


--
-- Name: ix_email_campaign_recipients_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_email_campaign_recipients_status ON public.email_campaign_recipients USING btree (status);


--
-- Name: ix_email_campaigns_mailbox_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_email_campaigns_mailbox_id ON public.email_campaigns USING btree (mailbox_id);


--
-- Name: ix_email_campaigns_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_email_campaigns_organization_id ON public.email_campaigns USING btree (organization_id);


--
-- Name: ix_email_campaigns_owner_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_email_campaigns_owner_user_id ON public.email_campaigns USING btree (owner_user_id);


--
-- Name: ix_email_campaigns_sender_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_email_campaigns_sender_user_id ON public.email_campaigns USING btree (sender_user_id);


--
-- Name: ix_email_campaigns_state; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_email_campaigns_state ON public.email_campaigns USING btree (state);


--
-- Name: ix_email_opt_outs_lead_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_email_opt_outs_lead_id ON public.email_opt_outs USING btree (lead_id);


--
-- Name: ix_email_opt_outs_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_email_opt_outs_organization_id ON public.email_opt_outs USING btree (organization_id);


--
-- Name: ix_email_tracking_first_opened_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_email_tracking_first_opened_at ON public.email_tracking USING btree (first_opened_at);


--
-- Name: ix_email_tracking_last_opened_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_email_tracking_last_opened_at ON public.email_tracking USING btree (last_opened_at);


--
-- Name: ix_email_tracking_lead_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_email_tracking_lead_id ON public.email_tracking USING btree (lead_id);


--
-- Name: ix_email_tracking_message_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_email_tracking_message_id ON public.email_tracking USING btree (message_id);


--
-- Name: ix_email_tracking_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_email_tracking_organization_id ON public.email_tracking USING btree (organization_id);


--
-- Name: ix_email_tracking_recipient_email; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_email_tracking_recipient_email ON public.email_tracking USING btree (recipient_email);


--
-- Name: ix_lead_cascade_settings_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lead_cascade_settings_organization_id ON public.lead_cascade_settings USING btree (organization_id);


--
-- Name: ix_lead_contact_identities_kind; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lead_contact_identities_kind ON public.lead_contact_identities USING btree (kind);


--
-- Name: ix_lead_contact_identities_lead_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lead_contact_identities_lead_id ON public.lead_contact_identities USING btree (lead_id);


--
-- Name: ix_lead_contact_identities_normalized_value; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lead_contact_identities_normalized_value ON public.lead_contact_identities USING btree (normalized_value);


--
-- Name: ix_lead_contact_identities_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lead_contact_identities_organization_id ON public.lead_contact_identities USING btree (organization_id);


--
-- Name: ix_lead_documents_category; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lead_documents_category ON public.lead_documents USING btree (category);


--
-- Name: ix_lead_documents_created_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lead_documents_created_at ON public.lead_documents USING btree (created_at);


--
-- Name: ix_lead_documents_deleted_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lead_documents_deleted_at ON public.lead_documents USING btree (deleted_at);


--
-- Name: ix_lead_documents_lead_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lead_documents_lead_id ON public.lead_documents USING btree (lead_id);


--
-- Name: ix_lead_documents_lead_sha256; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lead_documents_lead_sha256 ON public.lead_documents USING btree (lead_id, sha256);


--
-- Name: ix_lead_documents_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lead_documents_organization_id ON public.lead_documents USING btree (organization_id);


--
-- Name: ix_lead_documents_scan_job_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lead_documents_scan_job_id ON public.lead_documents USING btree (scan_job_id);


--
-- Name: ix_lead_documents_sha256; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lead_documents_sha256 ON public.lead_documents USING btree (sha256);


--
-- Name: ix_lead_documents_statement_month; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lead_documents_statement_month ON public.lead_documents USING btree (statement_month);


--
-- Name: ix_lead_documents_uploaded_by_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lead_documents_uploaded_by_user_id ON public.lead_documents USING btree (uploaded_by_user_id);


--
-- Name: ix_lead_scores_computed_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lead_scores_computed_at ON public.lead_scores USING btree (computed_at);


--
-- Name: ix_lead_scores_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lead_scores_organization_id ON public.lead_scores USING btree (organization_id);


--
-- Name: ix_lead_scores_total; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lead_scores_total ON public.lead_scores USING btree (total);


--
-- Name: ix_lead_sheets_archived; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lead_sheets_archived ON public.lead_sheets USING btree (archived);


--
-- Name: ix_lead_sheets_created_by_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lead_sheets_created_by_user_id ON public.lead_sheets USING btree (created_by_user_id);


--
-- Name: ix_lead_sheets_name; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_lead_sheets_name ON public.lead_sheets USING btree (organization_id, name);


--
-- Name: ix_lead_sheets_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lead_sheets_organization_id ON public.lead_sheets USING btree (organization_id);


--
-- Name: ix_lead_sheets_updated_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_lead_sheets_updated_at ON public.lead_sheets USING btree (updated_at);


--
-- Name: ix_leads_approval_amount; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_leads_approval_amount ON public.leads USING btree (approval_amount);


--
-- Name: ix_leads_do_not_engage; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_leads_do_not_engage ON public.leads USING btree (do_not_engage);


--
-- Name: ix_leads_ending_balance_amount; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_leads_ending_balance_amount ON public.leads USING btree (ending_balance_amount);


--
-- Name: ix_leads_external_id; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_leads_external_id ON public.leads USING btree (organization_id, external_id);


--
-- Name: ix_leads_favorite; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_leads_favorite ON public.leads USING btree (favorite);


--
-- Name: ix_leads_followup_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_leads_followup_at ON public.leads USING btree (followup_at);


--
-- Name: ix_leads_last_activity_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_leads_last_activity_at ON public.leads USING btree (last_activity_at);


--
-- Name: ix_leads_monthly_deposits_amount; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_leads_monthly_deposits_amount ON public.leads USING btree (monthly_deposits_amount);


--
-- Name: ix_leads_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_leads_organization_id ON public.leads USING btree (organization_id);


--
-- Name: ix_leads_owner_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_leads_owner_user_id ON public.leads USING btree (owner_user_id);


--
-- Name: ix_leads_revenue_amount; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_leads_revenue_amount ON public.leads USING btree (revenue_amount);


--
-- Name: ix_leads_sheet_name; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_leads_sheet_name ON public.leads USING btree (sheet_name);


--
-- Name: ix_leads_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_leads_status ON public.leads USING btree (status);


--
-- Name: ix_leads_unsubscribed; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_leads_unsubscribed ON public.leads USING btree (unsubscribed);


--
-- Name: ix_leads_updated_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_leads_updated_at ON public.leads USING btree (updated_at);


--
-- Name: ix_mail_folders_mailbox_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_mail_folders_mailbox_id ON public.mail_folders USING btree (mailbox_id);


--
-- Name: ix_mail_folders_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_mail_folders_organization_id ON public.mail_folders USING btree (organization_id);


--
-- Name: ix_mail_messages_folder_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_mail_messages_folder_id ON public.mail_messages USING btree (folder_id);


--
-- Name: ix_mail_messages_imported_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_mail_messages_imported_at ON public.mail_messages USING btree (imported_at);


--
-- Name: ix_mail_messages_in_reply_to; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_mail_messages_in_reply_to ON public.mail_messages USING btree (in_reply_to);


--
-- Name: ix_mail_messages_mailbox_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_mail_messages_mailbox_id ON public.mail_messages USING btree (mailbox_id);


--
-- Name: ix_mail_messages_message_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_mail_messages_message_id ON public.mail_messages USING btree (message_id);


--
-- Name: ix_mail_messages_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_mail_messages_organization_id ON public.mail_messages USING btree (organization_id);


--
-- Name: ix_mail_messages_received_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_mail_messages_received_at ON public.mail_messages USING btree (received_at);


--
-- Name: ix_mail_messages_sent_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_mail_messages_sent_at ON public.mail_messages USING btree (sent_at);


--
-- Name: ix_mailboxes_email_address; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_mailboxes_email_address ON public.mailboxes USING btree (organization_id, email_address);


--
-- Name: ix_mailboxes_last_sync_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_mailboxes_last_sync_at ON public.mailboxes USING btree (last_sync_at);


--
-- Name: ix_mailboxes_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_mailboxes_organization_id ON public.mailboxes USING btree (organization_id);


--
-- Name: ix_mailboxes_owner_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_mailboxes_owner_user_id ON public.mailboxes USING btree (owner_user_id);


--
-- Name: ix_mailboxes_sync_state; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_mailboxes_sync_state ON public.mailboxes USING btree (sync_state);


--
-- Name: ix_message_templates_channel_state; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_message_templates_channel_state ON public.message_templates USING btree (channel, published, archived);


--
-- Name: ix_message_templates_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_message_templates_organization_id ON public.message_templates USING btree (organization_id);


--
-- Name: ix_notifications_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_notifications_organization_id ON public.notifications USING btree (organization_id);


--
-- Name: ix_organization_memberships_role_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_organization_memberships_role_id ON public.organization_memberships USING btree (role_id);


--
-- Name: ix_organization_memberships_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_organization_memberships_user_id ON public.organization_memberships USING btree (user_id);


--
-- Name: ix_outbound_parent_state; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_outbound_parent_state ON public.outbound_reservations USING btree (organization_id, scope, parent_id, state);


--
-- Name: ix_phone_call_logs_device_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_phone_call_logs_device_id ON public.phone_call_logs USING btree (device_id);


--
-- Name: ix_phone_call_logs_direction; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_phone_call_logs_direction ON public.phone_call_logs USING btree (direction);


--
-- Name: ix_phone_call_logs_imported_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_phone_call_logs_imported_at ON public.phone_call_logs USING btree (imported_at);


--
-- Name: ix_phone_call_logs_inbound_processed_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_phone_call_logs_inbound_processed_at ON public.phone_call_logs USING btree (inbound_processed_at);


--
-- Name: ix_phone_call_logs_lead_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_phone_call_logs_lead_id ON public.phone_call_logs USING btree (lead_id);


--
-- Name: ix_phone_call_logs_occurred_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_phone_call_logs_occurred_at ON public.phone_call_logs USING btree (occurred_at);


--
-- Name: ix_phone_call_logs_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_phone_call_logs_organization_id ON public.phone_call_logs USING btree (organization_id);


--
-- Name: ix_phone_call_logs_phone_number; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_phone_call_logs_phone_number ON public.phone_call_logs USING btree (phone_number);


--
-- Name: ix_phone_classifications_classification; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_phone_classifications_classification ON public.phone_classifications USING btree (classification);


--
-- Name: ix_phone_classifications_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_phone_classifications_organization_id ON public.phone_classifications USING btree (organization_id);


--
-- Name: ix_phone_classifications_verified_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_phone_classifications_verified_at ON public.phone_classifications USING btree (verified_at);


--
-- Name: ix_phone_messages_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_phone_messages_organization_id ON public.phone_messages USING btree (organization_id);


--
-- Name: ix_roles_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_roles_organization_id ON public.roles USING btree (organization_id);


--
-- Name: ix_roles_system_name; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_roles_system_name ON public.roles USING btree (system_name);


--
-- Name: ix_scan_company_results_job; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_scan_company_results_job ON public.scan_company_results USING btree (scan_job_id);


--
-- Name: ix_scan_company_results_job_committed; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_scan_company_results_job_committed ON public.scan_company_results USING btree (scan_job_id, committed);


--
-- Name: ix_scan_company_results_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_scan_company_results_organization_id ON public.scan_company_results USING btree (organization_id);


--
-- Name: ix_scan_documents_job; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_scan_documents_job ON public.scan_documents USING btree (scan_job_id);


--
-- Name: ix_scan_documents_job_company; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_scan_documents_job_company ON public.scan_documents USING btree (scan_job_id, company_key);


--
-- Name: ix_scan_documents_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_scan_documents_organization_id ON public.scan_documents USING btree (organization_id);


--
-- Name: ix_scan_documents_sha256; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_scan_documents_sha256 ON public.scan_documents USING btree (sha256);


--
-- Name: ix_scan_field_results_company; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_scan_field_results_company ON public.scan_field_results USING btree (scan_company_result_id);


--
-- Name: ix_scan_field_results_company_selected; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_scan_field_results_company_selected ON public.scan_field_results USING btree (scan_company_result_id, selected);


--
-- Name: ix_scan_field_results_field; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_scan_field_results_field ON public.scan_field_results USING btree (field_name);


--
-- Name: ix_scan_field_results_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_scan_field_results_organization_id ON public.scan_field_results USING btree (organization_id);


--
-- Name: ix_scan_jobs_created_by_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_scan_jobs_created_by_user_id ON public.scan_jobs USING btree (created_by_user_id);


--
-- Name: ix_scan_jobs_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_scan_jobs_organization_id ON public.scan_jobs USING btree (organization_id);


--
-- Name: ix_scan_jobs_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_scan_jobs_status ON public.scan_jobs USING btree (status);


--
-- Name: ix_send_log_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_send_log_organization_id ON public.send_log USING btree (organization_id);


--
-- Name: ix_sender_identities_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sender_identities_organization_id ON public.sender_identities USING btree (organization_id);


--
-- Name: ix_sender_identities_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sender_identities_user_id ON public.sender_identities USING btree (user_id);


--
-- Name: ix_sms_campaign_recipients_campaign_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sms_campaign_recipients_campaign_id ON public.sms_campaign_recipients USING btree (campaign_id);


--
-- Name: ix_sms_campaign_recipients_device_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sms_campaign_recipients_device_id ON public.sms_campaign_recipients USING btree (device_id);


--
-- Name: ix_sms_campaign_recipients_lead_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sms_campaign_recipients_lead_id ON public.sms_campaign_recipients USING btree (lead_id);


--
-- Name: ix_sms_campaign_recipients_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sms_campaign_recipients_organization_id ON public.sms_campaign_recipients USING btree (organization_id);


--
-- Name: ix_sms_campaign_recipients_phone_number; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sms_campaign_recipients_phone_number ON public.sms_campaign_recipients USING btree (phone_number);


--
-- Name: ix_sms_campaign_recipients_scheduled_for; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sms_campaign_recipients_scheduled_for ON public.sms_campaign_recipients USING btree (scheduled_for);


--
-- Name: ix_sms_campaign_recipients_sent_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sms_campaign_recipients_sent_at ON public.sms_campaign_recipients USING btree (sent_at);


--
-- Name: ix_sms_campaign_recipients_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sms_campaign_recipients_status ON public.sms_campaign_recipients USING btree (status);


--
-- Name: ix_sms_campaigns_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sms_campaigns_organization_id ON public.sms_campaigns USING btree (organization_id);


--
-- Name: ix_sms_campaigns_owner_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sms_campaigns_owner_user_id ON public.sms_campaigns USING btree (owner_user_id);


--
-- Name: ix_sms_campaigns_sender_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sms_campaigns_sender_user_id ON public.sms_campaigns USING btree (sender_user_id);


--
-- Name: ix_sms_campaigns_state; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sms_campaigns_state ON public.sms_campaigns USING btree (state);


--
-- Name: ix_sms_opt_outs_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sms_opt_outs_organization_id ON public.sms_opt_outs USING btree (organization_id);


--
-- Name: ix_sms_templates_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sms_templates_organization_id ON public.sms_templates USING btree (organization_id);


--
-- Name: ix_user_presence_last_heartbeat_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_user_presence_last_heartbeat_at ON public.user_presence USING btree (last_heartbeat_at);


--
-- Name: ix_user_presence_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_user_presence_organization_id ON public.user_presence USING btree (organization_id);


--
-- Name: ix_users_email; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_users_email ON public.users USING btree (email);


--
-- Name: ix_users_role; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_users_role ON public.users USING btree (role);


--
-- Name: ix_voice_pending_actions_action_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_voice_pending_actions_action_type ON public.voice_pending_actions USING btree (action_type);


--
-- Name: ix_voice_pending_actions_created_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_voice_pending_actions_created_at ON public.voice_pending_actions USING btree (created_at);


--
-- Name: ix_voice_pending_actions_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_voice_pending_actions_organization_id ON public.voice_pending_actions USING btree (organization_id);


--
-- Name: ix_voice_pending_actions_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_voice_pending_actions_status ON public.voice_pending_actions USING btree (status);


--
-- Name: ix_voice_pending_actions_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_voice_pending_actions_user_id ON public.voice_pending_actions USING btree (user_id);


--
-- Name: ix_wa_engine_state_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_wa_engine_state_organization_id ON public.wa_engine_state USING btree (organization_id);


--
-- Name: lead_contact_identities_invalid_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX lead_contact_identities_invalid_idx ON public.lead_contact_identities USING btree (invalid);


--
-- Name: lead_contact_identities_whatsapp_sweep_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX lead_contact_identities_whatsapp_sweep_idx ON public.lead_contact_identities USING btree (kind, whatsapp_checked_at, created_at);


--
-- Name: mail_messages_unprocessed_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mail_messages_unprocessed_idx ON public.mail_messages USING btree (inbound_processed_at);


--
-- Name: notifications_user_unread_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX notifications_user_unread_idx ON public.notifications USING btree (user_id, read_at);


--
-- Name: phone_messages_device_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX phone_messages_device_idx ON public.phone_messages USING btree (device_id);


--
-- Name: phone_messages_phone_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX phone_messages_phone_idx ON public.phone_messages USING btree (phone_number);


--
-- Name: phone_messages_unprocessed_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX phone_messages_unprocessed_idx ON public.phone_messages USING btree (inbound_processed_at);


--
-- Name: send_log_device_day_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX send_log_device_day_idx ON public.send_log USING btree (device_id, sent_at);


--
-- Name: send_log_lead_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX send_log_lead_idx ON public.send_log USING btree (lead_id, channel, sent_at);


--
-- Name: send_log_mailbox_day_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX send_log_mailbox_day_idx ON public.send_log USING btree (mailbox_id, sent_at);


--
-- Name: uq_bridge_keys_global_token_hash; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_bridge_keys_global_token_hash ON public.bridge_keys USING btree (kind, key_hash);


--
-- Name: uq_roles_organization_id_id; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_roles_organization_id_id ON public.roles USING btree (organization_id, id);


--
-- Name: uq_users_supabase_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_users_supabase_user_id ON public.users USING btree (supabase_user_id) WHERE (supabase_user_id IS NOT NULL);


--
-- Name: uq_users_username_lower; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_users_username_lower ON public.users USING btree (lower((username)::text));


--
-- Name: account_invitations account_invitations_organization_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_invitations
    ADD CONSTRAINT account_invitations_organization_id_fkey FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: activity_events activity_events_actor_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.activity_events
    ADD CONSTRAINT activity_events_actor_user_id_fkey FOREIGN KEY (actor_user_id) REFERENCES public.users(id);


--
-- Name: ai_draft_settings ai_draft_settings_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ai_draft_settings
    ADD CONSTRAINT ai_draft_settings_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id);


--
-- Name: ai_drafts ai_drafts_lead_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ai_drafts
    ADD CONSTRAINT ai_drafts_lead_id_fkey FOREIGN KEY (lead_id) REFERENCES public.leads(id);


--
-- Name: ai_drafts ai_drafts_requested_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ai_drafts
    ADD CONSTRAINT ai_drafts_requested_by_user_id_fkey FOREIGN KEY (requested_by_user_id) REFERENCES public.users(id);


--
-- Name: ai_drafts ai_drafts_resolved_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ai_drafts
    ADD CONSTRAINT ai_drafts_resolved_by_user_id_fkey FOREIGN KEY (resolved_by_user_id) REFERENCES public.users(id);


--
-- Name: api_key_pool_entries api_key_pool_entries_added_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.api_key_pool_entries
    ADD CONSTRAINT api_key_pool_entries_added_by_user_id_fkey FOREIGN KEY (added_by_user_id) REFERENCES public.users(id);


--
-- Name: api_key_usage_events api_key_usage_events_key_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.api_key_usage_events
    ADD CONSTRAINT api_key_usage_events_key_id_fkey FOREIGN KEY (key_id) REFERENCES public.api_key_pool_entries(id);


--
-- Name: bridge_keys bridge_keys_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bridge_keys
    ADD CONSTRAINT bridge_keys_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id);


--
-- Name: call_recordings call_recordings_call_session_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.call_recordings
    ADD CONSTRAINT call_recordings_call_session_id_fkey FOREIGN KEY (call_session_id) REFERENCES public.call_sessions(id);


--
-- Name: call_sessions call_sessions_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.call_sessions
    ADD CONSTRAINT call_sessions_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id);


--
-- Name: call_transcripts call_transcripts_recording_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.call_transcripts
    ADD CONSTRAINT call_transcripts_recording_id_fkey FOREIGN KEY (recording_id) REFERENCES public.call_recordings(id);


--
-- Name: cascade_attempts cascade_attempts_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cascade_attempts
    ADD CONSTRAINT cascade_attempts_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.cascade_runs(id);


--
-- Name: cascade_runs cascade_runs_acting_for_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cascade_runs
    ADD CONSTRAINT cascade_runs_acting_for_user_id_fkey FOREIGN KEY (acting_for_user_id) REFERENCES public.users(id);


--
-- Name: cascade_runs cascade_runs_lead_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cascade_runs
    ADD CONSTRAINT cascade_runs_lead_id_fkey FOREIGN KEY (lead_id) REFERENCES public.leads(id);


--
-- Name: cascade_runs cascade_runs_triggered_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cascade_runs
    ADD CONSTRAINT cascade_runs_triggered_by_user_id_fkey FOREIGN KEY (triggered_by_user_id) REFERENCES public.users(id);


--
-- Name: cascade_user_settings cascade_user_settings_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cascade_user_settings
    ADD CONSTRAINT cascade_user_settings_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id);


--
-- Name: crm_sessions crm_sessions_organization_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_sessions
    ADD CONSTRAINT crm_sessions_organization_id_fkey FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: crm_sessions crm_sessions_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_sessions
    ADD CONSTRAINT crm_sessions_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: email_campaign_recipients email_campaign_recipients_campaign_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.email_campaign_recipients
    ADD CONSTRAINT email_campaign_recipients_campaign_id_fkey FOREIGN KEY (campaign_id) REFERENCES public.email_campaigns(id);


--
-- Name: email_campaign_recipients email_campaign_recipients_lead_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.email_campaign_recipients
    ADD CONSTRAINT email_campaign_recipients_lead_id_fkey FOREIGN KEY (lead_id) REFERENCES public.leads(id);


--
-- Name: email_campaign_recipients email_campaign_recipients_organization_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.email_campaign_recipients
    ADD CONSTRAINT email_campaign_recipients_organization_id_fkey FOREIGN KEY (organization_id) REFERENCES public.organizations(id);


--
-- Name: email_campaigns email_campaigns_mailbox_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.email_campaigns
    ADD CONSTRAINT email_campaigns_mailbox_id_fkey FOREIGN KEY (mailbox_id) REFERENCES public.mailboxes(id);


--
-- Name: email_campaigns email_campaigns_organization_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.email_campaigns
    ADD CONSTRAINT email_campaigns_organization_id_fkey FOREIGN KEY (organization_id) REFERENCES public.organizations(id);


--
-- Name: email_campaigns email_campaigns_owner_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.email_campaigns
    ADD CONSTRAINT email_campaigns_owner_user_id_fkey FOREIGN KEY (owner_user_id) REFERENCES public.users(id);


--
-- Name: email_campaigns email_campaigns_sender_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.email_campaigns
    ADD CONSTRAINT email_campaigns_sender_user_id_fkey FOREIGN KEY (sender_user_id) REFERENCES public.users(id);


--
-- Name: email_campaigns email_campaigns_template_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.email_campaigns
    ADD CONSTRAINT email_campaigns_template_id_fkey FOREIGN KEY (template_id) REFERENCES public.message_templates(id);


--
-- Name: email_opt_outs email_opt_outs_lead_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.email_opt_outs
    ADD CONSTRAINT email_opt_outs_lead_id_fkey FOREIGN KEY (lead_id) REFERENCES public.leads(id);


--
-- Name: email_tracking email_tracking_lead_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.email_tracking
    ADD CONSTRAINT email_tracking_lead_id_fkey FOREIGN KEY (lead_id) REFERENCES public.leads(id);


--
-- Name: activity_events fk_activity_events_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.activity_events
    ADD CONSTRAINT fk_activity_events_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: ai_draft_settings fk_ai_draft_settings_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ai_draft_settings
    ADD CONSTRAINT fk_ai_draft_settings_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: ai_drafts fk_ai_drafts_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ai_drafts
    ADD CONSTRAINT fk_ai_drafts_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: api_key_pool_entries fk_api_key_pool_entries_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.api_key_pool_entries
    ADD CONSTRAINT fk_api_key_pool_entries_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: api_key_usage_events fk_api_key_usage_events_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.api_key_usage_events
    ADD CONSTRAINT fk_api_key_usage_events_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: bridge_keys fk_bridge_keys_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bridge_keys
    ADD CONSTRAINT fk_bridge_keys_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: call_recordings fk_call_recordings_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.call_recordings
    ADD CONSTRAINT fk_call_recordings_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: call_sessions fk_call_sessions_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.call_sessions
    ADD CONSTRAINT fk_call_sessions_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: call_transcripts fk_call_transcripts_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.call_transcripts
    ADD CONSTRAINT fk_call_transcripts_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: cascade_attempts fk_cascade_attempts_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cascade_attempts
    ADD CONSTRAINT fk_cascade_attempts_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: cascade_runs fk_cascade_runs_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cascade_runs
    ADD CONSTRAINT fk_cascade_runs_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: cascade_user_settings fk_cascade_user_settings_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cascade_user_settings
    ADD CONSTRAINT fk_cascade_user_settings_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: email_opt_outs fk_email_opt_outs_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.email_opt_outs
    ADD CONSTRAINT fk_email_opt_outs_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: email_tracking fk_email_tracking_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.email_tracking
    ADD CONSTRAINT fk_email_tracking_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: lead_cascade_settings fk_lead_cascade_settings_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_cascade_settings
    ADD CONSTRAINT fk_lead_cascade_settings_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: lead_contact_identities fk_lead_contact_identities_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_contact_identities
    ADD CONSTRAINT fk_lead_contact_identities_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: lead_documents fk_lead_documents_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_documents
    ADD CONSTRAINT fk_lead_documents_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: lead_scores fk_lead_scores_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_scores
    ADD CONSTRAINT fk_lead_scores_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: lead_sheets fk_lead_sheets_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_sheets
    ADD CONSTRAINT fk_lead_sheets_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: leads fk_leads_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.leads
    ADD CONSTRAINT fk_leads_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: mail_folders fk_mail_folders_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mail_folders
    ADD CONSTRAINT fk_mail_folders_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: mail_messages fk_mail_messages_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mail_messages
    ADD CONSTRAINT fk_mail_messages_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: mailboxes fk_mailboxes_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mailboxes
    ADD CONSTRAINT fk_mailboxes_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: organization_memberships fk_membership_role_organization; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organization_memberships
    ADD CONSTRAINT fk_membership_role_organization FOREIGN KEY (organization_id, role_id) REFERENCES public.roles(organization_id, id);


--
-- Name: message_templates fk_message_templates_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.message_templates
    ADD CONSTRAINT fk_message_templates_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: notifications fk_notifications_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notifications
    ADD CONSTRAINT fk_notifications_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: phone_call_logs fk_phone_call_logs_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.phone_call_logs
    ADD CONSTRAINT fk_phone_call_logs_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: phone_classifications fk_phone_classifications_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.phone_classifications
    ADD CONSTRAINT fk_phone_classifications_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: phone_messages fk_phone_messages_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.phone_messages
    ADD CONSTRAINT fk_phone_messages_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: scan_company_results fk_scan_company_results_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.scan_company_results
    ADD CONSTRAINT fk_scan_company_results_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: scan_documents fk_scan_documents_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.scan_documents
    ADD CONSTRAINT fk_scan_documents_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: scan_field_results fk_scan_field_results_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.scan_field_results
    ADD CONSTRAINT fk_scan_field_results_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: scan_jobs fk_scan_jobs_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.scan_jobs
    ADD CONSTRAINT fk_scan_jobs_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: send_log fk_send_log_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.send_log
    ADD CONSTRAINT fk_send_log_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: sender_identities fk_sender_identities_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sender_identities
    ADD CONSTRAINT fk_sender_identities_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: sms_campaign_recipients fk_sms_campaign_recipients_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sms_campaign_recipients
    ADD CONSTRAINT fk_sms_campaign_recipients_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: sms_campaigns fk_sms_campaigns_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sms_campaigns
    ADD CONSTRAINT fk_sms_campaigns_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: sms_opt_outs fk_sms_opt_outs_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sms_opt_outs
    ADD CONSTRAINT fk_sms_opt_outs_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: sms_templates fk_sms_templates_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sms_templates
    ADD CONSTRAINT fk_sms_templates_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: user_presence fk_user_presence_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_presence
    ADD CONSTRAINT fk_user_presence_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: voice_pending_actions fk_voice_pending_actions_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.voice_pending_actions
    ADD CONSTRAINT fk_voice_pending_actions_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: wa_engine_state fk_wa_engine_state_organization_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.wa_engine_state
    ADD CONSTRAINT fk_wa_engine_state_organization_id FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: lead_cascade_settings lead_cascade_settings_lead_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_cascade_settings
    ADD CONSTRAINT lead_cascade_settings_lead_id_fkey FOREIGN KEY (lead_id) REFERENCES public.leads(id);


--
-- Name: lead_contact_identities lead_contact_identities_lead_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_contact_identities
    ADD CONSTRAINT lead_contact_identities_lead_id_fkey FOREIGN KEY (lead_id) REFERENCES public.leads(id);


--
-- Name: lead_documents lead_documents_lead_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_documents
    ADD CONSTRAINT lead_documents_lead_id_fkey FOREIGN KEY (lead_id) REFERENCES public.leads(id);


--
-- Name: lead_documents lead_documents_scan_job_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_documents
    ADD CONSTRAINT lead_documents_scan_job_id_fkey FOREIGN KEY (scan_job_id) REFERENCES public.scan_jobs(id);


--
-- Name: lead_documents lead_documents_uploaded_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_documents
    ADD CONSTRAINT lead_documents_uploaded_by_user_id_fkey FOREIGN KEY (uploaded_by_user_id) REFERENCES public.users(id);


--
-- Name: lead_scores lead_scores_lead_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_scores
    ADD CONSTRAINT lead_scores_lead_id_fkey FOREIGN KEY (lead_id) REFERENCES public.leads(id);


--
-- Name: lead_sheets lead_sheets_created_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_sheets
    ADD CONSTRAINT lead_sheets_created_by_user_id_fkey FOREIGN KEY (created_by_user_id) REFERENCES public.users(id);


--
-- Name: leads leads_owner_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.leads
    ADD CONSTRAINT leads_owner_user_id_fkey FOREIGN KEY (owner_user_id) REFERENCES public.users(id);


--
-- Name: mail_folders mail_folders_mailbox_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mail_folders
    ADD CONSTRAINT mail_folders_mailbox_id_fkey FOREIGN KEY (mailbox_id) REFERENCES public.mailboxes(id);


--
-- Name: mail_messages mail_messages_folder_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mail_messages
    ADD CONSTRAINT mail_messages_folder_id_fkey FOREIGN KEY (folder_id) REFERENCES public.mail_folders(id);


--
-- Name: mail_messages mail_messages_mailbox_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mail_messages
    ADD CONSTRAINT mail_messages_mailbox_id_fkey FOREIGN KEY (mailbox_id) REFERENCES public.mailboxes(id);


--
-- Name: mailboxes mailboxes_owner_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mailboxes
    ADD CONSTRAINT mailboxes_owner_user_id_fkey FOREIGN KEY (owner_user_id) REFERENCES public.users(id);


--
-- Name: mca_learning_events mca_learning_events_organization_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mca_learning_events
    ADD CONSTRAINT mca_learning_events_organization_id_fkey FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: mca_learning_events mca_learning_events_reviewed_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mca_learning_events
    ADD CONSTRAINT mca_learning_events_reviewed_by_user_id_fkey FOREIGN KEY (reviewed_by_user_id) REFERENCES public.users(id);


--
-- Name: message_templates message_templates_created_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.message_templates
    ADD CONSTRAINT message_templates_created_by_user_id_fkey FOREIGN KEY (created_by_user_id) REFERENCES public.users(id);


--
-- Name: notifications notifications_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notifications
    ADD CONSTRAINT notifications_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id);


--
-- Name: organization_memberships organization_memberships_organization_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organization_memberships
    ADD CONSTRAINT organization_memberships_organization_id_fkey FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: organization_memberships organization_memberships_role_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organization_memberships
    ADD CONSTRAINT organization_memberships_role_id_fkey FOREIGN KEY (role_id) REFERENCES public.roles(id);


--
-- Name: organization_memberships organization_memberships_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organization_memberships
    ADD CONSTRAINT organization_memberships_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: roles roles_organization_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.roles
    ADD CONSTRAINT roles_organization_id_fkey FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: scan_company_results scan_company_results_lead_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.scan_company_results
    ADD CONSTRAINT scan_company_results_lead_id_fkey FOREIGN KEY (lead_id) REFERENCES public.leads(id);


--
-- Name: scan_company_results scan_company_results_scan_job_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.scan_company_results
    ADD CONSTRAINT scan_company_results_scan_job_id_fkey FOREIGN KEY (scan_job_id) REFERENCES public.scan_jobs(id) ON DELETE CASCADE;


--
-- Name: scan_documents scan_documents_lead_document_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.scan_documents
    ADD CONSTRAINT scan_documents_lead_document_id_fkey FOREIGN KEY (lead_document_id) REFERENCES public.lead_documents(id);


--
-- Name: scan_documents scan_documents_scan_job_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.scan_documents
    ADD CONSTRAINT scan_documents_scan_job_id_fkey FOREIGN KEY (scan_job_id) REFERENCES public.scan_jobs(id) ON DELETE CASCADE;


--
-- Name: scan_field_results scan_field_results_scan_company_result_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.scan_field_results
    ADD CONSTRAINT scan_field_results_scan_company_result_id_fkey FOREIGN KEY (scan_company_result_id) REFERENCES public.scan_company_results(id) ON DELETE CASCADE;


--
-- Name: scan_field_results scan_field_results_source_document_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.scan_field_results
    ADD CONSTRAINT scan_field_results_source_document_id_fkey FOREIGN KEY (source_document_id) REFERENCES public.scan_documents(id);


--
-- Name: scan_jobs scan_jobs_created_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.scan_jobs
    ADD CONSTRAINT scan_jobs_created_by_user_id_fkey FOREIGN KEY (created_by_user_id) REFERENCES public.users(id);


--
-- Name: send_log send_log_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.send_log
    ADD CONSTRAINT send_log_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id);


--
-- Name: sender_identities sender_identities_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sender_identities
    ADD CONSTRAINT sender_identities_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id);


--
-- Name: sms_campaign_recipients sms_campaign_recipients_campaign_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sms_campaign_recipients
    ADD CONSTRAINT sms_campaign_recipients_campaign_id_fkey FOREIGN KEY (campaign_id) REFERENCES public.sms_campaigns(id);


--
-- Name: sms_campaigns sms_campaigns_owner_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sms_campaigns
    ADD CONSTRAINT sms_campaigns_owner_user_id_fkey FOREIGN KEY (owner_user_id) REFERENCES public.users(id);


--
-- Name: sms_campaigns sms_campaigns_sender_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sms_campaigns
    ADD CONSTRAINT sms_campaigns_sender_user_id_fkey FOREIGN KEY (sender_user_id) REFERENCES public.users(id);


--
-- Name: sms_campaigns sms_campaigns_template_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sms_campaigns
    ADD CONSTRAINT sms_campaigns_template_id_fkey FOREIGN KEY (template_id) REFERENCES public.sms_templates(id);


--
-- Name: user_presence user_presence_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_presence
    ADD CONSTRAINT user_presence_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id);


--
-- Name: voice_pending_actions voice_pending_actions_resolved_by_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.voice_pending_actions
    ADD CONSTRAINT voice_pending_actions_resolved_by_user_id_fkey FOREIGN KEY (resolved_by_user_id) REFERENCES public.users(id);


--
-- Name: voice_pending_actions voice_pending_actions_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.voice_pending_actions
    ADD CONSTRAINT voice_pending_actions_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id);


--
-- Name: account_invitations account_invitation_scope; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY account_invitation_scope ON public.account_invitations USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: account_invitations; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.account_invitations ENABLE ROW LEVEL SECURITY;

--
-- Name: activity_events; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.activity_events ENABLE ROW LEVEL SECURITY;

--
-- Name: ai_draft_settings; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.ai_draft_settings ENABLE ROW LEVEL SECURITY;

--
-- Name: ai_drafts; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.ai_drafts ENABLE ROW LEVEL SECURITY;

--
-- Name: api_key_pool_entries; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.api_key_pool_entries ENABLE ROW LEVEL SECURITY;

--
-- Name: api_key_usage_events; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.api_key_usage_events ENABLE ROW LEVEL SECURITY;

--
-- Name: bridge_keys; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.bridge_keys ENABLE ROW LEVEL SECURITY;

--
-- Name: call_recordings; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.call_recordings ENABLE ROW LEVEL SECURITY;

--
-- Name: call_sessions; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.call_sessions ENABLE ROW LEVEL SECURITY;

--
-- Name: call_transcripts; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.call_transcripts ENABLE ROW LEVEL SECURITY;

--
-- Name: cascade_attempts; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.cascade_attempts ENABLE ROW LEVEL SECURITY;

--
-- Name: cascade_runs; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.cascade_runs ENABLE ROW LEVEL SECURITY;

--
-- Name: cascade_user_settings; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.cascade_user_settings ENABLE ROW LEVEL SECURITY;

--
-- Name: crm_sessions; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.crm_sessions ENABLE ROW LEVEL SECURITY;

--
-- Name: crm_sessions crm_sessions_owner; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY crm_sessions_owner ON public.crm_sessions USING (((user_id)::text = NULLIF(current_setting('app.user_id'::text, true), ''::text))) WITH CHECK (((user_id)::text = NULLIF(current_setting('app.user_id'::text, true), ''::text)));


--
-- Name: email_campaign_recipients; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.email_campaign_recipients ENABLE ROW LEVEL SECURITY;

--
-- Name: email_campaigns; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.email_campaigns ENABLE ROW LEVEL SECURITY;

--
-- Name: email_opt_outs; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.email_opt_outs ENABLE ROW LEVEL SECURITY;

--
-- Name: email_tracking; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.email_tracking ENABLE ROW LEVEL SECURITY;

--
-- Name: lead_cascade_settings; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.lead_cascade_settings ENABLE ROW LEVEL SECURITY;

--
-- Name: lead_contact_identities; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.lead_contact_identities ENABLE ROW LEVEL SECURITY;

--
-- Name: lead_documents; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.lead_documents ENABLE ROW LEVEL SECURITY;

--
-- Name: lead_scores; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.lead_scores ENABLE ROW LEVEL SECURITY;

--
-- Name: lead_sheets; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.lead_sheets ENABLE ROW LEVEL SECURITY;

--
-- Name: leads; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.leads ENABLE ROW LEVEL SECURITY;

--
-- Name: mail_folders; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.mail_folders ENABLE ROW LEVEL SECURITY;

--
-- Name: mail_messages; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.mail_messages ENABLE ROW LEVEL SECURITY;

--
-- Name: mailboxes; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.mailboxes ENABLE ROW LEVEL SECURITY;

--
-- Name: mca_learning_events; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.mca_learning_events ENABLE ROW LEVEL SECURITY;

--
-- Name: mca_learning_events mca_learning_insert; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY mca_learning_insert ON public.mca_learning_events FOR INSERT WITH CHECK ((((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)) AND ((reviewed_by_user_id)::text = NULLIF(current_setting('app.user_id'::text, true), ''::text))));


--
-- Name: mca_learning_events mca_learning_select; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY mca_learning_select ON public.mca_learning_events FOR SELECT USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: organization_memberships membership_scope; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY membership_scope ON public.organization_memberships USING ((((user_id)::text = NULLIF(current_setting('app.user_id'::text, true), ''::text)) OR ((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: message_templates; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.message_templates ENABLE ROW LEVEL SECURITY;

--
-- Name: notifications; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.notifications ENABLE ROW LEVEL SECURITY;

--
-- Name: organization_memberships; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.organization_memberships ENABLE ROW LEVEL SECURITY;

--
-- Name: organizations organization_read; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY organization_read ON public.organizations FOR SELECT USING (((NULLIF(current_setting('app.system_job'::text, true), ''::text) = 'true'::text) OR ((id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)) OR (EXISTS ( SELECT 1
   FROM public.organization_memberships m
  WHERE (((m.organization_id)::text = (organizations.id)::text) AND ((m.user_id)::text = NULLIF(current_setting('app.user_id'::text, true), ''::text)) AND m.active)))));


--
-- Name: organizations organization_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY organization_write ON public.organizations USING (((id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: organizations; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.organizations ENABLE ROW LEVEL SECURITY;

--
-- Name: outbound_reservations; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.outbound_reservations ENABLE ROW LEVEL SECURITY;

--
-- Name: outbound_reservations outbound_reservations_insert; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY outbound_reservations_insert ON public.outbound_reservations FOR INSERT WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: outbound_reservations outbound_reservations_select; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY outbound_reservations_select ON public.outbound_reservations FOR SELECT USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: outbound_reservations outbound_reservations_update; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY outbound_reservations_update ON public.outbound_reservations FOR UPDATE USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: phone_call_logs; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.phone_call_logs ENABLE ROW LEVEL SECURITY;

--
-- Name: phone_classifications; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.phone_classifications ENABLE ROW LEVEL SECURITY;

--
-- Name: phone_messages; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.phone_messages ENABLE ROW LEVEL SECURITY;

--
-- Name: roles role_scope; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY role_scope ON public.roles FOR SELECT USING ((((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)) OR (EXISTS ( SELECT 1
   FROM public.organization_memberships m
  WHERE (((m.user_id)::text = NULLIF(current_setting('app.user_id'::text, true), ''::text)) AND ((m.role_id)::text = (roles.id)::text) AND m.active)))));


--
-- Name: roles; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.roles ENABLE ROW LEVEL SECURITY;

--
-- Name: scan_company_results; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.scan_company_results ENABLE ROW LEVEL SECURITY;

--
-- Name: scan_documents; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.scan_documents ENABLE ROW LEVEL SECURITY;

--
-- Name: scan_field_results; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.scan_field_results ENABLE ROW LEVEL SECURITY;

--
-- Name: scan_jobs; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.scan_jobs ENABLE ROW LEVEL SECURITY;

--
-- Name: send_log; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.send_log ENABLE ROW LEVEL SECURITY;

--
-- Name: sender_identities; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.sender_identities ENABLE ROW LEVEL SECURITY;

--
-- Name: sms_campaign_recipients; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.sms_campaign_recipients ENABLE ROW LEVEL SECURITY;

--
-- Name: sms_campaigns; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.sms_campaigns ENABLE ROW LEVEL SECURITY;

--
-- Name: sms_opt_outs; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.sms_opt_outs ENABLE ROW LEVEL SECURITY;

--
-- Name: sms_templates; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.sms_templates ENABLE ROW LEVEL SECURITY;

--
-- Name: activity_events tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.activity_events USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: ai_draft_settings tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.ai_draft_settings USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: ai_drafts tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.ai_drafts USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: api_key_pool_entries tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.api_key_pool_entries USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: api_key_usage_events tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.api_key_usage_events USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: bridge_keys tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.bridge_keys USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: call_recordings tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.call_recordings USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: call_sessions tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.call_sessions USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: call_transcripts tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.call_transcripts USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: cascade_attempts tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.cascade_attempts USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: cascade_runs tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.cascade_runs USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: cascade_user_settings tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.cascade_user_settings USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: email_campaign_recipients tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.email_campaign_recipients USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: email_campaigns tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.email_campaigns USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: email_opt_outs tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.email_opt_outs USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: email_tracking tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.email_tracking USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: lead_cascade_settings tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.lead_cascade_settings USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: lead_contact_identities tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.lead_contact_identities USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: lead_documents tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.lead_documents USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: lead_scores tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.lead_scores USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: lead_sheets tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.lead_sheets USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: leads tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.leads USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: mail_folders tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.mail_folders USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: mail_messages tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.mail_messages USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: mailboxes tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.mailboxes USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: message_templates tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.message_templates USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: notifications tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.notifications USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: phone_call_logs tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.phone_call_logs USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: phone_classifications tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.phone_classifications USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: phone_messages tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.phone_messages USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: scan_company_results tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.scan_company_results USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: scan_documents tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.scan_documents USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: scan_field_results tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.scan_field_results USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: scan_jobs tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.scan_jobs USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: send_log tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.send_log USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: sender_identities tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.sender_identities USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: sms_campaign_recipients tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.sms_campaign_recipients USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: sms_campaigns tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.sms_campaigns USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: sms_opt_outs tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.sms_opt_outs USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: sms_templates tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.sms_templates USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: user_presence tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.user_presence USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: voice_pending_actions tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.voice_pending_actions USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: wa_engine_state tenant_isolation; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY tenant_isolation ON public.wa_engine_state USING (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text))) WITH CHECK (((organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)));


--
-- Name: user_presence; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.user_presence ENABLE ROW LEVEL SECURITY;

--
-- Name: users; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.users ENABLE ROW LEVEL SECURITY;

--
-- Name: users users_tenant_identity; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY users_tenant_identity ON public.users USING (((NULLIF(current_setting('app.system_job'::text, true), ''::text) = 'true'::text) OR ((supabase_user_id)::text = NULLIF(current_setting('app.supabase_user_id'::text, true), ''::text)) OR ((supabase_user_id IS NULL) AND (lower((email)::text) = lower(NULLIF(current_setting('app.supabase_email'::text, true), ''::text)))) OR ((id)::text = NULLIF(current_setting('app.user_id'::text, true), ''::text)) OR (EXISTS ( SELECT 1
   FROM public.organization_memberships m
  WHERE (((m.user_id)::text = (users.id)::text) AND ((m.organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)) AND m.active))))) WITH CHECK (((NULLIF(current_setting('app.system_job'::text, true), ''::text) = 'true'::text) OR ((supabase_user_id)::text = NULLIF(current_setting('app.supabase_user_id'::text, true), ''::text)) OR ((id)::text = NULLIF(current_setting('app.user_id'::text, true), ''::text)) OR (EXISTS ( SELECT 1
   FROM public.organization_memberships m
  WHERE (((m.user_id)::text = (users.id)::text) AND ((m.organization_id)::text = NULLIF(current_setting('app.organization_id'::text, true), ''::text)) AND m.active)))));


--
-- Name: voice_pending_actions; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.voice_pending_actions ENABLE ROW LEVEL SECURITY;

--
-- Name: wa_engine_state; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.wa_engine_state ENABLE ROW LEVEL SECURITY;

--
-- PostgreSQL database dump complete
--
-- Same private-mail storage boundary as the versioned upgrade migration.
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

-- Revocation only. No SELECT of personal mailbox rows or returned credentials/content.
-- SECURITY INVOKER: the existing runtime SQL role remains subject to FORCE RLS.
CREATE OR REPLACE FUNCTION public.aurora_clear_personal_mail_credentials(target_user text, target_mailbox text)
RETURNS void LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $$
DECLARE
    actor_id text := nullif(current_setting('app.user_id', true), '');
    tenant_id text := nullif(current_setting('app.organization_id', true), '');
BEGIN
    IF actor_id IS NULL OR tenant_id IS NULL OR target_user IS NULL OR NOT EXISTS (
        SELECT 1 FROM public.organization_memberships m
        JOIN public.users u ON u.id = m.user_id
        JOIN public.organizations o ON o.id = m.organization_id
        WHERE m.user_id = actor_id AND m.organization_id = tenant_id AND m.active AND u.active AND o.active
    ) THEN
        RAISE EXCEPTION 'Account context required' USING ERRCODE = '42501';
    END IF;
    IF target_mailbox IS NULL OR actor_id <> target_user THEN
        IF target_mailbox IS NOT NULL OR NOT EXISTS (
            SELECT 1 FROM public.organization_memberships m
            JOIN public.roles r ON r.id = m.role_id AND r.organization_id = m.organization_id
            WHERE m.user_id = actor_id AND m.organization_id = tenant_id AND m.active AND r.system_name = 'owner'
        ) OR NOT EXISTS (
            SELECT 1 FROM public.organization_memberships m
            WHERE m.user_id = target_user AND m.organization_id = tenant_id AND NOT m.personal_email_allowed
        ) THEN
            RAISE EXCEPTION 'Personal mailbox revocation not authorized' USING ERRCODE = '42501';
        END IF;
    END IF;
    -- Scope only this write to the connector's existing restrictive mailbox policy.
    -- Tenant context never changes. The authenticated actor in the application never changes.
    -- On error the statement/subtransaction rolls back the local setting automatically.
    BEGIN
        PERFORM set_config('app.user_id', target_user, true);
        UPDATE public.mailboxes SET enabled = false, password_encrypted = '', login_username = '',
            imap_host = '', smtp_host = '', provider_label = '', last_sync_at = NULL,
            last_sync_error = NULL, sync_state = 'not_configured'
        WHERE organization_id = tenant_id AND owner_user_id = target_user
          AND NOT public.aurora_company_mailbox(email_address)
          AND (target_mailbox IS NULL OR id = target_mailbox);
        PERFORM set_config('app.user_id', actor_id, true);
    EXCEPTION WHEN OTHERS THEN
        PERFORM set_config('app.user_id', actor_id, true);
        RAISE;
    END;
END $$;

COMMIT;
