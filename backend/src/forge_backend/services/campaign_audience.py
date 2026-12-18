"""Bounded, authorized campaign audience search. No sends or campaign mutations."""
from typing import Literal
import re
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from forge_backend.models import Lead, LeadContactIdentity, User
from forge_backend.services.lead_filters import LeadFilters, filtered_leads, ordered_leads
from forge_backend.services.lead_identity import STATUS_ORDER, campaign_block_reason, normalize_email, normalize_phone

MAX_AUDIENCE_PAGE_SIZE = 1000  # per-request resource bound, not a campaign cap

class CampaignAudienceQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channel: Literal['sms','whatsapp','email']
    sender_user_id: str | None = Field(default=None,max_length=36)
    criteria: LeadFilters = Field(default_factory=LeadFilters)
    suppression: list[str] = Field(default_factory=list,max_length=250)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=MAX_AUDIENCE_PAGE_SIZE, ge=1, le=MAX_AUDIENCE_PAGE_SIZE)
    expected_matching: int | None = Field(default=None, ge=0)


def phone_key(value: str) -> str:
    digits = re.sub(r"[^0-9]", "", value)
    return digits[1:] if len(digits) == 11 and digits.startswith('1') else digits


def local_suppressed(identities, rules):
    emails = [item.normalized_value.lower() for item in identities if item.kind=='email']
    phones = [phone_key(item.normalized_value) for item in identities if item.kind=='phone' and not item.invalid]
    for raw in rules:
        rule=raw.strip().lower()
        if not rule:
            continue
        if rule.startswith('@'):
            if any(email.endswith(rule) for email in emails): return True
        elif re.fullmatch(r'[+0-9\s().-]+',rule) and len(phone_key(rule))>=7:
            if any(phone.endswith(phone_key(rule)) for phone in phones): return True
        elif any(rule in email for email in emails):
            return True
    return False


def channel_recipient(identities, channel):
    valid = [item for item in identities if item.normalized_value and (item.kind == "email" or not item.invalid)]
    if channel=='email':
        return next((normalize_email(item.normalized_value) for item in valid if item.kind=='email'),'')
    phones=[item for item in valid if item.kind=='phone' and (item.phone_type or '').lower()!='landline']
    phones.sort(key=lambda item:(item.phone_type or '').lower()!='mobile')
    return normalize_phone(phones[0].normalized_value) if phones else ''


async def search_audience(db, actor, sender, data: CampaignAudienceQuery):
    # Sender restrictions intersect the actor's scope, never replace it.
    criteria=data.criteria.model_copy(update={'contact_channel':data.channel})
    scope=filtered_leads(actor,LeadFilters(), campaign=True)
    query=filtered_leads(actor,criteria, campaign=True)
    if criteria.owner_user_id:
        query=query.where(Lead.owner_user_id==criteria.owner_user_id)
    scope_ids=scope.with_only_columns(Lead.id).subquery()
    sheets=list((await db.scalars(select(Lead.sheet_name).where(Lead.id.in_(select(scope_ids.c.id))).distinct().order_by(Lead.sheet_name).limit(501))).all())
    owner_ids=list((await db.scalars(select(Lead.owner_user_id).where(Lead.id.in_(select(scope_ids.c.id)),Lead.owner_user_id.is_not(None)).distinct().order_by(Lead.owner_user_id).limit(501))).all())
    owners=list((await db.scalars(select(User).where(User.id.in_(owner_ids[:500])).order_by(User.display_name,User.id))).all()) if owner_ids else []
    facets={'sheets':sheets[:500], 'reps':[{'id':u.id,'name':u.display_name} for u in owners], 'statuses':list(STATUS_ORDER), 'truncated':len(sheets)>500 or len(owner_ids)>500}
    total=int(await db.scalar(select(func.count()).select_from(query.subquery())) or 0)
    page = {"offset": data.offset, "limit": data.limit, "next_offset": None}
    if data.expected_matching is not None and total != data.expected_matching:
        return {"matching": total, "candidates": [], "excluded": [], "facets": facets,
                **page, "error": "Audience changed during the query. Refresh the preview."}
    rows = list((await db.scalars(ordered_leads(query, criteria).offset(data.offset).limit(data.limit))).all())
    expected = min(data.limit, max(total - data.offset, 0))
    if len(rows) != expected:
        return {"matching": total, "candidates": [], "excluded": [], "facets": facets,
                **page, "error": "Audience changed during the query. Refresh the preview."}
    if data.offset + len(rows) < total:
        page["next_offset"] = data.offset + len(rows)
    ids=[row.id for row in rows]
    contacts=(await db.scalars(select(LeadContactIdentity).where(LeadContactIdentity.lead_id.in_(ids)).order_by(LeadContactIdentity.created_at,LeadContactIdentity.id))).all() if ids else []
    by_lead={}
    for identity in contacts: by_lead.setdefault(identity.lead_id,[]).append(identity)
    candidates=[]; excluded=[]
    for row in rows:
        identities=by_lead.get(row.id,[])
        item={'id':row.external_id,'serverId':row.id,'companyName':row.company_name,'revenue':row.revenue_amount}
        recipient=channel_recipient(identities,data.channel)
        reason=None
        if not recipient: reason='No channel contact'
        elif local_suppressed(identities,data.suppression): reason='Local suppression match'
        else:
            reason=await campaign_block_reason(db,row.id,data.channel,recipient)
        if reason: excluded.append({'lead':item,'reason':reason})
        else:
            candidates.append({**item,'recipient':recipient})
    return {'matching':total,'candidates':candidates,'excluded':excluded,'facets':facets,**page,'error':None}
