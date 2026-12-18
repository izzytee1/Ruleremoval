"""Shared server-side lead criteria; amounts never coerce NULL to zero."""
from forge_backend.services.lead_access import lead_accessible, lead_scope, non_owner_lead_scope
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import Numeric, case, cast, func, or_, select, false

from forge_backend.models import ActivityEvent, EmailCampaign, EmailCampaignRecipient, Lead, LeadContactIdentity, SendLog, SmsCampaign, SmsCampaignRecipient
from forge_backend.services.lead_identity import normalize_email, normalize_phone, parse_status


class LeadFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sheet: str | None = Field(default=None, max_length=240)
    status: str | None = Field(default=None, max_length=32)
    q: str | None = Field(default=None, max_length=120)
    owner_user_id: str | None = Field(default=None, max_length=36)
    revenue_min: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    revenue_max: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    approval_min: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    approval_max: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    favorite: bool | None = None
    attempted: bool | None = None
    has_followup: bool | None = None
    has_mobile: bool | None = None
    has_email: bool | None = None
    has_phone: bool | None = None
    has_landline: bool | None = None
    has_statements: bool | None = None
    sort: Literal["default", "company_asc", "revenue_asc", "revenue_desc", "contact_asc"] = "default"
    last_activity_from: datetime | None = None
    last_activity_to: datetime | None = None
    activity_type: str | None = Field(default=None, max_length=160)
    bank: str | None = Field(default=None, max_length=240)
    ownership: Literal['assigned', 'unassigned'] | None = None
    contacted: bool | None = None
    contact_channel: Literal['sms', 'whatsapp', 'email', 'call'] | None = None
    last_contact_from: datetime | None = None
    last_contact_to: datetime | None = None
    replied: bool | None = None
    unanswered: bool | None = None
    previous_campaign_id: str | None = Field(default=None, max_length=36)
    exclude_suppressed: bool = False
    lead_number_min: int | None = Field(default=None, ge=0, le=9007199254740991)
    lead_number_max: int | None = Field(default=None, ge=0, le=9007199254740991)
    followup_from: datetime | None = None
    followup_to: datetime | None = None
    missing_field: Literal['company', 'contact', 'address', 'city', 'state', 'zip', 'bank', 'revenue', 'approval'] | None = None

    @model_validator(mode='after')
    def valid_ranges(self):
        if self.status and parse_status(self.status) is None:
            raise ValueError("Unknown lead status")
        for lower, upper in ((self.revenue_min, self.revenue_max), (self.approval_min, self.approval_max),
                             (self.last_activity_from, self.last_activity_to), (self.last_contact_from, self.last_contact_to),
                             (self.lead_number_min,self.lead_number_max),(self.followup_from,self.followup_to)):
            if any(isinstance(v, datetime) and v.utcoffset() is None for v in (lower, upper)):
                raise ValueError('Activity dates require a timezone')
            if lower is not None and upper is not None and lower > upper:
                raise ValueError('Filter minimum must not exceed maximum')
        return self


def filtered_leads(user, criteria: LeadFilters, *, campaign: bool = False, export: bool = False):
    # Shared individual search and live campaigns are distinct from browsing or exporting complete owner lead sheets.
    query = select(Lead)
    query = query.where(lead_scope(user))
    if not campaign and (export or criteria.sheet or criteria.owner_user_id or not (criteria.q or "").strip()):
        query = query.where(non_owner_lead_scope(user))
    if criteria.owner_user_id:
        query = query.where(Lead.owner_user_id == criteria.owner_user_id)
    if criteria.sheet:
        query = query.where(Lead.sheet_name == criteria.sheet)
    if criteria.status:
        query = query.where(Lead.status == parse_status(criteria.status))
    if criteria.q and criteria.q.strip():
        value = criteria.q.strip()
        contact = select(LeadContactIdentity.id).where(LeadContactIdentity.lead_id == Lead.id,
            or_(LeadContactIdentity.display_value.icontains(value, autoescape=True), LeadContactIdentity.normalized_value.icontains(value, autoescape=True)))
        columns = (Lead.company_name, Lead.contact_name, Lead.external_id, Lead.dba)
        broad_match = or_(*(column.icontains(value, autoescape=True) for column in columns), contact.exists())
        if not campaign and not export and user.role != "owner":
            # Ordinary shared search is not an alternate way to enumerate Ben's
            # full sheet. Exact company/contact/ID or contact identity still
            # finds a shared lead; broad search remains available on rep leads.
            normalized = [normalize_email(value)]
            if all(character in "+0123456789() .-" for character in value):
                phone = normalize_phone(value)
                if phone:
                    normalized.append(phone)
            exact_contact = select(LeadContactIdentity.id).where(
                LeadContactIdentity.lead_id == Lead.id,
                or_(func.lower(LeadContactIdentity.display_value) == value.lower(),
                    LeadContactIdentity.normalized_value.in_(normalized))).exists()
            exact_match = or_(*(func.lower(column) == value.lower() for column in columns), exact_contact)
            query = query.where(or_(non_owner_lead_scope(user) & broad_match, exact_match))
        else:
            query = query.where(broad_match)
    for column, lower, upper in ((Lead.revenue_amount, criteria.revenue_min, criteria.revenue_max),
                                 (Lead.approval_amount, criteria.approval_min, criteria.approval_max),
                                 (Lead.last_activity_at, criteria.last_activity_from, criteria.last_activity_to)):
        if lower is not None:
            query = query.where(column >= lower)
        if upper is not None:
            query = query.where(column <= upper)
    for column, value in ((Lead.favorite, criteria.favorite), (Lead.attempted, criteria.attempted)):
        if value is not None:
            query = query.where(column.is_(value))
    if criteria.lead_number_min is not None or criteria.lead_number_max is not None:
        # CASE guards the cast against UUIDs, text and values outside the numeric ID format.
        number = case((Lead.external_id.regexp_match(r'^[0-9]{1,128}$'),cast(Lead.external_id, Numeric(128,0))),else_=None)
        query = query.where(number <= 9007199254740991)
        if criteria.lead_number_min is not None:
            query = query.where(number >= criteria.lead_number_min)
        if criteria.lead_number_max is not None:
            query = query.where(number <= criteria.lead_number_max)
    if criteria.followup_from is not None:
        query = query.where(Lead.followup_at >= criteria.followup_from)
    if criteria.followup_to is not None:
        query = query.where(Lead.followup_at <= criteria.followup_to)
    if criteria.has_followup is not None:
        query = query.where(Lead.followup_at.is_not(None) if criteria.has_followup else Lead.followup_at.is_(None))
    if criteria.ownership:
        query = query.where(Lead.owner_user_id.is_(None) if criteria.ownership == 'unassigned' else Lead.owner_user_id.is_not(None))
    for kind, value, phone_type in (('phone', criteria.has_phone, None), ('phone', criteria.has_mobile, 'mobile'), ('phone', criteria.has_landline, 'landline'), ('email', criteria.has_email, None)):
        if value is None:
            continue
        identity = select(LeadContactIdentity.id).where(LeadContactIdentity.lead_id == Lead.id,
                    LeadContactIdentity.kind == kind, LeadContactIdentity.normalized_value != '')
        if kind != 'email':
            identity = identity.where(LeadContactIdentity.invalid.is_(False))
        if phone_type:
            identity = identity.where(func.lower(LeadContactIdentity.phone_type) == phone_type)
        exists = identity.exists()
        query = query.where(exists if value else ~exists)
    if criteria.has_statements is not None:
        count = func.coalesce(func.json_array_length(Lead.statements_json), 0)
        query = query.where(count > 0 if criteria.has_statements else count == 0)
    if criteria.bank:
        query = query.where(Lead.bank_name == criteria.bank)
    if criteria.missing_field:
        column = {
            'company': Lead.company_name, 'contact': Lead.contact_name,
            'address': Lead.address, 'city': Lead.city, 'state': Lead.state,
            'zip': Lead.zip_code, 'bank': Lead.bank_name,
            'revenue': Lead.revenue_amount, 'approval': Lead.approval_amount,
        }[criteria.missing_field]
        if criteria.missing_field in ('revenue', 'approval'):
            query = query.where(column.is_(None))
        else:
            query = query.where(or_(column.is_(None), func.trim(column) == ''))
    if criteria.activity_type:
        query = query.where(Lead.last_activity_type == criteria.activity_type)
    if criteria.contacted is not None or criteria.last_contact_from is not None or criteria.last_contact_to is not None or criteria.unanswered is not None:
        sends = select(func.max(SendLog.sent_at)).where(SendLog.lead_id == Lead.id)
        if criteria.contact_channel:
            sends = sends.where(SendLog.channel == criteria.contact_channel)
        latest_send = sends.correlate(Lead).scalar_subquery()
        if criteria.contacted is not None:
            query = query.where(latest_send.is_not(None) if criteria.contacted else latest_send.is_(None))
        if criteria.last_contact_from is not None:
            query = query.where(latest_send >= criteria.last_contact_from)
        if criteria.last_contact_to is not None:
            query = query.where(latest_send <= criteria.last_contact_to)
    if criteria.replied is not None or criteria.unanswered is not None:
        channels = [criteria.contact_channel] if criteria.contact_channel else ['sms', 'email', 'whatsapp']
        replies = select(func.max(ActivityEvent.occurred_at)).where(ActivityEvent.lead_id == Lead.external_id,
                    ActivityEvent.event_type.in_([f'{channel}_reply_received' for channel in channels]))
        latest_reply = replies.correlate(Lead).scalar_subquery()
        if criteria.replied is not None:
            query = query.where(latest_reply.is_not(None) if criteria.replied else latest_reply.is_(None))
        if criteria.unanswered is not None:
            # No send is not an unanswered send; an older reply does not answer a later send.
            query = query.where(latest_send.is_not(None))
            condition = or_(latest_reply.is_(None), latest_reply < latest_send)
            query = query.where(condition if criteria.unanswered else ~condition)
    if criteria.previous_campaign_id:
        sms = select(SmsCampaignRecipient.id).join(SmsCampaign, SmsCampaign.id == SmsCampaignRecipient.campaign_id).where(
            SmsCampaignRecipient.lead_id == Lead.id, SmsCampaign.id == criteria.previous_campaign_id)
        email = select(EmailCampaignRecipient.id).join(EmailCampaign, EmailCampaign.id == EmailCampaignRecipient.campaign_id).where(
            EmailCampaignRecipient.lead_id == Lead.id, EmailCampaign.id == criteria.previous_campaign_id)
        if criteria.contact_channel == 'email':
            query = query.where(email.exists())
        elif criteria.contact_channel in ('sms','whatsapp'):
            query = query.where(sms.where(SmsCampaign.channel == criteria.contact_channel).exists())
        elif criteria.contact_channel == 'call':
            query = query.where(false())
        else:
            query = query.where(or_(sms.exists(), email.exists()))
    if criteria.exclude_suppressed:
        query = query.where(Lead.unsubscribed.is_(False), Lead.do_not_engage.is_(False), Lead.status != 'ignore')
    return query


def ordered_leads(query, criteria: LeadFilters):
    if criteria.sort == "contact_asc":
        name = func.coalesce(func.nullif(func.trim(Lead.contact_name), ""), Lead.company_name)
        return query.order_by(func.lower(name), Lead.external_id)
    if criteria.sort == "revenue_asc":
        return query.order_by(Lead.revenue_amount.asc().nullslast(), Lead.company_name, Lead.external_id)
    if criteria.sort == "revenue_desc":
        return query.order_by(Lead.revenue_amount.desc().nullslast(), Lead.company_name, Lead.external_id)
    if criteria.sort == "company_asc":
        return query.order_by(Lead.company_name, Lead.external_id)
    return query.order_by(Lead.sheet_name, Lead.company_name, Lead.external_id)
