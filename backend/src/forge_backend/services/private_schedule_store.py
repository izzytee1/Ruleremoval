"""Store private schedule revisions in an authenticated provider IMAP folder.

The caller serializes mutations using the CRM mailbox row lock. Never dispatch
after a failed/uncertain append. This module does not send or log messages.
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

_MAX_RECORDS = 200
_MAX_BYTES = 192 * 1024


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
    if (not selected or not isinstance(selected[0], bytes) or not selected[0].isdigit()
            or int(selected[0]) > _MAX_RECORDS):
        raise HTTPException(409, "Private provider schedule folder needs maintenance")
    criteria = ['HEADER', 'X-Aurora-Schedule', 'v1']
    if job_id is not None:
        criteria += ['HEADER', 'X-Aurora-Schedule-Id', job_id]
    status, data = client.uid('SEARCH', None, *criteria)
    if status != 'OK':
        raise HTTPException(502, "Private provider search failed")
    uids = b' '.join(x for x in data or [] if isinstance(x, bytes)).split()
    if len(uids) > _MAX_RECORDS:
        raise HTTPException(409, "Private provider schedule folder needs maintenance")
    rows = []
    for uid in uids:
        status, data = client.uid('FETCH', uid, f'(BODY.PEEK[]<0.{_MAX_BYTES + 1}>)')
        blobs = [x[1] for x in data or [] if isinstance(x, tuple) and isinstance(x[1], bytes)]
        if status != 'OK' or len(blobs) != 1:
            raise HTTPException(502, "Private provider record could not be read")
        if len(blobs[0]) > _MAX_BYTES:
            raise HTTPException(409, "Private provider record exceeds safe read size")
        msg = BytesParser(policy=policy.default).parsebytes(blobs[0])
        raw = msg.get_payload(decode=True)
        if not isinstance(raw, bytes) or not hmac.compare_digest(
                str(msg.get('X-Aurora-Schedule-Signature', '')).encode(), _signature(mailbox, tenant, raw).encode()):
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
        rows.append(row)
    return rows, int(selected[0])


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
        records, _ = _records(client, mailbox, tenant, job_id)
        rows = _latest(records)
    return list(rows.values()) if job_id is None else rows.get(job_id)


def _required_remaining_records(payload):
    """Leave room for each pending claim/result and for stopping active work."""
    if payload["state"] not in {"scheduled", "paused"}:
        return 0
    return 1 + 2 * sum(group["status"] == "pending" for group in payload["groups"])


def _put(mailbox, password, tenant, job_id, payload, expected_revision):
    with _provider(mailbox, password) as client:
        rows, folder_count = _records(client, mailbox, tenant, create=True)
        latest = _latest(rows)
        current = latest.get(job_id)
        if (current['revision'] if current else None) != expected_revision:
            raise HTTPException(409, "Private schedule changed; reload before proceeding")
        if folder_count >= _MAX_RECORDS:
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
            if folder_count + required > _MAX_RECORDS:
                raise HTTPException(409, "Private provider folder is too full to schedule or resume safely")
        claiming = old_payload is not None and (
            sum(group["status"] == "attempted" for group in payload["groups"])
            > sum(group["status"] == "attempted" for group in old_payload["groups"])
        )
        if claiming and folder_count + 2 > _MAX_RECORDS:
            raise HTTPException(409, "Private provider folder has no room to safely record a send outcome")
        row = {'id': job_id, 'revision': (expected_revision or 0) + 1, 'payload': payload}
        raw = json.dumps(row, separators=(',', ':'), allow_nan=False).encode()
        msg = EmailMessage(policy=policy.SMTP)
        msg['Subject'] = "Aurora private schedule record"
        msg['X-Aurora-Schedule'] = 'v1'
        msg['X-Aurora-Schedule-Id'] = job_id
        msg['X-Aurora-Schedule-Signature'] = _signature(mailbox, tenant, raw)
        msg.set_content(raw, maintype='application', subtype='json', cte='base64')
        encoded = msg.as_bytes()
        if len(encoded) > _MAX_BYTES:
            raise HTTPException(422, "Private schedule is too large for provider storage")
        status, _ = client.append(PRIVATE_SCHEDULE_FOLDER, r'(\Seen)', None, encoded)
        if status != 'OK':
            raise HTTPException(502, "Private provider write could not be confirmed")
        return row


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
