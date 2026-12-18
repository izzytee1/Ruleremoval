"""Organization-scoped, append-only MCA review memory. Never learns automatically."""
from __future__ import annotations

import re
import unicodedata
from typing import Literal
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from forge_backend.models import McaLearningEvent

def normalize_originator(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", unicodedata.normalize("NFKC", value).lower()).strip()


class LearningDecision(BaseModel):
    originator_name: str = Field(min_length=3, max_length=80)
    originator_id: str = Field(min_length=10, max_length=12)
    decision: Literal["confirmed_mca", "rejected_mca", "revoked"]
    funder_name: str = Field(default="", max_length=120)
    expected_revision: int = Field(default=0, ge=0)
    reviewed: Literal[True]

    @model_validator(mode="after")
    def validate_fingerprint(self):
        self.originator_name = normalize_originator(self.originator_name)
        self.originator_id = re.sub(r"\s+", "", self.originator_id).upper()
        self.funder_name = self.funder_name.strip()
        if len(self.originator_name) < 3 or not re.search(r"[a-z]", self.originator_name):
            raise ValueError("Use the actual ACH company name")
        if not re.fullmatch(r"[A-Z0-9]{10}", self.originator_id) or re.fullmatch(r"X{2,}[A-Z0-9]*", self.originator_id):
            raise ValueError("A complete, unmasked 10-character company ID is required")
        if self.decision == "confirmed_mca" and not self.funder_name:
            raise ValueError("Enter the manually verified funding company")
        if self.decision != "confirmed_mca":
            self.funder_name = ""
        if self.decision == "revoked" and self.expected_revision == 0:
            raise ValueError("Only an existing decision can be revoked")
        return self


def event_payload(event: McaLearningEvent) -> dict:
    return {"originator_name": event.originator_name, "originator_id": event.originator_id,
            "decision": event.decision, "funder_name": event.funder_name, "revision": event.revision,
            "reviewed_by": event.reviewed_by_user_id, "reviewed_at": event.created_at.isoformat()}


def latest_query(organization_id: str):
    latest = (select(McaLearningEvent.originator_name, McaLearningEvent.originator_id,
                     func.max(McaLearningEvent.revision).label("revision"))
              .where(McaLearningEvent.organization_id == organization_id)
              .group_by(McaLearningEvent.originator_name, McaLearningEvent.originator_id).subquery())
    return (select(McaLearningEvent).join(latest,
            (McaLearningEvent.originator_name == latest.c.originator_name) &
            (McaLearningEvent.originator_id == latest.c.originator_id) &
            (McaLearningEvent.revision == latest.c.revision))
            .where(McaLearningEvent.organization_id == organization_id))


async def active_rules(db: AsyncSession, organization_id: str) -> list[dict]:
    rows = (await db.scalars(latest_query(organization_id).where(McaLearningEvent.decision != "revoked")
                             .order_by(McaLearningEvent.originator_name, McaLearningEvent.originator_id))).all()
    return [event_payload(row) for row in rows]
