"""Master 09 source qualification: isolated persistence and provider test doubles."""
import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.dialects import postgresql

from forge_backend.api import router as api
from forge_backend.core.config import settings
from forge_backend.main import app
from forge_backend.models import OutboundReservation
from forge_backend.services import email_transport, phone_engine
from forge_backend.services.email_tracking import parse_tracking_token, tracking_path
from forge_backend.services.outbound_reservations import operation_key, reservation_insert


def run(coro):
    return asyncio.run(coro)


def test_manual_keys_use_existing_durable_constraint_and_tenant_scope():
    engine = create_engine("sqlite://")
    OutboundReservation.__table__.create(engine)
    key = operation_key("manual", "actor", "sms", "test-operation-0001")
    def statement(org):
        return reservation_insert(org, key, "sms", scope="manual", parent_id="actor", item_id=key[:36])
    with engine.begin() as conn:
        conn.execute(statement("org-1"))
        conn.execute(statement("org-2"))
    with pytest.raises(IntegrityError):
        with engine.begin() as conn:
            conn.execute(statement("org-1"))
    engine.dispose()


def test_manual_reservation_blocks_duplicate_and_separates_actors(monkeypatch):
    reserve = AsyncMock(side_effect=[True, False, True])
    record = AsyncMock()
    monkeypatch.setattr(api, "reserve_outbound_send", reserve)
    monkeypatch.setattr(api, "record_outbound_send", record)
    db = object()
    user = SimpleNamespace(id="actor-a")
    token = "test-operation-0001"
    key = run(api.reserve_manual_send(db, user, "sms", token))
    with pytest.raises(HTTPException) as err:
        run(api.reserve_manual_send(db, user, "sms", token))
    assert err.value.status_code == 409
    other = run(api.reserve_manual_send(db, SimpleNamespace(id="actor-b"), "sms", token))
    assert key != other
    assert run(api.reserve_manual_send(db, user, "sms", None)) is None
    assert run(api.reserve_manual_send(db, user, "call", None)) is None
    assert reserve.await_count == 3
    run(api.finish_manual_send(db, key))
    run(api.finish_manual_send(db, None))
    record.assert_awaited_once_with(db, key=key)


@pytest.mark.parametrize("channel", ["sms", "whatsapp"])
def test_independent_manual_sends_without_key_reach_simulated_provider(monkeypatch, channel):
    monkeypatch.setattr(api, "require_phone_recipient_access", AsyncMock(return_value=None))
    monkeypatch.setattr(api, "campaign_block_reason", AsyncMock(return_value=None))
    db = SimpleNamespace(commit=AsyncMock())
    user = SimpleNamespace(id="actor", role="rep")
    if channel == "sms":
        provider = AsyncMock(return_value={"ok": True, "acceptedByPhone": True, "deviceId": "device"})
        monkeypatch.setattr(api, "phone_request", provider)
        record = AsyncMock()
        monkeypatch.setattr(api, "record_sms_acceptance", record)
        send = lambda: api.communication_sms(api.CommunicationSmsIn(device_id="device", phone_number="2125550100", body="Hello"), user, db, None)
        assert run(send())["accepted_by_phone"] is True
        assert run(send())["accepted_by_phone"] is True
    else:
        provider = AsyncMock(side_effect=[{"id": "wa-one"}, {"id": "wa-two"}])
        monkeypatch.setattr(api, "wa_request", provider)
        record = AsyncMock()
        monkeypatch.setattr(api, "record_whatsapp_acceptance", record)
        send = lambda: api.communication_whatsapp(api.CommunicationWhatsAppIn(phone_number="2125550100", body="Hello"), user, db, None)
        assert run(send())["wa_message_id"] == "wa-one"
        assert run(send())["wa_message_id"] == "wa-two"
    assert provider.await_count == record.await_count == db.commit.await_count == 2


def test_duplicated_key_email_never_calls_provider(monkeypatch):
    mailbox = SimpleNamespace(id="mb", email_address="work@scottdaleinvestments.com")
    db = SimpleNamespace()
    user = SimpleNamespace(id="actor", role="rep")
    monkeypatch.setattr(api, "resolve_sending_mailbox", AsyncMock(return_value=mailbox))
    monkeypatch.setattr(api, "require_email_recipient_access", AsyncMock(return_value=None))
    monkeypatch.setattr(api, "reserve_outbound_send", AsyncMock(return_value=False))
    provider = AsyncMock()
    monkeypatch.setattr(api, "run_in_threadpool", provider)
    key = "same-operation-0001"
    with pytest.raises(HTTPException) as err:
        run(api.communication_email_send(api.CommunicationEmailIn(from_mailbox="mb", to="x@example.test", body="Hi"), user, db, key))
    assert err.value.status_code == 409
    with pytest.raises(HTTPException) as err:
        run(api.communication_email_send_multipart(from_mailbox="mb", to="x@example.test", cc=None, bcc=None,
            subject="", body="Hi", html=None, lead_id=None, track=False, files=[], user=user, db=db, idempotency_key=key))
    assert err.value.status_code == 409
    provider.assert_not_awaited()


def test_duplicate_manual_call_never_reaches_provider(monkeypatch):
    # Exercise the shared destination guard; this isolated lookup has no matching lead.
    db = SimpleNamespace(scalar=AsyncMock(return_value=None))
    monkeypatch.setattr(api, "campaign_block_reason", AsyncMock(return_value=None))
    monkeypatch.setattr(api, "reserve_outbound_send", AsyncMock(return_value=False))
    provider = AsyncMock()
    monkeypatch.setattr(api, "phone_request", provider)
    with pytest.raises(HTTPException) as err:
        run(api.communication_call_start(api.CommunicationCallIn(device_id="device",phone_number="2125550100"),
             SimpleNamespace(id="actor",role="rep"), db, "test-operation-0001"))
    assert err.value.status_code == 409
    db.scalar.assert_awaited_once()
    provider.assert_not_awaited()


def test_all_manual_dispatch_routes_advertise_optional_key():
    paths = app.openapi()["paths"]
    for route in ("calls/start", "sms", "whatsapp", "email/send", "email/send-multipart"):
        parameters = paths["/api/v1/communications/"+route]["post"]["parameters"]
        key = next(p for p in parameters if p["name"] == "Idempotency-Key")
        assert key["in"] == "header" and key["required"] is False


def test_reconciliation_query_cannot_list_other_tenants(monkeypatch):
    now = datetime.now(timezone.utc)
    row = SimpleNamespace(operation_key="a"*64,scope="manual",parent_id="actor",item_id="item",channel="sms",state="reserved",created_at=now)
    db=SimpleNamespace(info={"organization_id":"org-1"},scalars=AsyncMock(return_value=SimpleNamespace(all=lambda:[row])))
    result=run(api.command_outbound_reservations(None,db,100,0))
    sql=str(db.scalars.await_args.args[0].compile(dialect=postgresql.dialect(),compile_kwargs={"literal_binds":True}))
    assert "organization_id = 'org-1'" in sql and "state = 'reserved'" in sql
    assert result["items"][0]["operation_key"] == "a"*64
    assert "body" not in result["items"][0]


def test_tracking_path_is_signed_and_tenant_bound(monkeypatch):
    monkeypatch.setattr(settings,"env","production")
    path=tracking_path("token-1","org-1")
    value=path.rsplit("/",1)[-1].removesuffix(".gif")
    assert parse_tracking_token(value)==("token-1","org-1")
    assert parse_tracking_token(value.replace("org-1","org-2")) is None
    assert parse_tracking_token(value.replace("token-1","token-2")) is None
    assert parse_tracking_token("token-1") is None
    with pytest.raises(RuntimeError): tracking_path("token-1",None)
    monkeypatch.setattr(settings,"env","development")
    assert parse_tracking_token("token-1")==("token-1",None)


def test_invalid_tracking_signature_never_queries_database(monkeypatch):
    monkeypatch.setattr(settings,"env","production")
    db=SimpleNamespace(scalar=AsyncMock(),commit=AsyncMock())
    response=run(api.open_email_tracking("token.org."+"0"*64,db))
    assert response.status_code==200 and response.media_type=="image/gif"
    db.scalar.assert_not_awaited()
    db.commit.assert_not_awaited()


def test_valid_tracking_link_sets_tenant_before_lookup(monkeypatch):
    monkeypatch.setattr(settings,"env","production")
    events=[]
    async def context(db, **kwargs): events.append(("context",kwargs))
    async def query(stmt): events.append(("query",stmt)); return None
    monkeypatch.setattr(api,"set_request_context",context)
    db=SimpleNamespace(scalar=query)
    value=tracking_path("token","org-1").rsplit("/",1)[-1].removesuffix(".gif")
    assert run(api.open_email_tracking(value,db)).status_code==200
    assert events[0]==("context",{"organization_id":"org-1"})
    assert events[1][0]=="query"


def test_phone_bridge_rejects_unavailable_or_foreign_device_before_fallback(monkeypatch):
    from forge_backend.services import campaign_engine
    from forge_backend.services.bridge_registry import phone_bridges
    monkeypatch.setattr(campaign_engine, "get_phone_devices", AsyncMock(return_value=[]))
    fallback=AsyncMock()
    monkeypatch.setattr(phone_bridges,"relay_for_user",fallback)
    with pytest.raises(phone_engine.PhoneEngineError,match="unavailable or ambiguous"):
        run(phone_engine.phone_request("POST","/call",{"deviceMode":"device:foreign"},user_id="rep"))
    fallback.assert_not_called()


def test_call_controls_are_bound_to_recorded_owner(monkeypatch):
    provider=AsyncMock(return_value={"ok":True,"held":True,"deviceId":"device"})
    monkeypatch.setattr(api,"phone_request",provider)
    call=SimpleNamespace(id="call",user_id="actor",device_id="device",state="active",lead_id=None,remote_number="+12125550100",native_bridge_connection_id=None)
    monkeypatch.setattr(api,"require_phone_recipient_access",AsyncMock(return_value=None))
    db=SimpleNamespace(scalar=AsyncMock(return_value=call))
    result=run(api.communication_call_hold("call",SimpleNamespace(id="actor",role="rep"),db))
    assert result["held"] is True
    provider.assert_awaited_once_with("POST","/hold",{"deviceId":"device"},user_id="actor")


def test_already_ended_call_cannot_hang_up_new_call(monkeypatch):
    provider=AsyncMock()
    monkeypatch.setattr(api,"phone_request",provider)
    call=SimpleNamespace(id="call",user_id="actor",state="ended",lead_id=None,remote_number="+12125550100")
    monkeypatch.setattr(api,"require_phone_recipient_access",AsyncMock(return_value=None))
    db=SimpleNamespace(scalar=AsyncMock(return_value=call))
    result=run(api.communication_call_end("call",SimpleNamespace(id="actor",role="rep"),db))
    assert result["state"]=="ended" and result["engine"]=={"already_ended":True}
    provider.assert_not_awaited()


def test_partial_smtp_acceptance_is_not_reported_as_complete(monkeypatch):
    class SMTP:
        def __init__(self,*args,**kwargs): pass
        def __enter__(self): return self
        def __exit__(self,*args): return False
        def login(self,*args): pass
        def send_message(self,*args,**kwargs): return {"rejected@example.com":(550,b"User unknown")}
    monkeypatch.setattr(email_transport.smtplib,"SMTP",SMTP)
    with pytest.raises(email_transport.EmailPartialDelivery,match="before retrying"):
        email_transport.send_email(sender_name="Test",sender_address="test@example.com",to="accepted@example.com",cc="rejected@example.com",bcc=None,subject="Test",body="Test",smtp_host="mail.invalid",smtp_port=587,smtp_use_tls=False,smtp_username="test",smtp_password="test")


def test_only_actual_unknown_address_is_invalidated(monkeypatch):
    mark=AsyncMock(return_value=object())
    monkeypatch.setattr(api,"mark_email_invalid",mark)
    db=SimpleNamespace(commit=AsyncMock())
    exc=email_transport.EmailRecipientsRefused({"a@example.com":(550,b"5.7.1 policy blocked"),"b@example.com":(550,b"5.1.1 user unknown")})
    response=run(api.refused_recipient_exception(db,exc))
    assert response.status_code==422
    mark.assert_awaited_once_with(db,"b@example.com","SMTP 550: mailbox not found")
    db.commit.assert_awaited_once()
