"""Store private schedule revisions in an authenticated provider IMAP folder.

The caller serializes mutations using the CRM mailbox row lock. Never dispatch
after a failed/uncertain append. This module does not send or log messages.

The provider folder is an append-only revision ledger. Superseded revisions are
compacted after a confirmed write so completed jobs cannot permanently exhaust
the folder. Latest revisions, integrity signatures, and unknown-outcome
(attempted/uncertain) payloads are retained. Per-record size and a high folder
safety ceiling remain; they are resource bounds, not a campaign audience cap.
"""
from contextlib import contextmanager
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
import hmac
import imaplib
import json
import ssl
from uuid import UUID

from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool

from forge_backend.core.config import settings
from forge_backend.core.crypto import decrypt_secret
from forge_backend.services.mail_fetch import CONNECT_TIMEOUT_SECONDS, PRIVATE_SCHEDULE_FOLDER
from forge_backend.services.mailbox_access import is_company_mailbox

_MAX_BYTES = 192 * 1024
_READ_PAGE = 50
# Pathological-folder bound after compaction. Not a campaign group ceiling.
_MAX_FOLDER_RECORDS = 5000
_COMPACT_WHEN_COUNT_EXCEEDS = 40


def _check(mailbox, user):
    if (not getattr(user, "_forge_organization_id", None) or not user.active
            or getattr(user, "_forge_work_actor_id", None) or is_company_mailbox(mailbox.email_address)
            or mailbox.owner_user_id != user.id):
        raise HTTPException(404, "Private mailbox not found")
    if not mailbox.enabled or mailbox.send_only or not mailbox.imap_host or not mailbox.imap_use_ssl:
        raise HTTPException(409, "Secure private provider storage is unavailable")
    password = decrypt_secret(mailbox.password_encrypted)
    if not password:
        raise HTTPException(409, "Private provider credentials are unavailable")
    return password


def _signature(mailbox, tenant, raw):
    context = json.dumps([str(tenant), str(mailbox.id), str(mailbox.owner_user_id),
                          mailbox.email_address.casefold(), mailbox.imap_host.casefold(),
                          mailbox.login_username or mailbox.email_address],
                         separators=(",", ":")).encode()
    return hmac.digest(settings.secret_key.encode(), b"private-schedule-v1\0" + context + b"\0" + raw, "sha256").hex()


@contextmanager
def _provider(mailbox, password):
    client = None
    try:
        client = imaplib.IMAP4_SSL(mailbox.imap_host, mailbox.imap_port,
                                  ssl_context=ssl.create_default_context(), timeout=CONNECT_TIMEOUT_SECONDS)
        client.login(mailbox.login_username or mailbox.email_address, password)
        yield client
    except (OSError, imaplib.IMAP4.error, ValueError):
        raise HTTPException(502, "Private schedule provider operation could not be confirmed") from None
    finally:
        if client is not None:
            try:
                client.logout()
            except (OSError, imaplib.IMAP4.error):
                pass


def _folder_count(selected):
    if (not selected or not isinstance(selected[0], bytes) or not selected[0].isdigit()):
        raise HTTPException(409, "Private provider schedule folder needs maintenance")
    count = int(selected[0])
    if count > _MAX_FOLDER_RECORDS:
        raise HTTPException(409, "Private provider schedule folder needs maintenance")
    return count


def _parse_record(mailbox, tenant, uid, blob):
    if len(blob) > _MAX_BYTES:
        raise HTTPException(409, "Private provider record exceeds safe read size")
    msg = BytesParser(policy=policy.default).parsebytes(blob)
    raw = msg.get_payload(decode=True)
    signature = str(msg.get('X-Aurora-Schedule-Signature', '')).strip()
    if not isinstance(raw, bytes) or not hmac.compare_digest(
            signature.encode(), _signature(mailbox, tenant, raw).encode()):
        raise HTTPException(409, "Private provider record failed integrity validation")
    try:
        row = json.loads(raw)
        if (not isinstance(row, dict) or str(UUID(row['id'])) != row['id']
                or row['id'] != str(msg.get('X-Aurora-Schedule-Id'))
                or type(row['revision']) is not int or row['revision'] < 1
                or not isinstance(row['payload'], dict)):
            raise ValueError()
    except (KeyError, TypeError, ValueError, AttributeError):
        raise HTTPException(409, "Private provider record has an invalid format") from None
    row = dict(row)
    row["_uid"] = uid
    return row


def _fetch_uid(client, mailbox, tenant, uid):
    status, data = client.uid('FETCH', uid, f'(BODY.PEEK[]<0.{_MAX_BYTES + 1}>)')
    blobs = [x[1] for x in data or [] if isinstance(x, tuple) and isinstance(x[1], bytes)]
    if status != 'OK' or len(blobs) != 1:
        raise HTTPException(502, "Private provider record could not be read")
    return _parse_record(mailbox, tenant, uid, blobs[0])


def _records(client, mailbox, tenant, job_id=None, *, create=False):
    status, selected = client.select(PRIVATE_SCHEDULE_FOLDER, readonly=True)
    if status != "OK":
        if not create:
            status, data = client.list('""', PRIVATE_SCHEDULE_FOLDER)
            if status == "OK" and not any(data or []):
                return [], 0
            raise HTTPException(502, "Private schedule folder could not be read")
        client.create(PRIVATE_SCHEDULE_FOLDER)
        status, selected = client.select(PRIVATE_SCHEDULE_FOLDER, readonly=True)
        if status != "OK":
            raise HTTPException(502, "Private schedule folder could not be opened")
    folder_count = _folder_count(selected)
    criteria = ['HEADER', 'X-Aurora-Schedule', 'v1']
    if job_id is not None:
        criteria += ['HEADER', 'X-Aurora-Schedule-Id', job_id]
    status, data = client.uid('SEARCH', None, *criteria)
    if status != 'OK':
        raise HTTPException(502, "Private provider search failed")
    uids = b' '.join(x for x in data or [] if isinstance(x, bytes)).split()
    if len(uids) > _MAX_FOLDER_RECORDS:
        raise HTTPException(409, "Private provider schedule folder needs maintenance")
    rows = []
    for index in range(0, len(uids), _READ_PAGE):
        for uid in uids[index:index + _READ_PAGE]:
            rows.append(_fetch_uid(client, mailbox, tenant, uid))
    return rows, folder_count


def _public_row(row):
    return {key: value for key, value in row.items() if key != "_uid"}


def _latest(rows):
    result = {}
    seen = set()
    for row in rows:
        key = row['id'], row['revision']
        if key in seen:
            raise HTTPException(409, "Conflicting private provider revisions; no dispatch")
        seen.add(key)
        if row['id'] not in result or result[row['id']]['revision'] < row['revision']:
            result[row['id']] = row
    return result


def _read(mailbox, password, tenant, job_id=None):
    with _provider(mailbox, password) as client:
        records, folder_count = _records(client, mailbox, tenant, job_id)
        if folder_count > _COMPACT_WHEN_COUNT_EXCEEDS:
            _compact_superseded(client, mailbox, tenant)
            records, _ = _records(client, mailbox, tenant, job_id)
        rows = _latest(records)
    cleaned = {key: _public_row(row) for key, row in rows.items()}
    return list(cleaned.values()) if job_id is None else cleaned.get(job_id)


def _required_remaining_records(payload):
    """Leave room for the next claim/result of active work and for stopping it.

    Reservation is per active job, not per pending group. Group count is not a
    sending quota; each group still writes its own claim and outcome revisions,
    which compaction later reduces to the latest signed record.
    """
    if payload["state"] not in {"scheduled", "paused"}:
        return 0
    pending = any(group.get("status") == "pending" for group in payload.get("groups") or [])
    attempted = any(group.get("status") == "attempted" for group in payload.get("groups") or [])
    return 1 + (2 if pending or attempted else 0)


def _compact_superseded(client, mailbox, tenant):
    """Drop superseded signed revisions. Never delete the latest revision of a job.

    Compaction is best-effort after a confirmed write or a large read. A crash
    leaves extra revisions; readers still select the highest revision and refuse
    conflicting duplicates. Unknown-outcome payloads live on the latest revision.
    """
    try:
        status, selected = client.select(PRIVATE_SCHEDULE_FOLDER, readonly=False)
        if status != "OK":
            return
        _folder_count(selected)
        status, data = client.uid('SEARCH', None, 'HEADER', 'X-Aurora-Schedule', 'v1')
        if status != 'OK':
            return
        uids = b' '.join(x for x in data or [] if isinstance(x, bytes)).split()
        rows = [_fetch_uid(client, mailbox, tenant, uid) for uid in uids]
        latest = _latest(rows)
        keep = {row["_uid"] for row in latest.values()}
        deleted = False
        for row in rows:
            if row["_uid"] in keep:
                continue
            store_status, _ = client.uid('STORE', row["_uid"], '+FLAGS', r'(\Deleted)')
            if store_status == 'OK':
                deleted = True
        if deleted:
            client.expunge()
    except HTTPException:
        raise
    except (OSError, imaplib.IMAP4.error, ValueError, TypeError):
        return


def _encode_record(mailbox, tenant, row):
    raw = json.dumps(_public_row(row), separators=(',', ':'), allow_nan=False).encode()
    msg = EmailMessage(policy=policy.SMTP)
    msg['Subject'] = "Aurora private schedule record"
    msg['X-Aurora-Schedule'] = 'v1'
    msg['X-Aurora-Schedule-Id'] = row['id']
    msg['X-Aurora-Schedule-Signature'] = _signature(mailbox, tenant, raw)
    msg.set_content(raw, maintype='application', subtype='json', cte='base64')
    encoded = msg.as_bytes()
    if len(encoded) > _MAX_BYTES:
        raise HTTPException(422, "Private schedule is too large for provider storage")
    return encoded


def _put(mailbox, password, tenant, job_id, payload, expected_revision):
    with _provider(mailbox, password) as client:
        rows, folder_count = _records(client, mailbox, tenant, create=True)
        if folder_count > _COMPACT_WHEN_COUNT_EXCEEDS:
            _compact_superseded(client, mailbox, tenant)
            rows, folder_count = _records(client, mailbox, tenant, create=True)
        latest = _latest(rows)
        current = latest.get(job_id)
        if (current['revision'] if current else None) != expected_revision:
            raise HTTPException(409, "Private schedule changed; reload before proceeding")
        if folder_count >= _MAX_FOLDER_RECORDS:
            raise HTTPException(409, "Private provider schedule folder needs maintenance")
        old_payload = current["payload"] if current else None
        operating_states = {"scheduled", "paused"}
        transition_between_operating_states = (old_payload is not None
            and old_payload["state"] in operating_states and payload["state"] in operating_states
            and old_payload["state"] != payload["state"])
        if current is None or transition_between_operating_states:
            required = 1 + _required_remaining_records(payload)
            required += sum(_required_remaining_records(row["payload"])
                            for key, row in latest.items() if key != job_id)
            if folder_count + required > _MAX_FOLDER_RECORDS:
                raise HTTPException(409, "Private provider folder is too full to schedule or resume safely")
        claiming = old_payload is not None and (
            sum(group["status"] == "attempted" for group in payload["groups"])
            > sum(group["status"] == "attempted" for group in old_payload["groups"])
        )
        if claiming and folder_count + 2 > _MAX_FOLDER_RECORDS:
            raise HTTPException(409, "Private provider folder has no room to safely record a send outcome")
        row = {'id': job_id, 'revision': (expected_revision or 0) + 1, 'payload': payload}
        encoded = _encode_record(mailbox, tenant, row)
        status, _ = client.append(PRIVATE_SCHEDULE_FOLDER, r'(\Seen)', None, encoded)
        if status != 'OK':
            raise HTTPException(502, "Private provider write could not be confirmed")
        try:
            _compact_superseded(client, mailbox, tenant)
        except HTTPException:
            # The new revision is already confirmed. Extra historical records
            # remain readable; dispatch still uses the latest signed revision.
            pass
        return _public_row(row)


def _id(value):
    try:
        return str(UUID(str(value)))
    except ValueError:
        raise HTTPException(422, "Invalid private schedule identifier") from None


async def list_private_schedules(mailbox, user):
    return await run_in_threadpool(_read, mailbox, _check(mailbox, user), user._forge_organization_id)


async def get_private_schedule(mailbox, user, job_id):
    return await run_in_threadpool(_read, mailbox, _check(mailbox, user), user._forge_organization_id, _id(job_id))


async def put_private_schedule(mailbox, user, job_id, payload, *, expected_revision):
    if not isinstance(payload, dict):
        raise HTTPException(422, "Private schedule payload must be an object")
    return await run_in_threadpool(_put, mailbox, _check(mailbox, user), user._forge_organization_id, _id(job_id), payload, expected_revision)
