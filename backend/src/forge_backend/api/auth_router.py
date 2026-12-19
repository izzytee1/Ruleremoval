import hmac
import os
from typing import Literal

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.core.config import settings
from forge_backend.core.database import as_utc, db_session, set_request_context
from forge_backend.core.security import PBKDF2_ITERATIONS, create_token, verify_password, verify_token_claims
from forge_backend.services.crm_sessions import issue_session, revoke_statement
from forge_backend.services import bridge_pairing
from forge_backend.models import Organization, OrganizationMembership, Role, User
from forge_backend.api.dependencies import current_user, identity_user
from datetime import datetime, timezone

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
# Deliberately invalid digest, but the same password-work cost as a normal login.
_DUMMY_PASSWORD_HASH = f"pbkdf2_sha256${PBKDF2_ITERATIONS}${'00' * 16}${'00' * 32}"


def set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(settings.session_cookie_name, token, max_age=settings.session_ttl_hours * 3600,
                        httponly=True, secure=settings.session_cookie_secure, samesite="lax", path="/api/v1")


class UserOut(BaseModel):
    id: str
    username: str
    name: str
    role: str
    work_actor_id: str | None = None


class LoginOut(BaseModel):
    token: str
    expires_in_hours: int
    user: UserOut


class OkOut(BaseModel):
    ok: bool


class OrganizationOut(BaseModel):
    id: str
    user_id: str
    name: str
    slug: str
    role: str


class VoiceHelperTokenOut(BaseModel):
    token: str
    expires_in_seconds: int


def user_payload(user: User) -> dict:
    return {"id": user.id, "username": user.username, "name": user.display_name, "role": user.role,
            "work_actor_id": getattr(user, "_forge_work_actor_id", None)}


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=200)


@router.post("/login", response_model=LoginOut)
async def login(data: LoginIn, response: Response, db: AsyncSession = Depends(db_session)):
    normalized = data.username.strip().lower()
    await set_request_context(db, system_job=True)
    user = await db.scalar(select(User).where(func.lower(User.username) == normalized))
    # A fixed-shape rejection for "no such user", "inactive", "no password
    # set yet", and "wrong password" alike — never confirm which reason it was.
    eligible = bool(user and user.active and user.password_hash)
    stored = user.password_hash if eligible else _DUMMY_PASSWORD_HASH
    password_valid = await run_in_threadpool(verify_password, data.password, stored)
    if not eligible or not password_valid:
        raise HTTPException(401, "Invalid username or password")
    await set_request_context(db, user_id=user.id, system_job=False)
    token = issue_session(db, user)
    await db.commit()
    set_session_cookie(response, token)
    return {"token": token, "expires_in_hours": settings.session_ttl_hours, "user": user_payload(user)}


@router.post("/logout", response_model=OkOut)
async def logout(response: Response, authorization: str | None = Header(default=None),
                 session_cookie: str | None = Cookie(default=None, alias=settings.session_cookie_name),
                 db: AsyncSession = Depends(db_session)):
    credential = authorization.removeprefix("Bearer ").strip() if authorization and authorization.startswith("Bearer ") else session_cookie
    claims = verify_token_claims(credential, settings.secret_key)
    if claims:
        await set_request_context(db, user_id=claims.user_id)
        await db.execute(revoke_statement(claims.session_id, claims.user_id, datetime.now(timezone.utc)))
        await db.commit()
    response.delete_cookie(settings.session_cookie_name, path="/api/v1", secure=settings.session_cookie_secure, samesite="lax")
    return {"ok": True}


@router.get("/organizations", response_model=list[OrganizationOut])
async def organizations(user: User = Depends(identity_user), db: AsyncSession = Depends(db_session)):
    rows = (await db.execute(
        select(OrganizationMembership, Organization, Role)
        .join(Organization, Organization.id == OrganizationMembership.organization_id)
        .join(Role, Role.id == OrganizationMembership.role_id)
        .where(
            OrganizationMembership.user_id == user.id,
            OrganizationMembership.active.is_(True),
            Organization.active.is_(True),
        )
        .order_by(Organization.name)
    )).all()
    result = []
    session = getattr(user, "_forge_session", None)
    for membership, organization, role in rows:
        if role.organization_id != organization.id or (session is not None and session.organization_id and session.organization_id != organization.id):
            continue
        if role.system_name not in {"owner", "rep"}:
            continue
        result.append({
            "id": organization.id,
            "user_id": user.id,
            "name": organization.name,
            "slug": organization.slug,
            "role": role.system_name,
        })
    return result


@router.get("/me", response_model=UserOut)
async def me(user: User = Depends(current_user)):
    return user_payload(user)


@router.post("/activity", response_model=OkOut)
async def record_activity(_: User = Depends(current_user)):
    return {"ok": True}


@router.get("/voice-helper-token", response_model=VoiceHelperTokenOut)
async def voice_helper_token(user: User = Depends(current_user)):
    # The localhost helper cannot read HttpOnly cookies. Its short-lived
    # bearer token never becomes the browser's long-lived session.
    if getattr(user, "_forge_work_actor_id", None):
        raise HTTPException(403, "Connect native helpers from your own signed-in account")
    session = getattr(user, "_forge_session", None)
    if session is None:
        raise HTTPException(401, "Sign in required")
    ttl = min(300, int((as_utc(session.expires_at) - datetime.now(timezone.utc)).total_seconds()))
    if ttl <= 0:
        raise HTTPException(401, "Session expired")
    return {"token": create_token(user.id, settings.secret_key, ttl, user.token_version, session_id=session.id), "expires_in_seconds": ttl}


# Both native engines use this single browser approval flow. Only an existing
# authenticated CRM user can approve a request; the polling secret never enters the browser.
class BridgeStartOut(BaseModel):
    id: str
    secret: str
    code: str
    url: str
    expires_in_seconds: int


class BridgeDetailsOut(BaseModel):
    kind: str
    code: str
    trusted_launcher: bool


class BridgePollUserOut(BaseModel):
    id: str
    name: str


class BridgePollOut(BaseModel):
    pending: bool | None = None
    token: str | None = None
    organizationId: str | None = None
    user: BridgePollUserOut | None = None
    expiresAt: str | None = None


class BridgeStartIn(BaseModel):
    kind: Literal["phone", "wa"]


class BridgePollIn(BaseModel):
    id: str = Field(min_length=32, max_length=32)
    secret: str = Field(min_length=32, max_length=128)


@router.post("/bridge/start", response_model=BridgeStartOut)
async def start_bridge(data: BridgeStartIn, request: Request, response: Response,
                       launcher_proof: str | None = Header(default=None, alias="X-Aurora-Launcher-Proof")):
    response.headers["Cache-Control"] = "no-store"
    expected = os.environ.get("AURORA_LOCAL_LAUNCHER_HANDOFF", "")
    trusted = (data.kind == "phone" and request.client is not None
               and request.client.host == "127.0.0.1"
               and request.url.scheme == "http" and request.url.hostname == "127.0.0.1"
               and len(expected) >= 43 and expected.isascii() and launcher_proof is not None
               and launcher_proof.isascii() and hmac.compare_digest(launcher_proof, expected))
    return bridge_pairing.start(data.kind, trusted_launcher=trusted)


@router.get("/bridge/{connection_id}", response_model=BridgeDetailsOut)
async def bridge_details(connection_id: str, user: User = Depends(current_user)):
    return bridge_pairing.details(connection_id)


@router.post("/bridge/{connection_id}/approve", response_model=OkOut)
async def approve_bridge(connection_id: str, user: User = Depends(current_user)):
    bridge_pairing.approve(connection_id, user)
    return {"ok": True}


@router.post("/bridge/poll", response_model=BridgePollOut, response_model_exclude_none=True)
async def poll_bridge(data: BridgePollIn, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return bridge_pairing.poll(data.id, data.secret)
