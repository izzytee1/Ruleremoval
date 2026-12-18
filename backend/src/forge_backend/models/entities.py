from __future__ import annotations
from datetime import datetime, timezone
from uuid import uuid4
from sqlalchemy import event, inspect, String, DateTime, Boolean, ForeignKey, Text, Integer, Float, UniqueConstraint, JSON
from sqlalchemy.orm import Mapped, mapped_column, Session
from forge_backend.core.database import Base

def uid(): return str(uuid4())
def now(): return datetime.now(timezone.utc)

class User(Base):
    __tablename__="users"
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    username: Mapped[str]=mapped_column(String(80),unique=True,index=True)
    email: Mapped[str]=mapped_column(String(320),unique=True,index=True)
    display_name: Mapped[str]=mapped_column(String(120))
    password_hash: Mapped[str]=mapped_column(String(255),default="")
    token_version: Mapped[int]=mapped_column(Integer,default=0,server_default="0",nullable=False)
    last_session_activity_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True,index=True)
    role: Mapped[str]=mapped_column(String(24),default="rep",index=True)
    active: Mapped[bool]=mapped_column(Boolean,default=True)
    profile_completed_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)
    created_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)

@event.listens_for(User, "before_update")
def revoke_tokens_on_password_change(_mapper, _connection, user):
    if inspect(user).attrs.password_hash.history.has_changes():
        user.token_version = User.token_version + 1

class CrmSession(Base):
    __tablename__ = "crm_sessions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    organization_id: Mapped[str | None] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    last_activity_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Presence(Base):
    __tablename__="user_presence"
    user_id: Mapped[str]=mapped_column(ForeignKey("users.id"),primary_key=True)
    state: Mapped[str]=mapped_column(String(32),default="offline")
    current_page: Mapped[str|None]=mapped_column(String(40),nullable=True)
    current_lead_id: Mapped[str|None]=mapped_column(String(64),nullable=True)
    current_call_id: Mapped[str|None]=mapped_column(String(36),nullable=True)
    last_heartbeat_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now,index=True)

class ActivityEvent(Base):
    __tablename__="activity_events"
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    actor_user_id: Mapped[str]=mapped_column(ForeignKey("users.id"),index=True)
    event_type: Mapped[str]=mapped_column(String(80),index=True)
    summary: Mapped[str]=mapped_column(String(500))
    lead_id: Mapped[str|None]=mapped_column(String(64),nullable=True,index=True)
    metadata_json: Mapped[dict]=mapped_column(JSON,default=dict)
    occurred_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now,index=True)


@event.listens_for(Session, "before_flush")
def attribute_work_account_activity(session, _flush_context, _instances):
    actor_id = session.info.get("work_account_actor_id")
    if not actor_id:
        return
    for row in session.new:
        if isinstance(row, ActivityEvent):
            row.metadata_json = {**(row.metadata_json or {}),
                "authenticated_actor_id": actor_id, "work_account_audit_id": session.info.get("work_account_audit_id")}


class MessageTemplate(Base):
    __tablename__="message_templates"
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    channel: Mapped[str]=mapped_column(String(16),index=True)
    name: Mapped[str]=mapped_column(String(120))
    subject: Mapped[str]=mapped_column(String(998),default="")
    body: Mapped[str]=mapped_column(Text)
    ai_default: Mapped[bool]=mapped_column(Boolean,default=False)
    published: Mapped[bool]=mapped_column(Boolean,default=False,index=True)
    archived: Mapped[bool]=mapped_column(Boolean,default=False,index=True)
    version: Mapped[int]=mapped_column(Integer,default=1)
    created_by_user_id: Mapped[str]=mapped_column(ForeignKey("users.id"),index=True)
    updated_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now,onupdate=now,index=True)
    __table_args__=(UniqueConstraint("channel","name"),)

class SmsTemplate(Base):
    __tablename__="sms_templates"
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    name: Mapped[str]=mapped_column(String(120),unique=True)
    body: Mapped[str]=mapped_column(Text)
    version: Mapped[int]=mapped_column(Integer,default=1)
    active: Mapped[bool]=mapped_column(Boolean,default=True)
class SmsCampaign(Base):
    __tablename__="sms_campaigns"
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    name: Mapped[str]=mapped_column(String(160))
    owner_user_id: Mapped[str]=mapped_column(ForeignKey("users.id"),index=True)
    sender_user_id: Mapped[str|None]=mapped_column(ForeignKey("users.id"),nullable=True,index=True)
    template_id: Mapped[str]=mapped_column(ForeignKey("sms_templates.id"))
    state: Mapped[str]=mapped_column(String(32),default="draft",index=True)
    # Null sender preserves owner sending; a selected sender uses only their own bridge.
    channel: Mapped[str]=mapped_column(String(16),default="sms",server_default="sms")
    min_delay_seconds: Mapped[int]=mapped_column(Integer,default=0)
    max_delay_seconds: Mapped[int]=mapped_column(Integer,default=0)
    timezone: Mapped[str]=mapped_column(String(64),default="America/New_York")
    start_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)
    routing_mode: Mapped[str]=mapped_column(String(32),default="least_used")
    fixed_device_id: Mapped[str|None]=mapped_column(String(256),nullable=True)
    phone_pool_json: Mapped[list[str]]=mapped_column(JSON,default=list,server_default="[]")
    rotation_device_id: Mapped[str|None]=mapped_column(String(256),nullable=True)
    paused_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)
    stopped_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)
    completed_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)
    created_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
class SmsCampaignRecipient(Base):
    __tablename__="sms_campaign_recipients"
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    campaign_id: Mapped[str]=mapped_column(ForeignKey("sms_campaigns.id"),index=True)
    lead_id: Mapped[str]=mapped_column(String(64),index=True)
    phone_number: Mapped[str]=mapped_column(String(32),index=True)
    mobile_classification: Mapped[str]=mapped_column(String(32),default="unknown")
    rendered_message: Mapped[str]=mapped_column(Text)
    status: Mapped[str]=mapped_column(String(32),default="pending",index=True)
    template_version: Mapped[int]=mapped_column(Integer,default=1)
    attempt_count: Mapped[int]=mapped_column(Integer,default=0)
    device_id: Mapped[str|None]=mapped_column(String(256),nullable=True,index=True)
    scheduled_for: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True,index=True)
    accepted_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)
    sent_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True,index=True)
    failure_reason: Mapped[str|None]=mapped_column(String(500),nullable=True)

class EmailCampaign(Base):
    __tablename__ = "email_campaigns"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(160))
    owner_user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    sender_user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    mailbox_id: Mapped[str] = mapped_column(ForeignKey("mailboxes.id"), index=True)
    # Ordered authorized sender identities. The legacy sender/mailbox columns
    # remain the primary fallback for old rows and API clients.
    sender_pool_json: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    routing_index: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    template_id: Mapped[str] = mapped_column(ForeignKey("message_templates.id"))
    state: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    min_delay_seconds: Mapped[int] = mapped_column(Integer, default=0)
    max_delay_seconds: Mapped[int] = mapped_column(Integer, default=0)
    timezone: Mapped[str] = mapped_column(String(64), default="America/New_York")
    start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)

class EmailCampaignRecipient(Base):
    __tablename__ = "email_campaign_recipients"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    campaign_id: Mapped[str] = mapped_column(ForeignKey("email_campaigns.id"), index=True)
    lead_id: Mapped[str] = mapped_column(ForeignKey("leads.id"), index=True)
    email_address: Mapped[str] = mapped_column(String(320), index=True)
    rendered_subject: Mapped[str] = mapped_column(String(998))
    rendered_body: Mapped[str] = mapped_column(Text)
    template_version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    scheduled_for: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    message_id: Mapped[str | None] = mapped_column(String(998), nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    sender_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    sender_mailbox_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
class SmsOptOut(Base):
    __tablename__="sms_opt_outs"
    phone_number: Mapped[str]=mapped_column(String(32),primary_key=True)
    source: Mapped[str]=mapped_column(String(40))
    created_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)

class LeadSheet(Base):
    __tablename__="lead_sheets"
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    name: Mapped[str]=mapped_column(String(240),unique=True,index=True)
    archived: Mapped[bool]=mapped_column(Boolean,default=False,index=True)
    created_by_user_id: Mapped[str|None]=mapped_column(ForeignKey("users.id"),nullable=True,index=True)
    created_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    updated_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now,onupdate=now,index=True)

class Lead(Base):
    __tablename__="leads"
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    external_id: Mapped[str]=mapped_column(String(128),unique=True,index=True)
    company_name: Mapped[str]=mapped_column(String(320),default="")
    contact_name: Mapped[str]=mapped_column(String(240),default="")
    status: Mapped[str]=mapped_column(String(32),default="new",index=True)
    sheet_name: Mapped[str]=mapped_column(String(240),default="Lead Sheet",index=True)
    owner_user_id: Mapped[str|None]=mapped_column(ForeignKey("users.id"),nullable=True,index=True)
    approval_text: Mapped[str]=mapped_column(String(80),default="")
    revenue_text: Mapped[str]=mapped_column(String(80),default="")
    revenue_amount: Mapped[float|None]=mapped_column(Float,nullable=True,index=True)
    revenue_source: Mapped[str]=mapped_column(String(40),default="")
    approval_amount: Mapped[float|None]=mapped_column(Float,nullable=True,index=True)
    dba: Mapped[str]=mapped_column(String(320),default="")
    city: Mapped[str]=mapped_column(String(160),default="")
    state: Mapped[str]=mapped_column(String(40),default="")
    zip_code: Mapped[str]=mapped_column(String(20),default="")
    routing_number: Mapped[str]=mapped_column(Text,default="")
    monthly_deposits_amount: Mapped[float|None]=mapped_column(Float,nullable=True,index=True)
    ending_balance_amount: Mapped[float|None]=mapped_column(Float,nullable=True,index=True)
    mca_json: Mapped[list]=mapped_column(JSON,default=list)
    scanner_score: Mapped[int|None]=mapped_column(Integer,nullable=True)
    scanner_provenance_json: Mapped[dict]=mapped_column(JSON,default=dict)
    whatsapp_profile_json: Mapped[dict]=mapped_column(JSON,default=dict)
    statements_json: Mapped[list]=mapped_column(JSON,default=list)
    statement_text: Mapped[str]=mapped_column(Text,default="")
    # Encrypted at rest (core/crypto.py encrypt_lead_pii/decrypt_lead_pii) —
    # Text, not a short VARCHAR, because Fernet ciphertext runs well over
    # 100 characters even for a short plaintext like an SSN.
    date_of_birth: Mapped[str]=mapped_column(Text,default="")
    address: Mapped[str]=mapped_column(String(700),default="")
    start_date: Mapped[str]=mapped_column(String(40),default="")
    ein: Mapped[str]=mapped_column(Text,default="")
    ssn: Mapped[str]=mapped_column(Text,default="")
    bank_name: Mapped[str]=mapped_column(String(240),default="")
    bank_account: Mapped[str]=mapped_column(Text,default="")
    notes: Mapped[str]=mapped_column(Text,default="")
    favorite: Mapped[bool]=mapped_column(Boolean,default=False,index=True)
    followup_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True,index=True)
    imported: Mapped[bool]=mapped_column(Boolean,default=False)
    quality_issues: Mapped[list]=mapped_column(JSON,default=list)
    duplicate_candidates: Mapped[list]=mapped_column(JSON,default=list)
    attempted: Mapped[bool]=mapped_column(Boolean,default=False)
    unsubscribed: Mapped[bool]=mapped_column(Boolean,default=False,index=True)
    do_not_engage: Mapped[bool]=mapped_column(Boolean,default=False,index=True)
    email_opened: Mapped[bool]=mapped_column(Boolean,default=False)
    last_activity_type: Mapped[str|None]=mapped_column(String(160),nullable=True)
    last_activity_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True,index=True)
    revision: Mapped[int]=mapped_column(Integer,default=1)
    created_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    updated_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now,onupdate=now,index=True)

class LeadContactIdentity(Base):
    __tablename__="lead_contact_identities"
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    lead_id: Mapped[str]=mapped_column(ForeignKey("leads.id"),index=True)
    kind: Mapped[str]=mapped_column(String(16),index=True)
    normalized_value: Mapped[str]=mapped_column(String(320),index=True)
    display_value: Mapped[str]=mapped_column(String(320))
    verified: Mapped[bool]=mapped_column(Boolean,default=False)
    source: Mapped[str]=mapped_column(String(40),default="crm")
    contact_name: Mapped[str]=mapped_column(String(240),default="")
    phone_type: Mapped[str]=mapped_column(String(32),default="")
    is_primary: Mapped[bool]=mapped_column(Boolean,default=False)
    # The automatic WhatsApp sweep only reads public-to-the-linked-account
    # metadata. These fields make each phone independently rate-limited.
    whatsapp_checked_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True,index=True)
    whatsapp_exists: Mapped[bool|None]=mapped_column(Boolean,nullable=True)
    # An address that bounced hard, or that failed at send time with a
    # permanent SMTP rejection. Stays attached to the lead — never deleted —
    # just excluded from sending until someone clears it.
    invalid: Mapped[bool]=mapped_column(Boolean,default=False,index=True)
    invalid_reason: Mapped[str|None]=mapped_column(String(300),nullable=True)
    invalid_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)
    created_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    updated_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now,onupdate=now)
    __table_args__=(UniqueConstraint("kind","normalized_value"),)

class LeadDocument(Base):
    __tablename__="lead_documents"
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    lead_id: Mapped[str]=mapped_column(ForeignKey("leads.id"),index=True)
    uploaded_by_user_id: Mapped[str]=mapped_column(ForeignKey("users.id"),index=True)
    object_key: Mapped[str]=mapped_column(String(900),unique=True)
    storage_backend: Mapped[str]=mapped_column(String(20),default="local")
    original_name: Mapped[str]=mapped_column(String(500))
    display_name: Mapped[str]=mapped_column(String(240))
    category: Mapped[str]=mapped_column(String(32),default="other",index=True)
    statement_month: Mapped[str|None]=mapped_column(String(20),nullable=True,index=True)
    mime_type: Mapped[str]=mapped_column(String(160),default="application/octet-stream")
    size_bytes: Mapped[int]=mapped_column(Integer,default=0)
    sha256: Mapped[str]=mapped_column(String(64),index=True)
    page_count: Mapped[int|None]=mapped_column(Integer,nullable=True)
    source_name: Mapped[str|None]=mapped_column(String(500),nullable=True)
    scan_job_id: Mapped[str|None]=mapped_column(ForeignKey("scan_jobs.id"),nullable=True,index=True)
    extraction_status: Mapped[str]=mapped_column(String(32),default="complete",index=True)
    ocr_status: Mapped[str]=mapped_column(String(32),default="not_needed",index=True)
    created_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now,index=True)
    deleted_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True,index=True)
    __table_args__=(UniqueConstraint("lead_id","sha256"),)

class EmailOptOut(Base):
    __tablename__="email_opt_outs"
    email_address: Mapped[str]=mapped_column(String(320),primary_key=True)
    lead_id: Mapped[str|None]=mapped_column(ForeignKey("leads.id"),nullable=True,index=True)
    source: Mapped[str]=mapped_column(String(40),default="inbound")
    created_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)

class EmailTracking(Base):
    __tablename__="email_tracking"
    token: Mapped[str]=mapped_column(String(64),primary_key=True,default=uid)
    lead_id: Mapped[str]=mapped_column(ForeignKey("leads.id"),index=True)
    message_id: Mapped[str|None]=mapped_column(String(500),nullable=True,index=True)
    recipient_email: Mapped[str]=mapped_column(String(320),index=True)
    first_opened_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True,index=True)
    last_opened_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True,index=True)
    open_count: Mapped[int]=mapped_column(Integer,default=0)
    created_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)

class CallSession(Base):
    __tablename__="call_sessions"
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    user_id: Mapped[str]=mapped_column(ForeignKey("users.id"),index=True)
    device_id: Mapped[str]=mapped_column(String(256),index=True)
    lead_id: Mapped[str|None]=mapped_column(String(64),nullable=True,index=True)
    remote_number: Mapped[str]=mapped_column(String(32))
    state: Mapped[str]=mapped_column(String(32),default="requested",index=True)
    started_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    connected_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)
    ended_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)
    connected_duration_seconds: Mapped[int]=mapped_column(Integer,default=0)
    native_call_id: Mapped[str|None]=mapped_column(String(8),nullable=True)
    native_bridge_connection_id: Mapped[str|None]=mapped_column(String(64),nullable=True)
    native_observed_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)
    native_dial_attempt_id: Mapped[str|None]=mapped_column(String(32),nullable=True)
    disposition: Mapped[str|None]=mapped_column(String(80),nullable=True)

class PhoneClassification(Base):
    __tablename__="phone_classifications"
    phone_number: Mapped[str]=mapped_column(String(32),primary_key=True)
    classification: Mapped[str]=mapped_column(String(32),default="unknown",index=True)
    confidence: Mapped[int]=mapped_column(Integer,default=0)
    source: Mapped[str]=mapped_column(String(80),default="manual")
    verified_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True,index=True)
    disconnected: Mapped[bool]=mapped_column(Boolean,default=False)
    do_not_sms: Mapped[bool]=mapped_column(Boolean,default=False)
    do_not_engage: Mapped[bool]=mapped_column(Boolean,default=False)

class Mailbox(Base):
    __tablename__="mailboxes"
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    owner_user_id: Mapped[str]=mapped_column(ForeignKey("users.id"),index=True)
    email_address: Mapped[str]=mapped_column(String(320),unique=True,index=True)
    display_name: Mapped[str]=mapped_column(String(160))
    enabled: Mapped[bool]=mapped_column(Boolean,default=True)
    private_schedule_enabled: Mapped[bool]=mapped_column(Boolean,default=False,server_default="false",nullable=False)
    last_sync_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True,index=True)
    sync_state: Mapped[str]=mapped_column(String(32),default="not_configured",index=True)
    last_sync_error: Mapped[str|None]=mapped_column(Text,nullable=True)
    provider_label: Mapped[str]=mapped_column(String(120),default="")
    login_username: Mapped[str]=mapped_column(String(320),default="")
    password_encrypted: Mapped[str]=mapped_column(Text,default="")
    imap_host: Mapped[str]=mapped_column(String(255),default="")
    imap_port: Mapped[int]=mapped_column(Integer,default=993)
    imap_use_ssl: Mapped[bool]=mapped_column(Boolean,default=True)
    smtp_host: Mapped[str]=mapped_column(String(255),default="")
    smtp_port: Mapped[int]=mapped_column(Integer,default=587)
    smtp_use_tls: Mapped[bool]=mapped_column(Boolean,default=True)
    # An outbound-only mailbox is never polled for incoming mail.
    send_only: Mapped[bool]=mapped_column(Boolean,default=False)

class MailFolder(Base):
    __tablename__="mail_folders"
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    mailbox_id: Mapped[str]=mapped_column(ForeignKey("mailboxes.id"),index=True)
    remote_name: Mapped[str]=mapped_column(String(500))
    display_name: Mapped[str]=mapped_column(String(160))
    uid_validity: Mapped[str|None]=mapped_column(String(80),nullable=True)
    special_use: Mapped[str|None]=mapped_column(String(40),nullable=True)
    __table_args__=(UniqueConstraint("mailbox_id","remote_name"),)

class MailMessage(Base):
    __tablename__="mail_messages"
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    mailbox_id: Mapped[str]=mapped_column(ForeignKey("mailboxes.id"),index=True)
    folder_id: Mapped[str]=mapped_column(ForeignKey("mail_folders.id"),index=True)
    remote_uid: Mapped[str]=mapped_column(String(80))
    message_id: Mapped[str|None]=mapped_column(String(500),nullable=True,index=True)
    in_reply_to: Mapped[str|None]=mapped_column(String(500),nullable=True,index=True)
    references_json: Mapped[list]=mapped_column(JSON,default=list)
    sender_json: Mapped[dict]=mapped_column(JSON,default=dict)
    recipients_json: Mapped[dict]=mapped_column(JSON,default=dict)
    subject: Mapped[str]=mapped_column(Text,default="")
    body_text: Mapped[str]=mapped_column(Text,default="")
    body_html: Mapped[str]=mapped_column(Text,default="")
    tracking_pixels_blocked: Mapped[int]=mapped_column(Integer,default=0)
    flags_json: Mapped[list]=mapped_column(JSON,default=list)
    attachments_json: Mapped[list]=mapped_column(JSON,default=list)
    sent_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True,index=True)
    received_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True,index=True)
    imported_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now,index=True)
    lead_id: Mapped[str|None]=mapped_column(String(64),nullable=True,index=True)
    # Null until the inbound matcher has looked at this message, so a restart
    # never re-files a reply that already moved the lead's status.
    inbound_processed_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True,index=True)
    # Set at fetch time (mail_fetch.parse_message), while the raw MIME bytes
    # with the structured delivery-status part are still in hand — body_text
    # extraction discards that part, so it can't be recovered later.
    # Shape: {"recipient": str, "permanent": bool, "status": str|None}.
    bounce_json: Mapped[dict|None]=mapped_column(JSON,nullable=True)
    __table_args__=(UniqueConstraint("folder_id","remote_uid"),)

class PhoneMessage(Base):
    """One SMS pulled off a connected phone over Bluetooth."""
    __tablename__="phone_messages"
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    device_id: Mapped[str]=mapped_column(String(256),index=True)
    remote_handle: Mapped[str]=mapped_column(String(256))
    sent_evidence_actor_id: Mapped[str|None]=mapped_column(ForeignKey("users.id", ondelete="SET NULL"),nullable=True)
    folder: Mapped[str]=mapped_column(String(64),default="Inbox",index=True)
    direction: Mapped[str]=mapped_column(String(16),default="inbound",index=True)
    phone_number: Mapped[str]=mapped_column(String(32),index=True)
    body: Mapped[str]=mapped_column(Text,default="")
    occurred_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True,index=True)
    imported_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now,index=True)
    lead_id: Mapped[str|None]=mapped_column(String(64),nullable=True,index=True)
    inbound_processed_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True,index=True)
    __table_args__=(UniqueConstraint("device_id","remote_handle"),)

class PhoneCallLog(Base):
    """One call pulled off a connected phone's own call history over Bluetooth
    (PBAP) -- covers every real call on the phone, not just ones placed from
    the CRM (see CallSession for those). If the phone gives no stable ID,
    device_id+call_key tracks timestamp, direction, number and occurrence."""
    __tablename__="phone_call_logs"
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    device_id: Mapped[str]=mapped_column(String(256),index=True)
    call_key: Mapped[str]=mapped_column(String(320))
    direction: Mapped[str]=mapped_column(String(16),default="unknown",index=True)
    phone_number: Mapped[str]=mapped_column(String(32),index=True)
    remote_name: Mapped[str]=mapped_column(String(240),default="")
    occurred_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True,index=True)
    imported_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now,index=True)
    lead_id: Mapped[str|None]=mapped_column(String(64),nullable=True,index=True)
    inbound_processed_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True,index=True)
    __table_args__=(UniqueConstraint("device_id","call_key"),)

class Notification(Base):
    """A thing a rep should see, collected so their screen can poll for it."""
    __tablename__="notifications"
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    user_id: Mapped[str]=mapped_column(ForeignKey("users.id"),index=True)
    kind: Mapped[str]=mapped_column(String(48),index=True)
    title: Mapped[str]=mapped_column(String(200))
    body: Mapped[str]=mapped_column(Text,default="")
    channel: Mapped[str|None]=mapped_column(String(16),nullable=True,index=True)
    lead_id: Mapped[str|None]=mapped_column(String(64),nullable=True,index=True)
    metadata_json: Mapped[dict]=mapped_column(JSON,default=dict)
    read_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True,index=True)
    created_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now,index=True)

class SendLog(Base):
    """Shared history of successful work-account outbound messages."""
    __tablename__="send_log"
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    channel: Mapped[str]=mapped_column(String(16),index=True)
    user_id: Mapped[str]=mapped_column(ForeignKey("users.id"),index=True)
    lead_id: Mapped[str|None]=mapped_column(String(64),nullable=True,index=True)
    destination: Mapped[str]=mapped_column(String(320),index=True)
    device_id: Mapped[str|None]=mapped_column(String(256),nullable=True,index=True)
    mailbox_id: Mapped[str|None]=mapped_column(String(36),nullable=True,index=True)
    is_blast: Mapped[bool]=mapped_column(Boolean,default=False,index=True)
    sent_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now,index=True)

class WaEngineState(Base):
    """Tracks how far POST /wa/refresh-inbound has read wa-engine's inbox.
    One row, id 'default'."""
    __tablename__="wa_engine_state"
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default="default")
    last_polled_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=lambda: datetime(1970,1,1,tzinfo=timezone.utc))

class CallRecording(Base):
    __tablename__="call_recordings"
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    call_session_id: Mapped[str]=mapped_column(ForeignKey("call_sessions.id"),unique=True,index=True)
    storage_path: Mapped[str]=mapped_column(Text)
    checksum_sha256: Mapped[str]=mapped_column(String(64),unique=True)
    uploaded_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=now)
    transcript_state: Mapped[str]=mapped_column(String(32),default="pending",index=True)

class CallTranscript(Base):
    __tablename__="call_transcripts"
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=uid)
    recording_id: Mapped[str]=mapped_column(ForeignKey("call_recordings.id"),unique=True,index=True)
    text: Mapped[str]=mapped_column(Text,default="")
    segments_json: Mapped[list]=mapped_column(JSON,default=list)
    summary: Mapped[str]=mapped_column(Text,default="")
    action_items_json: Mapped[list]=mapped_column(JSON,default=list)
    confidence: Mapped[int]=mapped_column(Integer,default=0)
    completed_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)
