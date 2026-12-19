"""Accurate OpenAPI success contracts for existing API operations.

These schemas document the JSON (or non-JSON) that each existing handler
already returns. They do not change runtime payloads.
"""
from __future__ import annotations


def obj(required: list[str], properties: dict, *, extra: bool = False) -> dict:
    schema = {"type": "object", "required": required, "properties": properties}
    if extra:
        schema["additionalProperties"] = True
    return schema


def arr(item: dict) -> dict:
    return {"type": "array", "items": item}


S = {"type": "string"}
N = {"type": ["string", "null"]}
I = {"type": "integer"}
B = {"type": "boolean"}
NUM = {"type": ["number", "integer", "null"]}
ANY = {}
OBJ = {"type": "object", "additionalProperties": True}
LIST = {"type": "array"}

OK = obj(["ok"], {"ok": B})
ID_STATE = obj(["id", "state"], {"id": S, "state": S})
ACCEPTED_REJECTED = obj(["accepted", "rejected"], {
    "accepted": I, "rejected": {"type": "array", "items": OBJ},
    "preview": B, "accepted_recipients": LIST,
}, extra=True)
AUDIENCE_ROW = obj(["id", "recipient", "status"], {"id": S, "recipient": S, "status": S})
TEMPLATE = obj(["id", "channel", "name", "subject", "body", "aiDefault", "published", "archived", "version"], {
    "id": S, "channel": S, "name": S, "subject": S, "body": S,
    "aiDefault": B, "published": B, "archived": B, "version": I,
})
NOTIFICATION = obj(["id", "kind", "title", "body", "channel", "lead_id", "metadata", "read", "created_at"], {
    "id": S, "kind": S, "title": S, "body": S, "channel": N, "lead_id": N,
    "metadata": OBJ, "read": B, "created_at": N,
})
USER_ROW = obj(["id", "name", "email", "role", "active", "self"], {
    "id": S, "name": S, "email": S, "role": S, "active": B, "self": B,
})
CURRENT_USER = obj(["id", "username", "name", "email", "role"], {
    "id": S, "username": S, "name": S, "email": S, "role": S,
})
MAILBOX_ROW = obj(["id", "owner_user_id", "email_address", "display_name"], {
    "id": S, "owner_user_id": S, "email_address": S, "display_name": N,
    "provider": S, "send_only": B, "enabled": B, "sync_state": S,
}, extra=True)
KEY_ROW = obj(["id", "provider", "label", "display_hint", "active"], {
    "id": S, "provider": S, "label": S, "display_hint": S, "active": B,
    "cooldown_until": N, "consecutive_failures": I, "last_used_at": N,
}, extra=True)
LEAD = obj(["id", "external_id", "company", "name", "status"], {
    "id": S, "external_id": S, "company": N, "dba": N, "name": N, "status": S,
    "sheet": N, "owner": N, "phones": LIST, "emails": LIST, "contacts": LIST,
}, extra=True)
SCAN_JOB = obj(["id"], {
    "id": S, "status": N, "total_files": I, "companies_found": I,
}, extra=True)
UI_ACCOUNT = obj(["id", "email", "name", "provider", "sync_state", "company"], {
    "id": S, "email": S, "name": N, "provider": N, "sync_state": S, "company": B,
})
REP_ROW = obj(["user_id", "name", "username", "role", "online", "presence", "bridges", "sent_last_24h", "campaigns"], {
    "user_id": S, "name": S, "username": S, "role": S, "online": B, "presence": S,
    "last_seen_at": N, "bridges": OBJ, "sent_last_24h": OBJ, "campaigns": OBJ,
})

# method, path -> OpenAPI success schema. Non-JSON operations use media types.
JSON_CONTRACTS: dict[tuple[str, str], dict] = {
    ("get", "/api/v1/current-user"): CURRENT_USER,
    ("get", "/api/v1/settings/workspace"): obj(["preferences", "quick_search"], {
        "preferences": OBJ, "quick_search": OBJ,
    }),
    ("put", "/api/v1/settings/workspace"): OBJ,
    ("put", "/api/v1/settings/quick-search-sites"): OBJ,
    ("post", "/api/v1/profile"): CURRENT_USER,
    ("post", "/api/v1/presence/heartbeat"): obj(["ok", "recorded_at"], {"ok": B, "recorded_at": S}),
    ("get", "/api/v1/command/productivity"): arr(obj(["user_id", "name"], {"user_id": S, "name": S}, extra=True)),
    ("get", "/api/v1/notifications/recent"): arr(obj(["id", "type", "summary"], {"id": S, "type": S, "summary": S, "lead_id": N, "metadata": OBJ, "occurred_at": S}, extra=True)),
    ("get", "/api/v1/command/activity"): arr(obj(["id", "type", "summary"], {"id": S, "type": S, "summary": S}, extra=True)),
    ("get", "/api/v1/command/devices"): OBJ,
    ("get", "/api/v1/users"): arr(USER_ROW),
    ("get", "/api/v1/templates"): arr(TEMPLATE),
    ("post", "/api/v1/templates"): TEMPLATE,
    ("get", "/api/v1/sms/campaign-devices"): arr(OBJ),
    ("get", "/api/v1/sms/campaign-wa-connections"): arr(obj(["id"], {"id": S})),
    ("post", "/api/v1/sms/campaigns"): ID_STATE,
    ("patch", "/api/v1/sms/campaigns/{campaign_id}"): ID_STATE,
    ("post", "/api/v1/sms/campaigns/{campaign_id}/duplicate"): obj(["id", "state", "recipients_copied", "recipients_skipped"], {
        "id": S, "state": S, "recipients_copied": I, "recipients_skipped": I,
    }),
    ("get", "/api/v1/command/sms-campaigns"): arr(OBJ),
    ("post", "/api/v1/sms/campaigns/{campaign_id}/state"): ID_STATE,
    ("get", "/api/v1/notifications"): obj(["unread", "notifications"], {"unread": I, "notifications": arr(NOTIFICATION)}),
    ("post", "/api/v1/notifications/{notification_id}/read"): NOTIFICATION,
    ("post", "/api/v1/notifications/read-all"): obj(["marked_read"], {"marked_read": I}),
    ("post", "/api/v1/communications/inbound/sync"): OBJ,
    ("get", "/api/v1/communications/sms/messages"): arr(OBJ),
    ("get", "/api/v1/command/calls"): arr(OBJ),
    ("get", "/api/v1/command/security"): obj(["operator_mode", "events"], {"operator_mode": S, "events": LIST}),
    ("get", "/api/v1/command/outbound-reservations"): obj(["items"], {"items": LIST}),
    ("get", "/api/v1/command/system-health"): obj(["database", "active_users"], {"database": S, "active_users": I}, extra=True),
    ("put", "/api/v1/phones/classification"): obj(["phone_number", "classification", "verified_at"], {
        "phone_number": S, "classification": S, "verified_at": S,
    }),
    ("get", "/api/v1/command/phone-classifications"): arr(OBJ),
    ("post", "/api/v1/mailboxes"): obj(["id", "sync_state"], {"id": S, "sync_state": S}),
    ("post", "/api/v1/mailboxes/connect"): obj(["mailbox_id", "email_address", "provider"], {
        "mailbox_id": S, "email_address": S, "provider": S, "provider_backed": B,
        "folders_synced": I, "messages_imported": I,
    }, extra=True),
    ("post", "/api/v1/mailboxes/{mailbox_id}/sync"): obj(["mailbox_id"], {"mailbox_id": S}, extra=True),
    ("get", "/api/v1/mailboxes/{mailbox_id}/deliverability"): OBJ,
    ("get", "/api/v1/command/mailboxes"): arr(MAILBOX_ROW),
    ("get", "/api/v1/mailboxes"): arr(MAILBOX_ROW),
    ("get", "/api/v1/mailboxes/{mailbox_id}/folders"): arr(obj(["id", "name", "remote_name", "special_use"], {
        "id": S, "name": N, "remote_name": N, "special_use": N,
    })),
    ("get", "/api/v1/calls/{call_id}/transcript"): obj(["state"], {"state": S, "reason": S, "text": S, "segments": ANY, "summary": N, "action_items": ANY, "confidence": NUM}, extra=True),
    ("get", "/api/v1/command/integration-readiness"): OBJ,
    ("post", "/api/v1/sms/campaigns/{campaign_id}/recipients/bulk"): ACCEPTED_REJECTED,
    ("get", "/api/v1/sms/campaigns/{campaign_id}/audience-review"): arr(AUDIENCE_ROW),
    ("post", "/api/v1/sms/campaigns/{campaign_id}/enqueue-next"): OBJ,
    ("get", "/api/v1/sms/campaigns/{campaign_id}/results"): arr(OBJ),
    ("post", "/api/v1/mailboxes/{mailbox_id}/folders/import"): obj(["id", "display_name"], {"id": S, "display_name": S}),
    ("post", "/api/v1/communications/email/drafts"): obj(["id", "folder", "saved_at"], {"id": S, "folder": S, "saved_at": S}),
    ("patch", "/api/v1/communications/email/messages/{message_id}"): obj(["id", "flags", "folder"], {"id": S, "flags": ANY, "folder": N}),
    ("post", "/api/v1/mailboxes/{mailbox_id}/folders/{folder_id}/messages/import"): obj(["id", "created"], {"id": S, "created": B}),
    ("get", "/api/v1/mailboxes/{mailbox_id}/messages"): arr(OBJ),
    ("get", "/api/v1/command/overview"): OBJ,
    ("get", "/api/v1/command/sms-activity"): arr(OBJ),
    ("get", "/api/v1/command/email-activity"): arr(OBJ),
    ("get", "/api/v1/command/lead-activity"): arr(OBJ),
    ("get", "/api/v1/communications/phone-discovery"): OBJ,
    ("get", "/api/v1/communications/phone-bridge-status"): OBJ,
    ("post", "/api/v1/communications/selected-phone-history"): OBJ,
    ("get", "/api/v1/communications/devices"): OBJ,
    ("post", "/api/v1/communications/calls/start"): OBJ,
    ("post", "/api/v1/communications/calls/{call_id}/observe"): OBJ,
    ("post", "/api/v1/communications/calls/{call_id}/end"): obj(["call_id", "state", "engine"], {"call_id": S, "state": S, "engine": OBJ}),
    ("post", "/api/v1/communications/calls/{call_id}/hold"): OBJ,
    ("post", "/api/v1/communications/calls/{call_id}/dtmf"): OBJ,
    ("post", "/api/v1/leads/quality/audit"): OBJ,
    ("post", "/api/v1/leads/smart-paste"): OBJ,
    ("post", "/api/v1/leads/registry/sync"): OBJ,
    ("post", "/api/v1/leads"): obj(["lead"], {"lead": LEAD}),
    ("get", "/api/v1/leads"): obj(["leads", "total", "limit", "offset", "next_offset", "status_options"], {
        "leads": LIST, "total": I, "limit": I, "offset": I, "next_offset": {"type": ["integer", "null"]}, "status_options": LIST,
    }),
    ("post", "/api/v1/leads/import-workbook"): OBJ,
    ("post", "/api/v1/leads/import"): OBJ,
    ("post", "/api/v1/leads/campaign-audience"): OBJ,
    ("post", "/api/v1/leads/export"): OBJ,
    ("get", "/api/v1/lead-sheets"): obj(["sheets"], {"sheets": arr(obj(["id", "name", "archived"], {"id": S, "name": S, "archived": B}))}),
    ("post", "/api/v1/lead-sheets/sync"): OBJ,
    ("post", "/api/v1/lead-sheets/action"): OBJ,
    ("post", "/api/v1/leads/registry/state"): OBJ,
    ("get", "/api/v1/leads/{external_id}/sensitive"): OBJ,
    ("get", "/api/v1/leads/{external_id}/documents"): obj(["documents"], {"documents": arr(OBJ)}),
    ("post", "/api/v1/leads/{external_id}/documents"): OBJ,
    ("delete", "/api/v1/documents/{document_id}"): obj(["deleted"], {"deleted": B}),
    ("post", "/api/v1/leads/{external_id}/contacts"): OBJ,
    ("put", "/api/v1/leads/{external_id}/contacts/{contact_id}"): OBJ,
    ("delete", "/api/v1/leads/{external_id}/contacts/{contact_id}"): OK,
    ("put", "/api/v1/leads/{external_id}/profile"): obj(["lead"], {"lead": LEAD}),
    ("post", "/api/v1/leads/{external_id}/status"): LEAD,
    ("post", "/api/v1/leads/{external_id}/notes"): OBJ,
    ("post", "/api/v1/leads/{external_id}/outbound-attempt"): OBJ,
    ("post", "/api/v1/leads/{external_id}/emails/{identity_id}/invalid"): OBJ,
    ("post", "/api/v1/leads/assign"): OBJ,
    ("post", "/api/v1/communications/inbound"): OBJ,
    ("post", "/api/v1/email/tracking"): OBJ,
    ("post", "/api/v1/communications/calls/{call_id}/disposition"): OBJ,
    ("get", "/api/v1/communications/calls/sessions"): obj(["rows", "next_offset"], {"rows": arr(obj(["id", "phone_number", "lead_id", "started_at", "ended_at", "state", "disposition"], {"id": S, "phone_number": S, "lead_id": N, "started_at": N, "ended_at": N, "state": S, "disposition": N})), "next_offset": {"type": ["integer", "null"]}}),
    ("get", "/api/v1/communications/calls/history"): arr(OBJ),
    ("post", "/api/v1/communications/sms"): OBJ,
    ("post", "/api/v1/communications/whatsapp"): OBJ,
    ("post", "/api/v1/communications/email/send"): OBJ,
    ("post", "/api/v1/communications/email/send-multipart"): OBJ,
    ("get", "/api/v1/communications/selected-phone-cache"): obj(["device_id", "kind", "items"], {"device_id": S, "kind": S, "items": LIST}, extra=True),
    ("put", "/api/v1/communications/selected-phone-auto-sync"): obj(["enabled", "refreshed"], {"enabled": B, "refreshed": B}, extra=True),
    ("get", "/api/v1/communications/selected-phone-live-call"): OBJ,
    ("get", "/api/v1/key-pool"): arr(KEY_ROW),
    ("post", "/api/v1/key-pool"): KEY_ROW,
    ("delete", "/api/v1/key-pool/{key_id}"): OK,
    ("get", "/api/v1/key-pool/{key_id}/usage"): arr(OBJ),
    ("get", "/api/v1/lead-scoring/top"): arr(obj(["lead_id", "company_name", "contact_name", "score", "breakdown", "computed_at"], {
        "lead_id": S, "company_name": N, "contact_name": N, "score": NUM, "breakdown": ANY, "computed_at": S,
    })),
    ("post", "/api/v1/voice-agent/dispatch"): OBJ,
    ("post", "/api/v1/voice-agent/command"): OBJ,
    ("post", "/api/v1/communications/calls/incoming/decline"): obj(["ok", "engine"], {"ok": B, "engine": OBJ}),
    ("post", "/api/v1/communications/calls/incoming/answer"): obj(["ok", "call_id", "state", "lead", "engine"], {
        "ok": B, "call_id": S, "state": S, "lead": ANY, "engine": OBJ,
    }),
    ("get", "/api/v1/me/sending"): obj(["user_id", "bridges"], {"user_id": S, "bridges": OBJ}),
    ("get", "/api/v1/command/reps"): arr(REP_ROW),
    ("get", "/api/v1/scanner/jobs/{job_id}"): obj(["job", "companies", "documents"], {"job": SCAN_JOB, "companies": LIST, "documents": LIST}),
    ("get", "/api/v1/scanner/jobs/{job_id}/documents/{document_id}/viewer"): obj(["document", "content_path", "available", "availability"], {
        "document": OBJ, "content_path": N, "available": B, "availability": S,
    }),
    ("post", "/api/v1/scanner/jobs/{job_id}/export"): obj(["results"], {"results": LIST}),
    ("get", "/api/v1/scanner/jobs/{job_id}/committed-leads"): arr(obj(["external_id", "revision"], {"external_id": S, "revision": ANY})),
    ("post", "/api/v1/scanner/jobs/{job_id}/control"): obj(["job"], {"job": SCAN_JOB}),
    ("post", "/api/v1/scanner/jobs/{job_id}/documents"): obj(["document_id"], {"document_id": S}),
    ("post", "/api/v1/scanner/jobs/{job_id}/results"): obj(["company_result_id"], {"company_result_id": S}),
    ("post", "/api/v1/scanner/jobs/{job_id}/ocr"): OBJ,
    ("put", "/api/v1/scanner/jobs/{job_id}/sync"): obj(["job", "documents", "companies", "ocr_mode"], {
        "job": SCAN_JOB, "documents": I, "companies": I, "ocr_mode": ANY,
    }),
    ("post", "/api/v1/scanner/jobs/{job_id}/extract"): OBJ,
    ("post", "/api/v1/scanner/jobs/{job_id}/upload"): OBJ,
    ("get", "/api/v1/scanner/mca-learning"): obj(["rules", "revoked", "history"], {"rules": ANY, "revoked": LIST, "history": LIST}),
    ("post", "/api/v1/scanner/mca-learning"): OBJ,
    ("get", "/api/v1/scanner/jobs/{job_id}/review"): obj(["job", "review"], {"job": SCAN_JOB, "review": ANY}),
    ("get", "/api/v1/scanner/jobs/{job_id}/review/{result_id}/financial-history"): obj(["company_result_id", "history"], {
        "company_result_id": S, "history": LIST,
    }),
    ("post", "/api/v1/scanner/jobs/{job_id}/review/{result_id}/resolve"): obj(["job", "company_result_id", "resolved"], {
        "job": SCAN_JOB, "company_result_id": S, "resolved": B,
    }, extra=True),
    ("post", "/api/v1/scanner/jobs/{job_id}/commit"): obj(["job", "committed", "needs_review"], {
        "job": SCAN_JOB, "committed": I, "needs_review": I,
    }),
    ("get", "/api/v1/ui/leads/{external_id}/messages"): arr(OBJ),
    ("get", "/api/v1/ui/leads/{external_id}/calls"): arr(OBJ),
    ("get", "/api/v1/ui/email/accounts"): arr(UI_ACCOUNT),
    ("get", "/api/v1/ui/email/templates"): arr(obj(["id", "name", "subject", "body"], {"id": S, "name": S, "subject": S, "body": S})),
    ("get", "/api/v1/ui/email/threads"): arr(OBJ),
    ("get", "/api/v1/ui/campaigns"): arr(OBJ),
    ("get", "/api/v1/ui/campaigns/audiences"): arr(obj(["id", "name", "count"], {"id": S, "name": S, "count": I})),
    ("get", "/api/v1/ui/campaigns/senders"): arr(OBJ),
    ("get", "/api/v1/ui/campaigns/templates"): arr(OBJ),
    ("get", "/api/v1/ui/campaigns/usable-templates"): arr(obj(["id", "name", "body", "version"], {"id": S, "name": S, "body": S, "version": I})),
    ("get", "/api/v1/ui/campaigns/usable-email-templates"): arr(OBJ),
    ("get", "/api/v1/ui/campaigns/events"): arr(OBJ),
    ("get", "/api/v1/ui/scanner/jobs"): arr(OBJ),
    ("get", "/api/v1/ui/activity"): arr(OBJ),
    ("get", "/api/v1/ui/notifications"): arr(OBJ),
    ("post", "/api/v1/email/campaigns/{campaign_id}/recipients/bulk"): ACCEPTED_REJECTED,
    ("get", "/api/v1/email/campaigns/{campaign_id}/audience-review"): arr(AUDIENCE_ROW),
    ("post", "/api/v1/email/campaigns/{campaign_id}/recipients/refresh-addresses"): ACCEPTED_REJECTED,
    ("post", "/api/v1/email/campaigns/{campaign_id}/duplicate"): obj(["id", "state", "recipients_copied", "recipients_skipped"], {
        "id": S, "state": S, "recipients_copied": I, "recipients_skipped": I,
    }),
    ("post", "/api/v1/email/campaigns/{campaign_id}/state"): ID_STATE,
    ("post", "/api/v1/email/campaigns/{campaign_id}/enqueue-next"): OBJ,
    ("post", "/api/v1/email/campaigns/{campaign_id}/recipients/{recipient_id}/reconcile"): obj(["id", "status"], {"id": S, "status": S}),
}

NON_JSON_CONTRACTS: dict[tuple[str, str], dict] = {
    ("get", "/api/v1/live/stream"): {"content_type": "text/event-stream", "description": "Authenticated server-sent event stream of live CRM updates."},
    ("get", "/api/v1/email/tracking/{token}.gif"): {"content_type": "image/gif", "description": "One-pixel tracking image. This public pixel does not return JSON."},
    ("get", "/api/v1/documents/{document_id}/content"): {"content_type": "application/octet-stream", "description": "Authorized document bytes."},
    ("delete", "/api/v1/sms/campaigns/{campaign_id}"): {"status": "204", "description": "Draft SMS campaign deleted."},
    ("post", "/api/v1/mailboxes/{mailbox_id}/disconnect"): {"status": "204", "description": "Mailbox disconnected."},
    ("put", "/api/v1/ui/leads/{external_id}/note"): {"status": "204", "description": "Lead note replaced."},
    ("delete", "/api/v1/email/campaigns/{campaign_id}"): {"status": "204", "description": "Draft email campaign deleted."},
}


def apply_openapi_contracts(schema: dict) -> None:
    for path, operations in schema.get("paths", {}).items():
        for method, operation in operations.items():
            if method not in {"get", "post", "put", "patch", "delete"}:
                continue
            key = (method, path)
            responses = operation.setdefault("responses", {})
            if key in NON_JSON_CONTRACTS:
                declared = NON_JSON_CONTRACTS[key]
                status = declared.get("status", "200")
                entry = responses.setdefault(status, {"description": declared["description"]})
                if "content_type" in declared:
                    entry["content"] = {declared["content_type"]: {"schema": {"type": "string", "format": "binary"}}}
                continue
            contract = JSON_CONTRACTS.get(key)
            if contract is None:
                continue
            success_status = "201" if "201" in responses and "200" not in responses else "200"
            success = responses.setdefault(success_status, {"description": "Successful Response"})
            content = success.setdefault("content", {})
            json_content = content.setdefault("application/json", {})
            if not json_content.get("schema"):
                json_content["schema"] = contract
