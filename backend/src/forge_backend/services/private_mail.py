"""Provider-only private mail. Objects returned here are never attached to a session."""
from datetime import datetime, timezone
import imaplib
import ssl
from email.message import EmailMessage
from email import policy
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool

from forge_backend.core.crypto import decrypt_secret
from forge_backend.models import MailFolder, MailMessage, Mailbox
from forge_backend.services.mail_fetch import MailFetchError, list_and_fetch, _folder_name_from_list_line, _LIST_LINE, CONNECT_TIMEOUT_SECONDS, HISTORY_PAGE_SIZE
from forge_backend.services.mail_sync import parse_mail_timestamp, sanitize_incoming_html
from forge_backend.services.mailbox_access import is_company_mailbox


async def read_private_mail(mailbox: Mailbox, user, *, folders_only: bool = False, page: int = 0):
    if page < 0:
        raise HTTPException(422, "Invalid mail history page")
    if getattr(user, "_forge_work_actor_id", None) or is_company_mailbox(mailbox.email_address) or mailbox.owner_user_id != user.id:
        raise HTTPException(404, "Private mailbox not found")
    if not mailbox.enabled or mailbox.send_only or not mailbox.imap_host or not mailbox.imap_use_ssl:
        raise HTTPException(409, "Secure incoming mail is not configured")
    password = decrypt_secret(mailbox.password_encrypted)
    if not password:
        raise HTTPException(409, "Incoming mail credentials are missing")
    try:
        remote = await run_in_threadpool(list_and_fetch, mailbox.imap_host, mailbox.imap_port,
            mailbox.login_username or mailbox.email_address, password,
            max_per_folder=0 if folders_only else HISTORY_PAGE_SIZE, offset_per_folder=page * HISTORY_PAGE_SIZE)
    except MailFetchError:
        raise HTTPException(502, "Private mailbox could not be read from its provider") from None
    folders, messages = [], []
    now = datetime.now(timezone.utc)
    for item in remote:
        folder_id = str(uuid5(NAMESPACE_URL, f"private-mail:{mailbox.id}:{item['folder']}"))
        folders.append(MailFolder(id=folder_id, mailbox_id=mailbox.id,
            remote_name=item['folder'], display_name=item['folder'].rsplit('/', 1)[-1],
            uid_validity=item.get('uid_validity'), special_use=item.get('special_use')))
        for payload in item['messages']:
            html, blocked = sanitize_incoming_html(payload.get('body_html'))
            messages.append(MailMessage(id=str(uuid5(NAMESPACE_URL, f"{folder_id}:{payload['remote_uid']}")),
                mailbox_id=mailbox.id, folder_id=folder_id, remote_uid=payload['remote_uid'],
                message_id=payload.get('message_id'), in_reply_to=payload.get('in_reply_to'),
                references_json=payload.get('references', []), sender_json=payload.get('sender', {}),
                recipients_json=payload.get('recipients', {}), subject=payload.get('subject', ''),
                body_text=payload.get('body_text', ''), body_html=html, tracking_pixels_blocked=blocked,
                flags_json=payload.get('flags', []), attachments_json=payload.get('attachments', []),
                sent_at=parse_mail_timestamp(payload.get('sent_at')), received_at=parse_mail_timestamp(payload.get('received_at')),
                imported_at=now, lead_id=None))
    return folders, messages


def append_private_sent(mailbox: Mailbox, password: str, message: EmailMessage, bcc: str | None) -> bool:
    """Append only at the provider after SMTP acceptance, without retrying uncertain APPEND."""
    client = None
    try:
        if not mailbox.imap_host or not mailbox.imap_use_ssl:
            return False
        client = imaplib.IMAP4_SSL(mailbox.imap_host, mailbox.imap_port,
            ssl_context=ssl.create_default_context(), timeout=CONNECT_TIMEOUT_SECONDS)
        client.login(mailbox.login_username or mailbox.email_address, password)
        status, entries = client.list()
        if status != 'OK':
            return False
        special, aliases = [], []
        for line in entries or []:
            name = _folder_name_from_list_line(line)
            if not name:
                continue
            match = _LIST_LINE.fullmatch(line.decode(errors='replace') if isinstance(line, bytes) else str(line))
            flags = match.group('flags').lower().split() if match else []
            if '\\noselect' in flags:
                continue
            if '\\sent' in flags:
                special.append(name)
            elif name.rsplit('/', 1)[-1].lower() in {'sent', 'sent items', 'sent mail'}:
                aliases.append(name)
        candidates = special or aliases
        if len(candidates) != 1:
            return False
        if bcc:
            message['Bcc'] = bcc  # SMTP has already accepted; private Sent copy only.
        folder = '"' + candidates[0].replace('\\', '\\\\').replace('"', '\\"') + '"'
        status, _ = client.append(folder, r'(\Seen)', None, message.as_bytes(policy=policy.SMTP))
        return status == 'OK'
    except (OSError, imaplib.IMAP4.error, ValueError):
        return False
    finally:
        if client is not None:
            try:
                client.logout()
            except Exception:
                pass
