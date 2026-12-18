"""Single persisted CRM session lifecycle."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import case, update
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.core.config import settings
from forge_backend.core.database import as_utc
from forge_backend.core.security import TokenClaims, create_token
from forge_backend.models import CrmSession, User


def issue_session(db: AsyncSession, user: User, *, organization_id: str | None = None) -> str:
    moment = datetime.now(timezone.utc)
    ttl = settings.session_ttl_hours * 3600
    session = CrmSession(id=str(uuid4()), user_id=user.id, organization_id=organization_id,
                         expires_at=moment + timedelta(seconds=ttl), last_activity_at=moment)
    db.add(session)
    return create_token(user.id, settings.secret_key, ttl, user.token_version or 0, session_id=session.id)


def session_is_live(session: CrmSession | None, claims: TokenClaims, moment: datetime) -> bool:
    return bool(session and session.id == claims.session_id and session.user_id == claims.user_id
                and session.revoked_at is None and as_utc(session.expires_at) > moment)


def touch_statement(session_id: str, user_id: str, moment: datetime):
    query = update(CrmSession).where(CrmSession.id == session_id, CrmSession.user_id == user_id,
        CrmSession.revoked_at.is_(None), CrmSession.expires_at > moment)
    # A delayed concurrent request must never move activity backwards.
    return query.values(last_activity_at=case((CrmSession.last_activity_at < moment, moment),
                                                else_=CrmSession.last_activity_at)).execution_options(synchronize_session="fetch")


def revoke_statement(session_id: str, user_id: str, moment: datetime):
    return update(CrmSession).where(CrmSession.id == session_id, CrmSession.user_id == user_id,
        CrmSession.revoked_at.is_(None)).values(revoked_at=moment)
