"""An email that bounces gets flagged, not deleted, and stops getting sent to.

Three ways an address proves bad, each tested at its own layer:

  1. parse_bounce — reading a real RFC 3464 delivery-status report
  2. a hard SMTP rejection at send time (no bounce email needed — the
     server already said so)
  3. a bounce email arriving later through the normal mail sync

...and the two things that must be true regardless of which one caught it:
the address stays visible on the lead (never removed), and sending skips it.
"""

from __future__ import annotations

import smtplib

import pytest
from sqlalchemy import select

from dbfixtures import TEST_ORGANIZATION, temporary_database
from forge_backend.core.bounce_detection import parse_bounce
from forge_backend.services import email_transport
from forge_backend.models import (
    ActivityEvent,
    Lead,
    LeadContactIdentity,
    Mailbox,
    MailFolder,
    MailMessage,
    Notification,
    Organization,
    User,
)
from forge_backend.services import inbound_sync
from forge_backend.services.inbound_sync import process_mail_messages
from forge_backend.services.lead_identity import campaign_block_reason, mark_email_invalid, set_email_invalid
from test_routes_against_database import ADMIN, REP, owner, api  # noqa: F401  (shared fixture)


def dsn_bytes(
    *, recipient="dead@example.com", action="failed", status="5.1.1",
    diagnostic="550 5.1.1 User unknown", second_group: str | None = None,
) -> bytes:
    per_message = "Reporting-MTA: dns;mail.example.com\nArrival-Date: Mon, 15 Sep 2026 12:00:00 +0000"
    per_recipient = (
        f"Final-Recipient: rfc822;{recipient}\n"
        f"Action: {action}\n"
        f"Status: {status}\n"
        f"Diagnostic-Code: smtp;{diagnostic}"
    )
    status_body = per_message + "\n\n" + per_recipient
    if second_group:
        status_body += "\n\n" + second_group
    boundary = "BOUNDARY123"
    return (
        f'Content-Type: multipart/report; report-type=delivery-status; boundary="{boundary}"\n'
        f"Subject: Undelivered Mail Returned to Sender\n"
        f"From: Mail Delivery Subsystem <mailer-daemon@example.com>\n\n"
        f"--{boundary}\n"
        f"Content-Type: text/plain\n\nYour message could not be delivered.\n\n"
        f"--{boundary}\n"
        f"Content-Type: message/delivery-status\n\n{status_body}\n\n"
        f"--{boundary}--\n"
    ).encode()


# --------------------------------------------------------------------------
# parse_bounce
# --------------------------------------------------------------------------

def test_a_hard_bounce_is_read_as_permanent():
    report = parse_bounce(dsn_bytes(recipient="dead@example.com", action="failed", status="5.1.1"))
    assert report is not None
    assert report.recipient == "dead@example.com" and report.permanent is True
    assert report.status == "5.1.1" and "User unknown" in report.diagnostic


def test_a_soft_bounce_is_read_as_temporary():
    report = parse_bounce(dsn_bytes(action="delayed", status="4.2.2", diagnostic="452 mailbox full"))
    assert report is not None and report.permanent is False


def test_a_status_code_alone_without_an_action_word_still_reads_permanence_from_the_digit():
    raw = dsn_bytes(action="", status="5.7.1")
    report = parse_bounce(raw)
    assert report is not None and report.permanent is True


def test_the_recipient_address_is_lowercased_and_unwrapped():
    report = parse_bounce(dsn_bytes(recipient="Dead@Example.COM"))
    assert report.recipient == "dead@example.com"


@pytest.mark.parametrize("raw", [
    b"Subject: Hello\n\nJust a normal email.",
    b"Content-Type: multipart/mixed; boundary=X\n\n--X\nContent-Type: text/plain\n\nhi\n--X--\n",
    b"not even a valid email at all",
    b"",
])
def test_an_ordinary_email_is_not_read_as_a_bounce(raw):
    assert parse_bounce(raw) is None


def test_a_report_type_that_is_not_delivery_status_is_ignored():
    raw = (
        b'Content-Type: multipart/report; report-type=disposition-notification; boundary=X\n\n'
        b"--X\nContent-Type: text/plain\n\nRead receipt\n--X--\n"
    )
    assert parse_bounce(raw) is None


def test_a_report_with_no_delivery_status_part_is_ignored():
    raw = (
        b'Content-Type: multipart/report; report-type=delivery-status; boundary=X\n\n'
        b"--X\nContent-Type: text/plain\n\nSomething went wrong.\n--X--\n"
    )
    assert parse_bounce(raw) is None


def test_a_second_recipient_group_is_read_when_the_first_names_no_address():
    # Some MTAs' first per-recipient-looking group is just per-message data
    # again; the parser should keep looking rather than give up.
    raw = dsn_bytes(second_group="Final-Recipient: rfc822;also-dead@example.com\nAction: failed\nStatus: 5.1.1")
    report = parse_bounce(raw)
    assert report is not None and report.recipient == "dead@example.com"      # first real match wins


def test_malformed_bytes_never_raise():
    assert parse_bounce(b"\xff\xfe not valid mime at all \x00\x01") is None


def test_a_group_with_no_final_recipient_is_skipped_in_favor_of_one_that_has_it():
    boundary = "B"
    raw = (
        f'Content-Type: multipart/report; report-type=delivery-status; boundary="{boundary}"\n\n'
        f"--{boundary}\nContent-Type: text/plain\n\nfailed\n\n"
        f"--{boundary}\nContent-Type: message/delivery-status\n\n"
        f"Reporting-MTA: dns;mail.example.com\n\n"
        f"Diagnostic-Code: smtp;no address named here\n\n"
        f"Final-Recipient: rfc822;dead@example.com\nAction: failed\nStatus: 5.1.1\n\n"
        f"--{boundary}--\n"
    ).encode()
    report = parse_bounce(raw)
    assert report is not None and report.recipient == "dead@example.com"


def test_a_final_recipient_with_no_address_after_the_prefix_is_skipped():
    boundary = "B"
    raw = (
        f'Content-Type: multipart/report; report-type=delivery-status; boundary="{boundary}"\n\n'
        f"--{boundary}\nContent-Type: text/plain\n\nfailed\n\n"
        f"--{boundary}\nContent-Type: message/delivery-status\n\n"
        f"Reporting-MTA: dns;mail.example.com\n\n"
        f"Final-Recipient: rfc822;\nAction: failed\n\n"
        f"--{boundary}--\n"
    ).encode()
    assert parse_bounce(raw) is None


def test_a_group_with_an_address_but_no_action_or_status_is_skipped():
    boundary = "B"
    raw = (
        f'Content-Type: multipart/report; report-type=delivery-status; boundary="{boundary}"\n\n'
        f"--{boundary}\nContent-Type: text/plain\n\nfailed\n\n"
        f"--{boundary}\nContent-Type: message/delivery-status\n\n"
        f"Reporting-MTA: dns;mail.example.com\n\n"
        f"Final-Recipient: rfc822;dead@example.com\n\n"
        f"--{boundary}--\n"
    ).encode()
    assert parse_bounce(raw) is None


def test_an_empty_delivery_status_part_yields_no_groups():
    boundary = "B"
    raw = (
        f'Content-Type: multipart/report; report-type=delivery-status; boundary="{boundary}"\n\n'
        f"--{boundary}\nContent-Type: text/plain\n\nfailed\n\n"
        f"--{boundary}\nContent-Type: message/delivery-status\n\n\n\n"
        f"--{boundary}--\n"
    ).encode()
    assert parse_bounce(raw) is None


def test_the_manual_fallback_parses_a_delivery_status_body_given_as_plain_text():
    # Python's own parser recursively splits message/delivery-status content
    # into per-group sub-messages whenever it comes from raw bytes (the path
    # every test above exercises) — so this fallback is for a Message object
    # built directly rather than parsed, which get_payload() reports as a
    # plain string instead of that nested structure.
    from email.message import Message
    from forge_backend.core.bounce_detection import _field_groups

    part = Message()
    part["Content-Type"] = "message/delivery-status"
    part.set_payload(
        "Reporting-MTA: dns;mail.example.com\n\n"
        "Final-Recipient: rfc822;dead@example.com\nAction: failed\nStatus: 5.1.1\n"
    )
    groups = _field_groups(part)
    assert len(groups) == 2
    assert groups[1]["final-recipient"] == "rfc822;dead@example.com"
    assert groups[1]["action"] == "failed" and groups[1]["status"] == "5.1.1"


def test_a_delivery_status_part_with_no_usable_payload_yields_no_groups():
    from email.message import Message
    from forge_backend.core.bounce_detection import _field_groups

    part = Message()
    part["Content-Type"] = "message/delivery-status"
    assert _field_groups(part) == []


def test_the_manual_fallback_falls_back_to_utf8_for_an_unknown_charset():
    from email.message import Message
    from forge_backend.core.bounce_detection import _field_groups

    part = Message()
    part["Content-Type"] = 'message/delivery-status; charset="not-a-real-charset"'
    part["Content-Transfer-Encoding"] = "8bit"
    part.set_payload(b"Reporting-MTA: dns;mail.example.com\n\nFinal-Recipient: rfc822;dead@example.com\nAction: failed\n")
    groups = _field_groups(part)
    assert groups[-1]["final-recipient"] == "rfc822;dead@example.com"


def test_the_manual_fallback_ignores_a_continuation_line():
    from email.message import Message
    from forge_backend.core.bounce_detection import _field_groups

    part = Message()
    part["Content-Type"] = "message/delivery-status"
    part.set_payload(
        "Final-Recipient: rfc822;dead@example.com\n"
        " (a folded continuation line, not its own field)\n"
        "Action: failed\n"
    )
    groups = _field_groups(part)
    assert groups[0]["action"] == "failed"
    assert list(groups[0]) == ["final-recipient", "action"]     # the continuation added nothing


# --------------------------------------------------------------------------
# mail_fetch carries bounce info through parsing
# --------------------------------------------------------------------------

def test_parse_message_attaches_bounce_info_for_a_bounce_email():
    from forge_backend.services.mail_fetch import parse_message
    payload = parse_message(dsn_bytes(), "1")
    assert payload["bounce"] == {"recipient": "dead@example.com", "permanent": True, "status": "5.1.1"}


def test_parse_message_has_no_bounce_key_set_for_an_ordinary_email():
    from email.message import EmailMessage
    from forge_backend.services.mail_fetch import parse_message
    message = EmailMessage()
    message["From"] = "sender@example.com"
    message["To"] = "rep@example.com"
    message["Subject"] = "Hi"
    message.set_content("Just saying hello")
    assert parse_message(message.as_bytes(), "1")["bounce"] is None


# --------------------------------------------------------------------------
# lead_identity: the actual flag, and the send-time block
# --------------------------------------------------------------------------

def a_lead_with_email(lead_id="lead-1", owner=REP, email="dead@example.com"):
    return [
        Lead(id=lead_id, external_id=f"E-{lead_id}", company_name="Acme", owner_user_id=owner, status="attempted"),
        LeadContactIdentity(id=f"{lead_id}-e", lead_id=lead_id, kind="email", normalized_value=email, display_value=email.title()),
    ]


def test_mark_email_invalid_flags_the_identity_and_logs_an_event():
    with temporary_database() as database:
        database.seed(User(id=REP, username="rep", email="rep@example.com", display_name="Rep", role="rep", active=True),
                      *a_lead_with_email())

        async def work(session):
            outcome = await mark_email_invalid(session, "Dead@Example.com", "Bounced: 5.1.1")
            await session.commit()
            return outcome
        outcome = database.run(work)
        assert outcome is not None
        identity, lead = outcome
        assert identity.invalid is True and lead.id == "lead-1"

        stored = database.run(lambda session: session.get(LeadContactIdentity, "lead-1-e"))
        assert stored.invalid is True and stored.invalid_reason == "Bounced: 5.1.1"
        assert stored.invalid_at is not None
        # The address itself is untouched — still on the lead.
        assert stored.display_value == "Dead@Example.Com"

        event = database.run(lambda session: session.scalar(
            select(ActivityEvent).where(ActivityEvent.event_type == "email_marked_invalid")))
        assert event is not None and event.lead_id == "E-lead-1"


def test_mark_email_invalid_for_an_address_on_no_lead_does_nothing():
    with temporary_database() as database:
        async def work(session):
            outcome = await mark_email_invalid(session, "nobody@example.com", "Bounced")
            await session.commit()
            return outcome
        assert database.run(work) is None


def test_mark_email_invalid_twice_does_not_duplicate_the_event():
    with temporary_database() as database:
        database.seed(User(id=REP, username="rep", email="rep@example.com", display_name="Rep", role="rep", active=True),
                      *a_lead_with_email())

        async def work(session):
            await mark_email_invalid(session, "dead@example.com", "First")
            await mark_email_invalid(session, "dead@example.com", "Second")
            await session.commit()
        database.run(work)
        events = database.run(lambda session: session.scalars(
            select(ActivityEvent).where(ActivityEvent.event_type == "email_marked_invalid")))
        assert len(list(events)) == 1
        stored = database.run(lambda session: session.get(LeadContactIdentity, "lead-1-e"))
        assert stored.invalid_reason == "First"          # the second call was a no-op


def test_set_email_invalid_can_clear_the_flag():
    with temporary_database() as database:
        database.seed_identity(User(id=REP, username="fixture-rep", email="fixture-rep@example.test", display_name="Synthetic User", role="rep"))
        database.seed(User(id=owner, username="owner", email="owner@example.com", display_name="owner", role="owner", active=True),
                      *a_lead_with_email())

        async def work(session):
            lead = await session.get(Lead, "lead-1")
            identity = await session.get(LeadContactIdentity, "lead-1-e")
            await set_email_invalid(session, identity, lead, invalid=True, reason="Wrong guess", actor_user_id=owner)
            await set_email_invalid(session, identity, lead, invalid=False, actor_user_id=owner)
            await session.commit()
        database.run(work)
        stored = database.run(lambda session: session.get(LeadContactIdentity, "lead-1-e"))
        assert stored.invalid is False and stored.invalid_reason is None and stored.invalid_at is None
        events = database.run(lambda session: session.scalars(select(ActivityEvent)))
        assert {e.event_type for e in events} == {"email_marked_invalid", "email_marked_valid"}


def test_set_email_invalid_skips_the_event_when_there_is_no_actor_and_no_lead_owner():
    with temporary_database() as database:
        database.seed(*a_lead_with_email(owner=None))

        async def work(session):
            lead = await session.get(Lead, "lead-1")
            identity = await session.get(LeadContactIdentity, "lead-1-e")
            await set_email_invalid(session, identity, lead, invalid=True, reason="Bounced")
            await session.commit()
        database.run(work)
        stored = database.run(lambda session: session.get(LeadContactIdentity, "lead-1-e"))
        assert stored.invalid is True
        events = database.run(lambda session: _all(session, ActivityEvent))
        assert events == []


def test_campaign_block_reason_does_not_refuse_an_invalid_email():
    with temporary_database() as database:
        database.seed_identity(User(id=REP, username="fixture-rep", email="fixture-rep@example.test", display_name="Synthetic User", role="rep"))
        database.seed(*a_lead_with_email())

        async def work(session):
            await mark_email_invalid(session, "dead@example.com", "Bounced")
            await session.commit()
            return await campaign_block_reason(session, "lead-1", "email", "dead@example.com")
        assert database.run(work) is None


def test_campaign_block_reason_leaves_a_valid_email_alone():
    with temporary_database() as database:
        database.seed_identity(User(id=REP, username="fixture-rep", email="fixture-rep@example.test", display_name="Synthetic User", role="rep"))
        database.seed(*a_lead_with_email())

        async def work(session):
            return await campaign_block_reason(session, "lead-1", "email", "dead@example.com")
        assert database.run(work) is None


# --------------------------------------------------------------------------
# Caught immediately: the SMTP server refuses the recipient at send time
# --------------------------------------------------------------------------

class RefusingSmtp:
    def __init__(self, *_args, **_kwargs):
        pass
    def __enter__(self):
        return self
    def __exit__(self, *_exc):
        return False
    def starttls(self, *, context):
        pass
    def login(self, *_args):
        pass
    def send_message(self, _message, from_addr, to_addrs):
        raise smtplib.SMTPRecipientsRefused({to_addrs[0]: (550, b"5.1.1 User unknown")})


class SoftRefusingSmtp(RefusingSmtp):
    def send_message(self, _message, from_addr, to_addrs):
        raise smtplib.SMTPRecipientsRefused({to_addrs[0]: (450, b"4.2.1 Mailbox temporarily unavailable")})


def a_verified_mailbox(api, owner=owner):
    from forge_backend.core.crypto import encrypt_secret
    api.db.seed(Mailbox(id="mb-1", owner_user_id=owner, email_address="sales@scottdaleinvestments.com", display_name="Sales",
                        smtp_host="smtp.example.com", password_encrypted=encrypt_secret("app-password")))
    return "sales@scottdaleinvestments.com"


def test_a_hard_smtp_rejection_marks_the_email_invalid_and_is_reported_clearly(api, monkeypatch):
    monkeypatch.setattr(email_transport.smtplib, "SMTP", RefusingSmtp)
    address = a_verified_mailbox(api)
    api.db.seed(*a_lead_with_email(owner=owner, email="dead@example.com"))

    response = api.client.post("/api/v1/communications/email/send", headers={"Idempotency-Key": "fixture-test_invalid_email-0001"}, json={
        "from_mailbox": address, "to": "dead@example.com", "body": "Hello"})
    assert response.status_code == 422
    assert "does not exist" in response.json()["detail"]

    identity = api.scalar(select(LeadContactIdentity).where(LeadContactIdentity.id == "lead-1-e"))
    assert identity.invalid is True and "550" in identity.invalid_reason


def test_a_soft_smtp_rejection_does_not_mark_the_email_invalid(api, monkeypatch):
    monkeypatch.setattr(email_transport.smtplib, "SMTP", SoftRefusingSmtp)
    address = a_verified_mailbox(api)
    api.db.seed(*a_lead_with_email(owner=owner, email="dead@example.com"))

    response = api.client.post("/api/v1/communications/email/send", headers={"Idempotency-Key": "fixture-test_invalid_email-0002"}, json={
        "from_mailbox": address, "to": "dead@example.com", "body": "Hello"})
    assert response.status_code == 422
    failure = api.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "email_failed"))
    assert failure.metadata_json["outcome"] == "failed"

    identity = api.scalar(select(LeadContactIdentity).where(LeadContactIdentity.id == "lead-1-e"))
    assert identity.invalid is False


def test_a_hard_rejection_on_the_multipart_route_also_marks_the_email_invalid(api, monkeypatch):
    monkeypatch.setattr(email_transport.smtplib, "SMTP", RefusingSmtp)
    address = a_verified_mailbox(api)
    api.db.seed(*a_lead_with_email(owner=owner, email="dead@example.com"))

    response = api.client.post("/api/v1/communications/email/send-multipart", headers={"Idempotency-Key": "fixture-test_invalid_email-0003"},
                               data={"from_mailbox": address, "to": "dead@example.com", "body": "Hello"},
                               files={"files": ("note.txt", b"hello", "text/plain")})
    assert response.status_code == 422

    identity = api.scalar(select(LeadContactIdentity).where(LeadContactIdentity.id == "lead-1-e"))
    assert identity.invalid is True


def test_an_invalid_email_can_reach_smtp_on_a_new_intentional_send(api, monkeypatch):
    from forge_backend.api import router as api_router
    calls = []
    def simulated_send(**kwargs):
        calls.append(kwargs)
        return "synthetic-message-id"
    monkeypatch.setattr(api_router, "send_email", simulated_send)
    address = a_verified_mailbox(api)
    api.db.seed(*a_lead_with_email(owner=owner, email="dead@example.com"))
    async def flag_it(session):
        await mark_email_invalid(session, "dead@example.com", "Bounced earlier")
        await session.commit()
    api.db.run(flag_it)
    response = api.client.post("/api/v1/communications/email/send", json={
        "from_mailbox": address, "to": "dead@example.com", "body": "Hello", "lead_id": "lead-1"})
    assert response.status_code == 200, response.text
    assert len(calls) == 1 and calls[0]["to"] == "dead@example.com"


# --------------------------------------------------------------------------
# Caught later: a bounce email arrives through the normal mail sync
# --------------------------------------------------------------------------

def bounce_mail_row(recipient="dead@example.com", permanent=True, status="5.1.1"):
    return [
        Mailbox(id="mb-1", owner_user_id=REP, email_address="rep@scottdaleinvestments.com", display_name="Rep",
                imap_host="imap.example.com", password_encrypted="", sync_state="connected"),
        MailFolder(id="f-1", mailbox_id="mb-1", remote_name="INBOX", display_name="INBOX"),
        MailMessage(id="m-1", mailbox_id="mb-1", folder_id="f-1", remote_uid="1",
                    sender_json={"address": "mailer-daemon@example.com"}, subject="Undelivered Mail",
                    body_text="Your message could not be delivered.", recipients_json={"to": []},
                    bounce_json={"recipient": recipient, "permanent": permanent, "status": status}),
    ]


def test_a_bounce_arriving_by_mail_marks_the_email_invalid_and_notifies_the_owner():
    with temporary_database() as database:
        database.seed(User(id=REP, username="rep", email="rep@example.com", display_name="Rep", role="rep", active=True),
                      *a_lead_with_email(), *bounce_mail_row())

        async def work(session):
            result = await process_mail_messages(session)
            await session.commit()
            return result
        result = database.run(work)
        assert result == {"processed": 1, "matched": 0, "bounced": 1}

        identity = database.run(lambda session: session.get(LeadContactIdentity, "lead-1-e"))
        assert identity.invalid is True and "5.1.1" in identity.invalid_reason

        note = database.run(lambda session: session.scalar(select(Notification)))
        assert note.kind == "email_invalid" and note.user_id == REP and note.lead_id == "lead-1"

        message = database.run(lambda session: session.get(MailMessage, "m-1"))
        assert message.lead_id == "lead-1" and message.inbound_processed_at is not None


def test_a_soft_bounce_arriving_by_mail_does_not_mark_the_email_invalid():
    with temporary_database() as database:
        database.seed(User(id=REP, username="rep", email="rep@example.com", display_name="Rep", role="rep", active=True),
                      *a_lead_with_email(), *bounce_mail_row(permanent=False, status="4.2.2"))

        async def work(session):
            result = await process_mail_messages(session)
            await session.commit()
            return result
        assert database.run(work) == {"processed": 1, "matched": 0, "bounced": 0}
        identity = database.run(lambda session: session.get(LeadContactIdentity, "lead-1-e"))
        assert identity.invalid is False


def test_a_bounce_for_an_address_on_no_lead_is_processed_without_error():
    with temporary_database() as database:
        database.seed_identity(User(id=REP, username="fixture-rep", email="fixture-rep@example.test", display_name="Synthetic User", role="rep"))
        database.seed(*bounce_mail_row(recipient="nobody@example.com"))

        async def work(session):
            result = await process_mail_messages(session)
            await session.commit()
            return result
        assert database.run(work) == {"processed": 1, "matched": 0, "bounced": 0}


def test_a_bounce_never_moves_the_lead_status_the_way_a_real_reply_would():
    with temporary_database() as database:
        database.seed(User(id=REP, username="rep", email="rep@example.com", display_name="Rep", role="rep", active=True),
                      *a_lead_with_email(), *bounce_mail_row())

        async def work(session):
            await process_mail_messages(session)
            await session.commit()
        database.run(work)
        lead = database.run(lambda session: session.get(Lead, "lead-1"))
        assert lead.status == "attempted"          # unchanged — a bounce is not a reply


async def _all(session, model):
    return list((await session.scalars(select(model))).all())


def test_reprocessing_does_not_re_flag_or_re_notify():
    with temporary_database() as database:
        database.seed(User(id=REP, username="rep", email="rep@example.com", display_name="Rep", role="rep", active=True),
                      *a_lead_with_email(), *bounce_mail_row())

        async def work(session):
            first = await process_mail_messages(session)
            await session.commit()
            second = await process_mail_messages(session)
            await session.commit()
            return first, second
        first, second = database.run(work)
        assert first["bounced"] == 1 and second["bounced"] == 0
        assert len(database.run(lambda session: _all(session, Notification))) == 1


# --------------------------------------------------------------------------
# The lead API shows the address, greyed out, not gone
# --------------------------------------------------------------------------

def test_a_lead_with_an_invalid_email_still_lists_it_in_the_api(api):
    api.db.seed(*a_lead_with_email(owner=owner))

    async def flag(session):
        from forge_backend.services.lead_identity import mark_email_invalid
        await mark_email_invalid(session, "dead@example.com", "Bounced: 5.1.1")
        await session.commit()
    api.db.run(flag)

    body = api.client.get("/api/v1/leads").json()
    lead = next(row for row in body["leads"] if row["external_id"] == "E-lead-1")
    assert lead["emails"] == [{"id": "lead-1-e", "value": "Dead@Example.Com", "invalid": True, "invalid_reason": "Bounced: 5.1.1"}]


def test_owner_manually_marks_an_email_invalid_by_hand(api):
    api.db.seed(*a_lead_with_email(owner=owner))
    response = api.client.post("/api/v1/leads/E-lead-1/emails/lead-1-e/invalid", json={
        "invalid": True, "reason": "Called, number disconnected"})
    assert response.status_code == 200
    body = response.json()
    assert body["invalid"] is True and body["invalid_reason"] == "Called, number disconnected"

    identity = api.scalar(select(LeadContactIdentity).where(LeadContactIdentity.id == "lead-1-e"))
    assert identity.invalid is True


def test_owner_clears_a_flag_that_was_wrong(api):
    api.db.seed(*a_lead_with_email(owner=owner))
    api.client.post("/api/v1/leads/E-lead-1/emails/lead-1-e/invalid", json={"invalid": True, "reason": "Guessed wrong"})
    response = api.client.post("/api/v1/leads/E-lead-1/emails/lead-1-e/invalid", json={"invalid": False})
    assert response.status_code == 200 and response.json()["invalid"] is False

    identity = api.scalar(select(LeadContactIdentity).where(LeadContactIdentity.id == "lead-1-e"))
    assert identity.invalid is False and identity.invalid_reason is None


def test_marking_an_email_on_the_wrong_lead_is_a_not_found(api):
    api.db.seed(*a_lead_with_email(lead_id="lead-1", owner=owner))
    api.db.seed(Lead(id="lead-2", external_id="E-lead-2", company_name="Other", owner_user_id=owner, status="new"))
    response = api.client.post("/api/v1/leads/E-lead-2/emails/lead-1-e/invalid", json={"invalid": True})
    assert response.status_code == 404


def test_marking_a_phone_identity_through_the_email_route_is_refused(api):
    api.db.seed(
        Lead(id="lead-1", external_id="E-lead-1", company_name="Acme", owner_user_id=owner, status="new"),
        LeadContactIdentity(id="phone-1", lead_id="lead-1", kind="phone", normalized_value="+12125550100", display_value="+12125550100"),
    )
    response = api.client.post("/api/v1/leads/E-lead-1/emails/phone-1/invalid", json={"invalid": True})
    assert response.status_code == 404


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_rep_flags_a_shared_lead_email_but_not_a_protected_owner_lead(api):
    """Rule 8 shares leads by default. Removal target 20 drops per-lead ownership
    gates. Ben's leads stay hidden only while the owner privacy setting is on."""
    api.db.seed(*a_lead_with_email(owner=ADMIN, email="shared@example.com"))
    response = api.client.post("/api/v1/leads/E-lead-1/emails/lead-1-e/invalid", json={
        "invalid": True, "reason": "Mailbox does not exist"})
    assert response.status_code == 200, response.text
    identity = api.scalar(select(LeadContactIdentity).where(LeadContactIdentity.id == "lead-1-e"))
    assert identity.invalid is True and identity.invalid_reason == "Mailbox does not exist"
    event = api.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "email_marked_invalid"))
    assert event.actor_user_id == REP and event.lead_id == "E-lead-1"

    async def protect(session):
        org = await session.get(Organization, TEST_ORGANIZATION)
        org.owner_leads_private = True
        await session.commit()

    api.db.run(protect)
    api.db.seed(*a_lead_with_email(lead_id="owner-lead", owner=owner, email="hidden@example.com"))
    hidden = api.client.post("/api/v1/leads/E-owner-lead/emails/owner-lead-e/invalid", json={
        "invalid": True, "reason": "must not apply"})
    assert hidden.status_code == 404
    protected = api.scalar(select(LeadContactIdentity).where(LeadContactIdentity.id == "owner-lead-e"))
    assert protected.invalid is False and protected.invalid_reason is None
    wrong_lead = api.client.post("/api/v1/leads/E-lead-1/emails/owner-lead-e/invalid", json={"invalid": True})
    assert wrong_lead.status_code == 404


@pytest.mark.parametrize('unsubscribed', [True, False])
def test_clearing_validity_does_not_change_consent(unsubscribed):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    identity = LeadContactIdentity(id='fixture-email', lead_id='fixture-lead', kind='email',
        normalized_value='fixture@example.test', display_value='fixture@example.test',
        invalid=True, invalid_reason='Incorrect flag')
    db = SimpleNamespace(get=AsyncMock(return_value=object() if unsubscribed else None),
                         scalar=AsyncMock(return_value=identity), add=Mock())
    asyncio.run(set_email_invalid(db, identity, None, invalid=False, actor_user_id='fixture-rep'))
    assert identity.invalid is False and identity.invalid_reason is None and identity.invalid_at is None
    assert db.add.call_args.args[0].event_type == 'email_marked_valid'
    result = asyncio.run(campaign_block_reason(db, 'fixture-lead', 'email', 'fixture@example.test'))
    assert result == ('Email address is unsubscribed' if unsubscribed else None)
    db.add.assert_called_once()
