"""Source-only regression fixtures: run in the separate qualification phase."""
from datetime import datetime, timezone

from sqlalchemy import select, func
from dbfixtures import temporary_database
from forge_backend.models import ActivityEvent, SendLog, User
from forge_backend.services.inbound_sync import store_phone_messages
from forge_backend.services.sending_policy import record_sms_acceptance


import pytest


@pytest.mark.parametrize("bridge_actor", ["sms-rep", "sms-other"])
def test_sms_acceptance_requires_exact_authenticated_sent_folder_evidence(bridge_actor):
    moment = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)
    handle = "0123456789abcdef"
    with temporary_database() as database:
        async def work(db):
            db.add_all([
                User(id="sms-rep", username="sms-rep", email="sms-rep@example.com", display_name="Rep", role="rep", active=True),
                User(id="sms-other", username="sms-other", email="sms-other@example.com", display_name="Other", role="rep", active=True),
            ])
            await db.flush()
            await record_sms_acceptance(db, engine={"providerHandle": handle, "deviceId": "phone-a"},
                                        user_id="sms-rep", bridge_user_id=bridge_actor, destination="+12125550100", lead=None, moment=moment)
            await db.flush()
            async def count():
                return await db.scalar(select(func.count(SendLog.id)))
            assert await count() == 0
            row = {"handle": handle, "deviceId": "phone-a", "folder": "Sent",
                   "to": "+12125550100", "body": "message", "date": moment.isoformat()}
            await store_phone_messages(db, [{**row, "handle": "local-sent-" + handle,
                                             "_authenticated_bridge_user": bridge_actor}])
            await store_phone_messages(db, [{**row, "_authenticated_bridge_user": "sms-rep" if bridge_actor == "sms-other" else "sms-other"}])
            assert await count() == 0
            await store_phone_messages(db, [{**row, "_authenticated_bridge_user": bridge_actor}])
            await db.flush()
            assert await count() == 1
            await store_phone_messages(db, [{**row, "_authenticated_bridge_user": bridge_actor}])
            await db.flush()
            assert await count() == 1
            event = await db.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "sms_confirmed_sent"))
            assert event.actor_user_id == "sms-rep"
            assert (await db.get(SendLog, event.id)).user_id == "sms-rep"
        database.run(work)
