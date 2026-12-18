from __future__ import annotations

from contextvars import ContextVar

current_organization_id: ContextVar[str] = ContextVar("forge_organization_id", default="")


def set_current_organization(organization_id: str | None) -> None:
    current_organization_id.set((organization_id or "").strip())
