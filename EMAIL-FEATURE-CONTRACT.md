# iPhoneLink Email Feature Contract

The email reader and composer use the existing backend routes and one shared
transport. The frontend must not implement a second sender or tracking path.

- `GET /api/v1/ui/email/accounts` returns readable mailboxes.
- `GET /api/v1/ui/email/threads` returns grouped threads with sanitized body,
  attachment, unread, draft, and tracking state.
- `GET /api/v1/mailboxes/{mailbox_id}/messages` supports folder, search,
  sender, lead, matched-only, and date filters.
- `PATCH /api/v1/communications/email/messages/{message_id}` changes read
  state or moves a message to inbox, archive, spam, or trash.
- `POST /api/v1/communications/email/drafts` saves/reopens drafts with
  optimistic concurrency; stale drafts return `409`.
- `POST /api/v1/communications/email/send` and `/send-multipart` use the
  shared SMTP transport, authorized mailbox selection, recipient consent, idempotency,
  and failure classification.
- Tracking indicates that a pixel was requested, not that a person read the
  message. Tracking URLs are signed and tenant-bound by the backend.
- AI endpoints produce draft-only output; sending remains the shared transport
  responsibility.


- A keyed manual email uses the same database-backed opaque operation reservation
  as other keyed manual actions. A fresh key is a distinct action; the same
  key cannot be replayed after a restart. Private mail content, provider message
  IDs, mailbox IDs and attributable actor IDs are not added to the private reservation.
  Opaque private claims are excluded from shared reconciliation views.
- SMTP rejection is different from unknown acceptance; diagnostics contain a
  safe stage, code/category when available, and reference, not raw provider replies.
- SMTP acceptance is not confirmed sent or delivered. Private attachments use
  the memory-only JSON send endpoint, not multipart disk-spooling.

- Campaign audience previews allow bounded pages using `limit`, `offset` and
  `expected_matching`. Follow `next_offset` until null; select explicit eligible
  addresses and submit recipient batches. The page size is not a campaign total cap.
