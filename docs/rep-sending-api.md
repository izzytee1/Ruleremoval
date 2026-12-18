# Current authenticated work communication API

This supersedes the historical per-rep controls and manual bridge registration document. No unauthenticated fallback, house sender, permanent registration token, per-rep sending grant, or bulk pause endpoint is supported.

## Authentication and selection

- Sign in to the CRM using the normal password login; use its signed session and organization selection. Only authenticated, active same-tenant members can use work communications.
- The native PhoneEngine and WhatsApp engine use a current CRM bridge session (start, approve, poll). Local native provider security, OS pairing and WhatsApp QR linking remain necessary.
- The CRM discovers currently connected work phones from the authenticated tenant registry. Select an exact handset. A disconnected, ambiguous or wrong-device route must not silently fall back. Shared phone selection does not impersonate the bridge owner: activity is attributed to the initiating rep, while provider evidence is tied to the actual bridge.
- WhatsApp must use its authorized connection, not another person's private/provider account or a global fallback. Existing Ben-delegated scheduled sender selection remains separate from one-off WhatsApp account access.
- Only enabled exact-domain company mailboxes are shared. Personal mail is off by default, subject to informed account-holder authorization and excluded from Ben's switched work identity.

| Method and path (under /api/v1) | Purpose |
|---|---|
| GET /command/reps | Active tenant members, connection inventory, presence, and authorized aggregate activity |
| GET /me/sending | Current account connection status |
| GET /communications/phone-discovery | Discovery inventory, not proof of HFP/MAP readiness |
| POST /communications/selected-phone-history | Refresh selected phone history |
| POST /communications/calls/start | Exact selected handset dial request; acceptance is not a connected call |
| POST /communications/sms | Exact selected handset SMS; acceptance is not sent or delivered |
| GET /wa/health, GET /wa/qr | Own authenticated WA connection and linking status |
| POST /wa/refresh-inbound | Poll current authorized WA history |
| POST /communications/whatsapp | Own authorized linked WA account, accepted message ID, not delivery |
| GET /mailboxes | Authorized work/personal account inventory |
| POST /sms/campaigns | Create shared campaign with authenticated actor and separately selected eligible sender |
| POST /sms/campaigns/{id}/recipients/bulk | Add independent queue jobs |
| POST /sms/campaigns/{id}/state | Individual start/pause/resume/stop |
| GET /templates | Shared templates |

Use the current FastAPI OpenAPI contract for request fields and response shapes. A client that still calls legacy /bridges, global pause or rep sending controls is incompatible.

Use a fresh idempotency key for a deliberately new manual operation; retry the *same* operation only with its original key. Do not replay uncertain jobs. A phone acceptance may only become confirmed sent when exact authenticated provider-folder evidence matches, and neither acceptance nor confirmation is delivery.

Do not exercise communication routes with real contacts during qualification. Use disposable PostgreSQL and synthetic provider doubles; see BACKEND-CONTINUATION.md and docs/QUALIFICATION-V4.md.
