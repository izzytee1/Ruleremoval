"""Owner-managed representative accounts and workspace privacy settings."""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.api.dependencies import current_user
from forge_backend.core.database import db_session, set_request_context
from forge_backend.core.security import hash_password
from forge_backend.models import ActivityEvent, CrmSession, Organization, OrganizationMembership, Role, User
from forge_backend.services.account_management import change_password, provision_account
from forge_backend.services.mailbox_access import clear_personal_mailbox_credentials

router = APIRouter(prefix="/api/v1", tags=["accounts"])

async def account_owner(user: User = Depends(current_user)):
    if user.role != "owner" or getattr(user, "_forge_session", None) is None:
        raise HTTPException(403, "Sign in as the owner")
    return user


class UserCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=3, max_length=80, pattern=r"^[a-zA-Z0-9._-]+$")
    email: str = Field(min_length=3, max_length=320, pattern=r"^[^\s@,<>]+@[^\s@,<>]+\.[^\s@,<>]+$")
    display_name: str = Field(min_length=2, max_length=120)

    password: str = Field(min_length=12, max_length=200, repr=False)

    @field_validator("username", "email")
    @classmethod
    def normalize(cls, value):
        return value.lower()

    @field_validator("display_name")
    @classmethod
    def name(cls, value):
        value = value.strip()
        if len(value) < 2:
            raise ValueError("Enter a full name")
        return value


class PasswordResetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(min_length=12, max_length=200, repr=False)


class AccountStateIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    active: bool


async def rep_member(db, org, user_id):
    # Serialize account changes against the same user and membership.
    row = (await db.execute(select(User, OrganizationMembership).join(OrganizationMembership, OrganizationMembership.user_id == User.id)
        .join(Role, Role.id == OrganizationMembership.role_id).where(User.id == user_id,
            OrganizationMembership.organization_id == org, Role.organization_id == org, Role.system_name == "rep")
        .with_for_update(of=(User, OrganizationMembership)).execution_options(populate_existing=True))).first()
    if not row:
        raise HTTPException(404, "Representative not found")
    return row


async def require_single_organization(db, actor, user):
    # A password or account-state change must not alter another tenant's access.
    await set_request_context(db, user_id=user.id)
    try:
        other = await db.scalar(select(OrganizationMembership.organization_id).where(
            OrganizationMembership.user_id == user.id,
            OrganizationMembership.organization_id != actor._forge_organization_id,
            OrganizationMembership.active.is_(True)).limit(1))
        if other:
            raise HTTPException(409, "Account also belongs to another organization")
    finally:
        await set_request_context(db, user_id=actor.id)


async def revoke_account_sessions(db, actor, user):
    await set_request_context(db, user_id=user.id)
    try:
        await db.execute(update(CrmSession).where(CrmSession.user_id == user.id,
            CrmSession.revoked_at.is_(None)).values(revoked_at=datetime.now(timezone.utc)))
    finally:
        await set_request_context(db, user_id=actor.id)


class CreatedUserOut(BaseModel):
    id: str
    username: str
    email: str
    active: bool


class UserOkOut(BaseModel):
    id: str
    ok: bool


class UserActiveOut(BaseModel):
    id: str
    active: bool


class LeadVisibilityOut(BaseModel):
    owner_leads_private: bool


class PersonalEmailRowOut(BaseModel):
    id: str
    name: str
    allowed: bool


class PersonalEmailAllowedOut(BaseModel):
    allowed: bool


class RepresentativeOut(BaseModel):
    id: str
    name: str
    username: str
    email: str
    active: bool
    password_set: bool


@router.post("/users", status_code=201, response_model=CreatedUserOut)
async def create_user(data: UserCreateIn, response: Response, actor: User = Depends(account_owner), db: AsyncSession = Depends(db_session)):
    password_hash = await run_in_threadpool(hash_password, data.password)
    user = await provision_account(db, actor, username=data.username, email=data.email, display_name=data.display_name,
        password_hash=password_hash, role_name="rep")
    await db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"id": user.id, "username": user.username, "email": user.email, "active": user.active}


@router.post("/users/{user_id}/password", response_model=UserOkOut)
async def reset_user_password(user_id: str, data: PasswordResetIn, response: Response, actor: User = Depends(account_owner), db: AsyncSession = Depends(db_session)):
    user, membership = await rep_member(db, actor._forge_organization_id, user_id)
    await require_single_organization(db, actor, user)
    if not membership.active:
        raise HTTPException(404, "Representative not found")
    # An owner-set password must never carry over the representative's previous
    # personal mailbox authorization. Revoke it atomically with the reset.
    membership.personal_email_allowed = False
    await db.flush()
    await clear_personal_mailbox_credentials(db, user.id)
    change_password(db, actor, user, await run_in_threadpool(hash_password, data.password))
    await revoke_account_sessions(db, actor, user)
    await db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"id": user.id, "ok": True}


@router.patch("/users/{user_id}/state", response_model=UserActiveOut)
async def set_account_state(user_id: str, data: AccountStateIn, actor: User = Depends(account_owner), db: AsyncSession = Depends(db_session)):
    user, membership = await rep_member(db, actor._forge_organization_id, user_id)
    if not membership.active:
        raise HTTPException(409, "Inactive legacy membership requires migration")
    if user.active != data.active:
        await require_single_organization(db, actor, user)
        await revoke_account_sessions(db, actor, user)
        user.active = data.active
        user.token_version += 1
        db.add(ActivityEvent(actor_user_id=actor.id, event_type="account_state_changed", summary="Representative account state changed", metadata_json={"user_id":user.id,"active":data.active}))
        await db.commit()
    return {"id":user.id, "active":user.active and membership.active}


class LeadVisibilityIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    owner_leads_private: StrictBool


@router.get("/auth/lead-visibility", response_model=LeadVisibilityOut)
async def read_lead_visibility(actor: User = Depends(account_owner), db: AsyncSession = Depends(db_session)):
    org = await db.get(Organization, actor._forge_organization_id, populate_existing=True)
    return {"owner_leads_private": org.owner_leads_private}


@router.put("/auth/lead-visibility", response_model=LeadVisibilityOut)
async def update_lead_visibility(data: LeadVisibilityIn, actor: User = Depends(account_owner), db: AsyncSession = Depends(db_session)):
    org = await db.get(Organization, actor._forge_organization_id, with_for_update=True, populate_existing=True)
    org.owner_leads_private = data.owner_leads_private
    await db.commit()
    return {"owner_leads_private": org.owner_leads_private}


class PersonalEmailIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allowed: StrictBool


@router.get("/auth/personal-email-settings", response_model=list[PersonalEmailRowOut])
async def read_personal_email_settings(actor: User = Depends(account_owner), db: AsyncSession = Depends(db_session)):
    rows = (await db.execute(select(User, OrganizationMembership).join(
        OrganizationMembership, OrganizationMembership.user_id == User.id).where(
        OrganizationMembership.organization_id == actor._forge_organization_id).order_by(User.display_name))).all()
    return [{"id": user.id, "name": user.display_name, "allowed": member.personal_email_allowed} for user, member in rows]


@router.put("/auth/personal-email-settings/{user_id}", response_model=PersonalEmailAllowedOut)
async def update_personal_email_settings(user_id: str, data: PersonalEmailIn, actor: User = Depends(account_owner), db: AsyncSession = Depends(db_session)):
    member = await db.get(OrganizationMembership, (actor._forge_organization_id, user_id), with_for_update=True)
    if not member:
        raise HTTPException(404, "Account not found")
    changed = member.personal_email_allowed != data.allowed
    member.personal_email_allowed = data.allowed
    if changed:
        db.add(ActivityEvent(actor_user_id=actor.id, event_type="personal_mail_policy_changed",
            summary="Personal mailbox access setting changed", metadata_json={"user_id": user_id, "allowed": data.allowed}))
    if not data.allowed:
        # Flush the disabled flag before the narrowly scoped database revocation.
        await db.flush()
        await clear_personal_mailbox_credentials(db, user_id)
    await db.commit()
    return {"allowed": member.personal_email_allowed}


@router.get("/auth/account-settings", response_class=HTMLResponse, include_in_schema=False)
async def account_page():
    return HTMLResponse(ACCOUNT_PAGE, headers={"Cache-Control":"no-store"})


@router.get("/auth/account-settings.js", include_in_schema=False)
async def account_script():
    return Response(ACCOUNT_SCRIPT, media_type="application/javascript", headers={"Cache-Control":"no-store"})


STYLE = """<style>*{box-sizing:border-box}body{margin:0;background:#f5f5f7;color:#272730;font:15px system-ui,sans-serif}main{max-width:680px;margin:8vh auto;padding:36px;background:white;border:1px solid #e2e2e8;border-radius:20px}h1{font-size:26px;margin:0 0 20px}label{display:block;margin-top:14px}input,button{font:inherit;border-radius:8px;padding:11px;border:1px solid #d5d5dd}input{display:block;width:100%;margin-top:5px}button{background:#3f3161;color:white;border:0;cursor:pointer;margin:12px 6px 4px 0}small{color:#686875}p{overflow-wrap:anywhere}article{border-top:1px solid #e2e2e8;padding:12px 0} [hidden]{display:none}</style>"""
ACCOUNT_PAGE = f'''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Aurora | Accounts</title>{STYLE}<main><h1>Representative accounts</h1><p id="signin" hidden>Sign in through the CRM before managing representative accounts.</p><section id="admin" hidden><label><input id="private-leads" type="checkbox" style="width:auto;display:inline"> Make My Leads Private</label><form id="create"><label>Full name<input name="display_name" required minlength="2" maxlength="120"></label><label>Username<input name="username" required minlength="3" maxlength="80" pattern="[a-zA-Z0-9._-]+"></label><label>Email<input name="email" type="email" required></label><label>Password<input name="password" type="password" minlength="12" maxlength="200" autocomplete="new-password" required></label><button>Create account</button></form><h2>Personal email connections</h2><div id="personal-email"></div><h2>Representatives</h2><div id="users"></div></section><p id="status" role="status"></p></main><script src="account-settings.js" defer></script></html>'''
ACCOUNT_SCRIPT = r'''const $=id=>document.getElementById(id);let org='';
async function api(path,method='GET',data){const headers={'Content-Type':'application/json'};if(org)headers['X-Organization-ID']=org;const r=await fetch('/api/v1'+path,{method,headers,body:data===undefined?undefined:JSON.stringify(data),cache:'no-store'});const x=await r.json();if(!r.ok)throw Error(typeof x.detail==='string'?x.detail:'Request failed');return x;}
const status=t=>$('status').textContent=t;
function submit(form,fn){form.addEventListener('submit',async e=>{e.preventDefault();const b=form.querySelector('button');b.disabled=true;try{await fn(Object.fromEntries(new FormData(form)));}catch(e){status(e.message)}finally{b.disabled=false}})}
async function refresh(){const rows=await api('/auth/representatives');$('users').replaceChildren();for(const u of rows){const a=document.createElement('article');const t=document.createElement('div');t.textContent=u.name+' · '+u.username+' · '+(u.active?(u.password_set?'Active':'Password not set'):'Inactive');a.append(t);const form=document.createElement('form');const p=document.createElement('input');p.type='password';p.name='password';p.minLength=12;p.maxLength=200;p.required=true;p.autocomplete='new-password';p.placeholder='New password (disconnects personal email)';p.setAttribute('aria-label','New password for '+u.name);const reset=document.createElement('button');reset.textContent='Set password';form.append(p,reset);submit(form,async d=>{await api('/users/'+u.id+'/password','POST',d);form.reset();status('Password updated. Old sessions revoked and personal email disconnected.');await refresh();await refreshPersonalEmail()});a.append(form);const b=document.createElement('button');b.textContent=u.active?'Deactivate':'Reactivate';b.onclick=async()=>{b.disabled=true;try{await api('/users/'+u.id+'/state','PATCH',{active:!u.active});await refresh()}catch(e){status(e.message)}finally{b.disabled=false}};a.append(b);$('users').append(a)}}
async function refreshPersonalEmail(){const rows=await api('/auth/personal-email-settings');const root=$('personal-email');root.replaceChildren();for(const u of rows){const label=document.createElement('label');const input=document.createElement('input');input.type='checkbox';input.style.cssText='width:auto;display:inline';input.checked=u.allowed;input.onchange=async()=>{input.disabled=true;try{input.checked=(await api('/auth/personal-email-settings/'+u.id,'PUT',{allowed:input.checked})).allowed;status('Personal email setting saved.')}catch(e){input.checked=!input.checked;status(e.message)}finally{input.disabled=false}};label.append(input,document.createTextNode(' '+u.name));root.append(label)}}
async function initialize(){const list=await api('/auth/organizations');const owners=list.filter(o=>o.role==='owner');if(owners.length!==1)throw Error('An owner account with one organization is required');org=owners[0].id;const share=$('private-leads');share.checked=(await api('/auth/lead-visibility')).owner_leads_private;share.onchange=async()=>{share.disabled=true;try{share.checked=(await api('/auth/lead-visibility','PUT',{owner_leads_private:share.checked})).owner_leads_private;status('Lead visibility saved.')}catch(e){share.checked=!share.checked;status(e.message)}finally{share.disabled=false}};await refresh();await refreshPersonalEmail();$('admin').hidden=false;status('');}initialize().catch(e=>{$('signin').hidden=false;status(e.message)});submit($('create'),async d=>{await api('/users','POST',d);$('create').reset();status('Representative account created.');await refresh()});
'''


@router.get("/auth/representatives", response_model=list[RepresentativeOut])
async def representatives(actor: User = Depends(account_owner), db: AsyncSession = Depends(db_session)):
    rows = (await db.execute(select(User, OrganizationMembership).join(OrganizationMembership, OrganizationMembership.user_id == User.id)
        .join(Role, Role.id == OrganizationMembership.role_id).where(OrganizationMembership.organization_id == actor._forge_organization_id,
            Role.organization_id == actor._forge_organization_id, Role.system_name == "rep").order_by(User.display_name))).all()
    return [{"id":u.id,"name":u.display_name,"username":u.username,"email":u.email,"active":u.active and m.active,"password_set":bool(u.password_hash)} for u,m in rows]
