"""Provider-only private schedule ledger: 100+ groups, compaction, recovery."""
from contextlib import contextmanager
from email import policy
from email.parser import BytesParser
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from forge_backend.services import private_schedule_store as store


class FakeIMAP:
    def __init__(self):
        self.messages = {}
        self.next_uid = 1
        self.selected = False
        self.readonly = True
        self.fail_append = False
        self.crash_after_append = False

    def select(self, folder, readonly=True):
        self.selected = True
        self.readonly = readonly
        return "OK", [str(len(self.messages)).encode()]

    def list(self, *args):
        return "OK", [b'(\\HasNoChildren) "/" Aurora-Private-Schedules'] if self.messages else []

    def create(self, folder):
        return "OK", [b""]

    def uid(self, command, *args):
        command = command.upper()
        if command == "SEARCH":
            job_id = None
            tokens = [item for item in args if item is not None]
            if "X-Aurora-Schedule-Id" in tokens:
                job_id = tokens[tokens.index("X-Aurora-Schedule-Id") + 1]
            uids = []
            for uid, raw in self.messages.items():
                msg = BytesParser(policy=policy.default).parsebytes(raw)
                if job_id and str(msg.get("X-Aurora-Schedule-Id")) != job_id:
                    continue
                uids.append(str(uid).encode())
            return "OK", [b" ".join(uids)]
        if command == "FETCH":
            uid = int(args[0])
            raw = self.messages.get(uid)
            if raw is None:
                return "OK", [None]
            return "OK", [(b"1 (BODY[] {%d}" % len(raw), raw)]
        if command == "STORE":
            uid = int(args[0])
            if b"Deleted" in str(args).encode() or "Deleted" in str(args):
                self.messages.pop(uid, None)
            return "OK", [b""]
        raise AssertionError(command)

    def append(self, folder, flags, date, encoded):
        if self.fail_append:
            return "NO", [b""]
        uid = self.next_uid
        self.next_uid += 1
        self.messages[uid] = encoded
        if self.crash_after_append:
            raise OSError("simulated crash after append")
        return "OK", [b"APPENDUID 1 %d" % uid]

    def expunge(self):
        return "OK", [b""]

    def logout(self):
        return "OK", [b""]


def _mailbox():
    return SimpleNamespace(
        id="synthetic-mailbox", owner_user_id="synthetic-owner",
        email_address="synthetic@example.test", imap_host="imap.example.test",
        imap_port=993, login_username="synthetic@example.test",
    )


def _payload(count, state="scheduled", status="pending"):
    return {
        "state": state,
        "groups": [
            {"status": status, "lead_id": f"lead-{i}", "addresses": [f"test{i}@example.test"]}
            for i in range(count)
        ],
    }


@pytest.fixture
def provider(monkeypatch):
    fake = FakeIMAP()

    @contextmanager
    def connect(*args):
        try:
            yield fake
        except (OSError, ValueError):
            raise HTTPException(502, "Private schedule provider operation could not be confirmed") from None

    monkeypatch.setattr(store, "_provider", connect)
    return fake


@pytest.mark.parametrize("count", [99, 100, 150])
def test_empty_provider_accepts_large_private_campaign_audience(provider, count):
    result = store._put(_mailbox(), "synthetic", "synthetic-tenant", str(uuid4()), _payload(count), None)
    assert result["revision"] == 1
    assert len(result["payload"]["groups"]) == count
    assert len(provider.messages) == 1


def test_accumulated_completed_jobs_do_not_block_new_campaigns(provider):
    mailbox = _mailbox()
    for index in range(80):
        job_id = str(uuid4())
        created = store._put(mailbox, "synthetic", "synthetic-tenant", job_id, _payload(3), None)
        claimed = store._put(mailbox, "synthetic", "synthetic-tenant", job_id, _payload(3, status="attempted"), created["revision"])
        store._put(mailbox, "synthetic", "synthetic-tenant", job_id, _payload(3, state="complete", status="accepted"), claimed["revision"])
    fresh = store._put(mailbox, "synthetic", "synthetic-tenant", str(uuid4()), _payload(100), None)
    assert fresh["revision"] == 1
    listed = store._read(mailbox, "synthetic", "synthetic-tenant")
    assert any(len(row["payload"]["groups"]) == 100 for row in listed)


def test_revision_conflict_and_unknown_outcome_are_preserved(provider):
    mailbox = _mailbox()
    job_id = str(uuid4())
    created = store._put(mailbox, "synthetic", "synthetic-tenant", job_id, _payload(2), None)
    claimed = store._put(mailbox, "synthetic", "synthetic-tenant", job_id, _payload(2, status="attempted"), created["revision"])
    with pytest.raises(HTTPException) as conflict:
        store._put(mailbox, "synthetic", "synthetic-tenant", job_id, _payload(2, status="accepted"), created["revision"])
    assert conflict.value.status_code == 409
    current = store._read(mailbox, "synthetic", "synthetic-tenant", job_id)
    assert current["revision"] == claimed["revision"]
    assert all(group["status"] == "attempted" for group in current["payload"]["groups"])


def test_crash_after_append_keeps_latest_signed_revision(provider):
    mailbox = _mailbox()
    job_id = str(uuid4())
    created = store._put(mailbox, "synthetic", "synthetic-tenant", job_id, _payload(2), None)
    provider.crash_after_append = True
    with pytest.raises(HTTPException) as crashed:
        store._put(mailbox, "synthetic", "synthetic-tenant", job_id, _payload(2, status="attempted"), created["revision"])
    assert crashed.value.status_code == 502
    provider.crash_after_append = False
    current = store._read(mailbox, "synthetic", "synthetic-tenant", job_id)
    assert current["revision"] == 2
    assert all(group["status"] == "attempted" for group in current["payload"]["groups"])


def test_pause_resume_stop_revisions_remain_readable(provider):
    mailbox = _mailbox()
    job_id = str(uuid4())
    created = store._put(mailbox, "synthetic", "synthetic-tenant", job_id, _payload(4), None)
    paused = store._put(mailbox, "synthetic", "synthetic-tenant", job_id, _payload(4, state="paused"), created["revision"])
    resumed = store._put(mailbox, "synthetic", "synthetic-tenant", job_id, _payload(4), paused["revision"])
    stopped = store._put(mailbox, "synthetic", "synthetic-tenant", job_id, _payload(4, state="cancelled", status="cancelled"), resumed["revision"])
    current = store._read(mailbox, "synthetic", "synthetic-tenant", job_id)
    assert current["revision"] == stopped["revision"]
    assert current["payload"]["state"] == "cancelled"
