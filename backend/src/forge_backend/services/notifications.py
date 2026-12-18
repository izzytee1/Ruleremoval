"""Things a rep should be told about, stored for their screen to pick up.

There is no live push anywhere in this system — no websockets, no server-sent
events. A rep's screen asks the server what's new. So "notify" here means
"write a row the next poll will find", which is also why a notification
survives the rep being offline when it happened.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.models import Notification

__all__ = ["notify"]


async def notify(
    db: AsyncSession, *, user_id: str, kind: str, title: str, body: str = "",
    channel: str | None = None, lead_id: str | None = None, metadata: dict | None = None,
) -> Notification:
    row = Notification(
        user_id=user_id, kind=kind, title=title[:200], body=body,
        channel=channel, lead_id=lead_id, metadata_json=metadata or {},
    )
    db.add(row)
    return row
