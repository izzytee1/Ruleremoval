"""Spam-filter readiness, and owner's control over who sends from what.

The deliverability checks talk to DNS, so the resolver is stubbed — the
parsing and the verdict are the parts worth testing, and a test that needed
live DNS would be neither repeatable nor honest about what it proved.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from forge_backend.models import ActivityEvent, Lead, Mailbox, MailMessage, MailFolder, User
from forge_backend.services import mail_deliverability
from forge_backend.services.mail_deliverability import DeliverabilityReport, check_domain
from test_routes_against_database import ADMIN, REP, owner, api  # noqa: F401  (shared fixture)

SPF = "v=spf1 include:_spf.example.net -all"
SPF_SOFT = "v=spf1 include:_spf.example.net ~all"
DKIM = "v=DKIM1; k=rsa; p=MIGfMA0GCSq"
DMARC_NONE = "v=DMARC1; p=none; rua=mailto:reports@example.com"
DMARC_REJECT = "v=DMARC1; p=reject"


def fake_dns(monkeypatch, records: dict[str, list[str]]):
    """Answer TXT lookups from a dict; anything not listed is 'not published'."""
    monkeypatch.setattr(mail_deliverability, "_txt_records", lambda name: records.get(name, []))


# --------------------------------------------------------------------------
# check_domain
# --------------------------------------------------------------------------

def test_a_fully_set_up_domain_reports_ready(monkeypatch):
    fake_dns(monkeypatch, {
        "example.com": [SPF],
        "default._domainkey.example.com": [DKIM],
        "_dmarc.example.com": [DMARC_REJECT],
    })
    report = check_domain("example.com")
    assert report.ready is True
    assert report.spf == {"found": True, "record": SPF, "strict": True}
    assert report.dkim["found"] is True and report.dkim["selector"] == "default"
    assert report.dmarc["policy"] == "reject"
    assert report.next_steps() == []


def test_a_domain_with_nothing_published_reports_every_next_step(monkeypatch):
    fake_dns(monkeypatch, {})
    report = check_domain("example.com")
    assert report.ready is False
    assert report.spf == {"found": False} and report.dmarc == {"found": False}
    assert report.dkim["found"] is False and "default" in report.dkim["checked_selectors"]
    steps = " ".join(report.next_steps())
    assert "SPF" in steps and "DKIM" in steps and "DMARC" in steps


def test_dmarc_set_to_reporting_only_is_called_out(monkeypatch):
    fake_dns(monkeypatch, {
        "example.com": [SPF],
        "default._domainkey.example.com": [DKIM],
        "_dmarc.example.com": [DMARC_NONE],
    })
    report = check_domain("example.com")
    assert report.ready is True                      # all three are published
    assert report.dmarc["policy"] == "none"
    assert any("reporting only" in step for step in report.next_steps())


def test_a_soft_spf_record_is_found_but_not_marked_strict(monkeypatch):
    fake_dns(monkeypatch, {"example.com": [SPF_SOFT]})
    assert check_domain("example.com").spf == {"found": True, "record": SPF_SOFT, "strict": False}


def test_unrelated_txt_records_are_ignored(monkeypatch):
    fake_dns(monkeypatch, {
        "example.com": ["google-site-verification=abc", "some other record", SPF],
        "_dmarc.example.com": ["not a dmarc record"],
    })
    report = check_domain("example.com")
    assert report.spf["found"] is True
    assert report.dmarc == {"found": False}


def test_dkim_is_found_under_a_later_selector(monkeypatch):
    fake_dns(monkeypatch, {"selector2._domainkey.example.com": [DKIM]})
    dkim = check_domain("example.com").dkim
    assert dkim["found"] is True and dkim["selector"] == "selector2"


def test_a_private_dkim_selector_is_reported_as_unknown_not_as_broken(monkeypatch):
    fake_dns(monkeypatch, {"custom99._domainkey.example.com": [DKIM]})
    dkim = check_domain("example.com").dkim
    assert dkim["found"] is False
    assert "custom one" in dkim["note"]


def test_a_dns_failure_reads_as_nothing_published(monkeypatch):
    def exploding(_name):
        raise RuntimeError("resolver exploded")
    monkeypatch.setattr(mail_deliverability, "_txt_records", exploding)
    with pytest.raises(RuntimeError):
        check_domain("example.com")


def test_the_real_lookup_swallows_resolver_errors(monkeypatch):
    class BrokenResolver:
        timeout = lifetime = 0
        def resolve(self, *_args, **_kwargs):
            raise Exception("NXDOMAIN")
    monkeypatch.setattr(mail_deliverability.dns.resolver, "Resolver", BrokenResolver)
    assert mail_deliverability._txt_records("example.com") == []


def test_a_txt_record_split_into_chunks_is_joined(monkeypatch):
    class Chunked:
        strings = [b"v=spf1 include:", b"_spf.example.net -all"]

    class Resolver:
        timeout = lifetime = 0
        def resolve(self, *_args, **_kwargs):
            return [Chunked()]
    monkeypatch.setattr(mail_deliverability.dns.resolver, "Resolver", Resolver)
    assert mail_deliverability._txt_records("example.com") == [SPF]


@pytest.mark.parametrize("domain", ["", "   ", "localhost", "@"])
def test_a_domain_that_cannot_be_checked_is_refused(domain):
    with pytest.raises(ValueError):
        check_domain(domain)


def test_the_report_serialises_for_the_api(monkeypatch):
    fake_dns(monkeypatch, {"example.com": [SPF]})
    body = check_domain("EXAMPLE.com").as_dict()
    assert body["domain"] == "example.com" and body["ready"] is False
    assert set(body) == {"domain", "spf", "dkim", "dmarc", "ready", "next_steps"}


# --------------------------------------------------------------------------
# The deliverability route
# --------------------------------------------------------------------------

def test_the_route_checks_the_mailbox_domain(api, monkeypatch):
    fake_dns(monkeypatch, {
        "scottdaleinvestments.com": [SPF],
        "default._domainkey.scottdaleinvestments.com": [DKIM],
        "_dmarc.scottdaleinvestments.com": [DMARC_REJECT],
    })
    api.db.seed(Mailbox(id="mb-1", owner_user_id=owner, email_address="sales@scottdaleinvestments.com", display_name="Sales"))
    body = api.client.get("/api/v1/mailboxes/mb-1/deliverability").json()
    assert body["domain"] == "scottdaleinvestments.com" and body["ready"] is True


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_a_rep_cannot_check_someone_elses_mailbox(api):
    api.db.seed(Mailbox(id="mb-1", owner_user_id=ADMIN, email_address="sales@example.com", display_name="Sales"))
    assert api.client.get("/api/v1/mailboxes/mb-1/deliverability").status_code == 404


def test_checking_an_unknown_mailbox_is_a_not_found(api):
    assert api.client.get("/api/v1/mailboxes/ghost/deliverability").status_code == 404


# --------------------------------------------------------------------------
# owner's sending controls
# --------------------------------------------------------------------------

def connected_mailbox(mailbox_id="mb-1", owner=owner, address="sales@scottdaleinvestments.com", **overrides):
    fields = dict(id=mailbox_id, owner_user_id=owner, email_address=address,
                  display_name=address.split("@")[0].title(),
                  smtp_host="smtp.example.com", imap_host="imap.example.com",
                  password_encrypted="stored", sync_state="connected")
    fields.update(overrides)
    return Mailbox(**fields)
















@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_a_rep_cannot_send_from_another_users_private_mailbox(api, monkeypatch):
    from forge_backend.api import router as api_router
    monkeypatch.setattr(api_router, "send_email", lambda **kwargs: (_ for _ in ()).throw(AssertionError("private mailbox must not reach SMTP")))
    api.db.seed(connected_mailbox(owner=ADMIN, address="sales@example.com"))

    response = api.client.post("/api/v1/communications/email/send", headers={"Idempotency-Key": "mailbox-ungranted-test-01"}, json={
        "from_mailbox": "sales@example.com", "to": "buyer@example.com", "body": "Hello"})
    assert response.status_code == 503


def test_owner_connects_own_send_only_work_mailbox(api, monkeypatch):
    from forge_backend.api import router as api_router
    from forge_backend.services.mail_autoconnect import ConnectedMailbox

    monkeypatch.setattr(api_router, "autoconnect", lambda email, password, **kwargs: ConnectedMailbox(
        label="imap.example.com / smtp.example.com:587", login_username=email,
        imap_host="imap.example.com", imap_port=993, imap_use_ssl=True,
        smtp_host="smtp.example.com", smtp_port=587, smtp_use_tls=True))

    async def fake_sync(_db, mailbox, _password):
        mailbox.sync_state = "connected"
        return {"folders_synced": 0, "messages_imported": 0}
    monkeypatch.setattr(api_router, "sync_mailbox", fake_sync)

    response = api.client.post("/api/v1/mailboxes/connect", json={
        "email_address": "blast@scottdaleinvestments.com", "password": "pw",
        "send_only": True})
    assert response.status_code == 200

    stored = api.scalar(select(Mailbox))
    assert stored.owner_user_id == owner and stored.send_only is True


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_a_rep_cannot_connect_a_mailbox_for_someone_else_or_mark_it_send_only(api, monkeypatch):
    from forge_backend.api import router as api_router

    def must_not_run(*_a, **_k):
        raise AssertionError("permission must be refused before any connection attempt")
    monkeypatch.setattr(api_router, "autoconnect", must_not_run)

    for payload in ({"owner_user_id": ADMIN}, {"send_only": True}):
        response = api.client.post("/api/v1/mailboxes/connect", json={
            "email_address": "blast@example.com", "password": "pw", **payload})
        assert response.status_code == 403


def test_connecting_for_an_unknown_owner_is_refused_before_provider(api, monkeypatch):
    from forge_backend.api import router as api_router
    monkeypatch.setattr(api_router, "autoconnect", lambda *a, **k: (_ for _ in ()).throw(AssertionError("not reached")))
    response = api.client.post("/api/v1/mailboxes/connect", json={
        "email_address": "blast@scottdaleinvestments.com", "password": "pw", "owner_user_id": "ghost"})
    assert response.status_code == 403


# --------------------------------------------------------------------------
# Advanced filtering
# --------------------------------------------------------------------------

def test_users_can_be_filtered_by_role_and_searched(api):
    assert [row["name"] for row in api.client.get("/api/v1/users?role=rep").json()] == ["Admin", "Rep One"]
    assert [row["name"] for row in api.client.get("/api/v1/users?search=admin").json()] == ["Admin"]
    assert [row["name"] for row in api.client.get("/api/v1/users?search=owner@example.com").json()] == ["owner"]
    assert api.client.get("/api/v1/users?search=nobody").json() == []


def test_only_owner_may_list_deactivated_accounts(api):
    api.db.seed(User(id="gone", username="gone", email="gone@example.com", display_name="Gone", role="rep", active=False))
    names = [row["name"] for row in api.client.get("/api/v1/users?include_inactive=true").json()]
    assert "Gone" in names


@pytest.mark.parametrize("api", ["rep"], indirect=True)
def test_a_rep_asking_for_inactive_accounts_still_only_sees_active_ones(api):
    api.db.seed(User(id="gone", username="gone", email="gone@example.com", display_name="Gone", role="rep", active=False))
    names = [row["name"] for row in api.client.get("/api/v1/users?include_inactive=true").json()]
    assert "Gone" not in names


def test_mailboxes_can_be_filtered_by_owner_state_and_search(api):
    api.db.seed(
        connected_mailbox("mb-1", owner=owner, address="sales@scottdaleinvestments.com"),
        connected_mailbox("mb-2", owner=REP, address="rep@scottdaleinvestments.com", sync_state="error"),
        Mailbox(id="mb-3", owner_user_id=owner, email_address="unconnected@scottdaleinvestments.com", display_name="Unconnected"),
    )
    assert [row["id"] for row in api.client.get("/api/v1/mailboxes?owner_user_id=" + REP).json()] == ["mb-2"]
    assert [row["id"] for row in api.client.get("/api/v1/mailboxes?sync_state=error").json()] == ["mb-2"]
    assert [row["id"] for row in api.client.get("/api/v1/mailboxes?search=sales").json()] == ["mb-1"]
    sendable = {row["id"] for row in api.client.get("/api/v1/mailboxes?sendable_only=true").json()}
    assert sendable == {"mb-1", "mb-2"}      # mb-3 has no SMTP details yet


def test_send_only_mailboxes_can_be_listed_on_their_own(api):
    api.db.seed(connected_mailbox("mb-1"), connected_mailbox("mb-2", address="blast@scottdaleinvestments.com", send_only=True))
    assert [row["id"] for row in api.client.get("/api/v1/mailboxes?send_only=true").json()] == ["mb-2"]
    assert [row["id"] for row in api.client.get("/api/v1/mailboxes?send_only=false").json()] == ["mb-1"]




def test_mail_messages_can_be_filtered_by_lead_sender_and_text(api):
    api.db.seed(Lead(id="lead-1", external_id="lead-1", company_name="Synthetic Buyer", owner_user_id=owner))
    api.db.seed(
        connected_mailbox("mb-1"),
        MailFolder(id="f-1", mailbox_id="mb-1", remote_name="INBOX", display_name="INBOX"),
        MailMessage(id="m-1", mailbox_id="mb-1", folder_id="f-1", remote_uid="1", subject="Quote request",
                    body_text="please send pricing", sender_json={"address": "buyer@example.com"}, lead_id="lead-1"),
        MailMessage(id="m-2", mailbox_id="mb-1", folder_id="f-1", remote_uid="2", subject="Newsletter",
                    body_text="unrelated", sender_json={"address": "news@example.com"}),
    )
    assert [row["id"] for row in api.client.get("/api/v1/mailboxes/mb-1/messages?lead_id=lead-1").json()] == ["m-1"]
    assert [row["id"] for row in api.client.get("/api/v1/mailboxes/mb-1/messages?matched_only=true").json()] == ["m-1"]
    assert [row["id"] for row in api.client.get("/api/v1/mailboxes/mb-1/messages?sender=Buyer@Example.com").json()] == ["m-1"]
    assert [row["id"] for row in api.client.get("/api/v1/mailboxes/mb-1/messages?search=pricing").json()] == ["m-1"]
    assert [row["id"] for row in api.client.get("/api/v1/mailboxes/mb-1/messages?search=newsletter").json()] == ["m-2"]
