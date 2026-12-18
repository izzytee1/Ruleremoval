"""Shared campaign audience queries and atomic audience imports."""
from fastapi import HTTPException
from sqlalchemy import select


async def audience_snapshot(db, campaign, recipient_model, address_field):
    rows = (await db.scalars(select(recipient_model).where(
        recipient_model.campaign_id == campaign.id).order_by(recipient_model.id))).all()
    return [{"id": row.id, "recipient": getattr(row, address_field), "status": row.status} for row in rows]


async def require_campaign_recipients(db, campaign, recipient_model):
    recipient_id = await db.scalar(select(recipient_model.id).where(
        recipient_model.campaign_id == campaign.id).limit(1))
    if recipient_id is None:
        raise HTTPException(409, "Add at least one recipient before starting the campaign")


async def reject_partial_commit(db, require_all, rejected):
    if require_all and rejected:
        await db.rollback()
        raise HTTPException(409, "Recipient eligibility changed. No recipients were added. Review again.")


async def campaign_job_replay(db, model, campaign_id, job_id, lead_id, address_field, address):
    """A supplied UUID identifies a queued job, not a destination."""
    if job_id is None:
        return False
    existing = await db.get(model, str(job_id))
    if existing is None:
        return False
    if (existing.campaign_id != campaign_id or existing.lead_id != lead_id
            or getattr(existing, address_field) != address):
        raise HTTPException(409, "Queued job ID already identifies a different operation")
    return True
