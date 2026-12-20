# Windows physical and live-provider handoff

These checks were NOT run in the cloud. Passing automated tests does not establish Bluetooth, carrier, mailbox-provider, or real-statement compatibility. A human operator must run these checks on a separate Windows test installation. Record PASS, FAIL, or BLOCKED for each numbered case, with time, software versions, device IDs and redacted evidence. Never record passwords, bearer tokens, QR codes, mailbox bodies or bank account numbers in shared logs.

## 1. Prepare the installation

1. Use Windows 11, two physical iPhones, and a third consenting test phone. Record Windows build, Bluetooth adapter/driver, iOS versions and carriers.
2. Extract the MASTER ZIP into `C:\AuroraCRM`. Follow `deliverables\WINDOWS-INSTALL-GUIDE.md`, sections 1–5, using a new local `_test` PostgreSQL database and a restricted runtime role. Do not use customer databases or customer recipients.
3. Install Python 3.12+, PostgreSQL 17, .NET 8 SDK, Node 22, Ghostscript, Tesseract and Poppler. Run `python --version`, `psql --version`, `dotnet --version`, `node --version`, `gswin64c --version`, `tesseract --version`, `pdftoppm -v`. Save versions.
4. Install the locked backend packages, run `npm ci` in `wa-engine`, and publish PhoneEngine exactly as the installation guide describes. Run `dotnet test phone-engine\tests\PhoneEngine.Tests\PhoneEngine.Tests.csproj -c Release --logger trx` and save the TRX.
5. Create a synthetic Ben owner and two synthetic reps. Use only dedicated mailbox accounts and consenting phone numbers. Keep the API bound to loopback. Set `AURORA_BACKEND_ONLY=1`; run `desktop-launcher\launch.py` in its own PowerShell window.
6. Check `Invoke-RestMethod http://127.0.0.1:18781/health` and `/ready`. Expect 200, service `forge-crm-backend`, and database `reachable`. Missing executables, role validation errors, or startup exits are failures to record.

The stock `/docs` page has a confirmed Content-Security-Policy problem. Do not disable browser security. Use PowerShell or import `deliverables\openapi.json` into a local API client. There is no frontend in this release. Browser-only account/bridge approval flows that require the absent frontend must be marked BLOCKED, not passed.

## 2. Authenticate and make explicit requests

In PowerShell, use the following helper. It uses existing API paths only. Enter secrets at prompts; do not save the token or command history in shared evidence.

```powershell
$base = 'http://127.0.0.1:18781'
$cred = Get-Credential -Message 'Synthetic CRM account'
$login = Invoke-RestMethod -Method Post -Uri "$base/api/v1/auth/login" -ContentType 'application/json' -Body (@{username=$cred.UserName; password=$cred.GetNetworkCredential().Password} | ConvertTo-Json)
$headers = @{ Authorization = "Bearer $($login.token)" }
function Invoke-Aurora($method, $path, $body) {
  $args = @{ Method=$method; Uri="$base$path"; Headers=$headers }
  if ($null -ne $body) { $args.ContentType='application/json'; $args.Body=($body | ConvertTo-Json -Depth 20) }
  Invoke-RestMethod @args
}
$orgs = Invoke-Aurora Get '/api/v1/auth/organizations' $null
# If several memberships are returned, select only the intended test organization.
# Set $headers['X-Organization-ID'] to that organization's id.
Invoke-Aurora Get '/api/v1/auth/me' $null
```

For other requests, use the required fields in the supplied OpenAPI file. Copy IDs returned by the actual service; do not guess IDs. Verify the response before moving to the next step. Read `qualification/logs/api-gaps.json`: most success response bodies are not typed in OpenAPI, so retain redacted actual responses for integration review.

## 3. iPhone pairing, association and switching

1. On Windows open Settings → Bluetooth & devices → Add device → Bluetooth. On phone A open Settings → Bluetooth. Pair, confirm matching codes on both devices, and accept the required notification/contact permissions. Repeat for B.
2. Sign in as rep A in the normal bridge approval flow, approve only the matching displayed code, and start PhoneEngine. Expect automatic detection of already-paired connected devices without copying a bridge token or registering permanent phone ownership. This source does not establish unattended OS pairing of an unpaired phone.
3. Run `Invoke-Aurora Get '/api/v1/phone/devices' $null` and `Invoke-Aurora Get '/api/v1/communications/phone-discovery' $null`. Save device IDs and rep association.
4. Select A, then B using the existing selected-phone route and an explicit ID. Example: `Invoke-Aurora Put '/api/v1/communications/selected-phone-auto-sync' @{device_id=$deviceA}`. Do not use a guessed ID. Confirm the returned selected state and history belong to that ID.
5. Turn A's Bluetooth off. Expect A to disappear/disconnect while B remains usable. Turn A back on; wait for inventory refresh and reconnection. Repeat after restarting PhoneEngine, then after restarting Windows.
6. Sign in as rep B and access the shared connected work phone through its explicit ID. Verify attribution remains rep B, and private/hidden leads remain protected.

Fail for token-copy requirements, stale connected status, cross-user association, loss of B when A disconnects, or routing to a different phone. Record time to reconnect and switch; do not describe measured delays as instant. Do not switch an active call to another handset by forcibly disconnecting it.

## 4. Calls and SMS

1. Set `$deviceA` to the exact discovered ID and `$testNumber` to the consenting third phone. Start an outgoing call:
   `Invoke-Aurora Post '/api/v1/communications/calls/start' @{device_id=$deviceA; phone_number=$testNumber}`.
2. Record the returned call ID. Observe it with `POST /api/v1/communications/calls/{call_id}/observe`. Answer on the third phone, speak both ways, hold/resume, send a DTMF digit, and end using the corresponding documented call routes. Expect requested, observed active, and ended states to reflect the handset. Acceptance alone must not become a connected call.
3. Call A from the third phone. Verify ring events, answer and decline on separate trials using `/api/v1/communications/calls/incoming/answer` and `/decline`, with the observed device ID, phone number and native call ID. Miss one call and verify exactly one missed-history row.
4. Send SMS: `Invoke-Aurora Post '/api/v1/communications/sms' @{device_id=$deviceA; phone_number=$testNumber; body='AURORA controlled test A1'}`. Verify actual receipt independently. Reply `AURORA controlled reply A1`; refresh via `/api/v1/phone/messages/refresh` with `@{device_mode=('device:' + $deviceA)}`.
5. Repeat with B and unique markers. Fetch selected-phone history for each handset. A must never include B's rows. Create two real separate identical messages and calls at close times; both must survive history sync, while repeated sync must not add duplicates.
6. Disconnect the selected phone before a new request; expect a truthful failure. Disconnect during a request; uncertain status must not be automatically resent. A later independent action on B must still work.

Fail for false sent/connected status, duplicate transmission, wrong-handset delivery, missing independent history, or cross-device history contamination. Capture PhoneEngine diagnostic output and redacted API response, not message bodies from unrelated conversations.

## 5. Live SMTP, IMAP, drafts and attachments

1. Provision dedicated test work-domain mailboxes with the mailbox administrator. If the exact company domain cannot be used, mark shared-work-mailbox testing BLOCKED; do not substitute a lookalike domain. Use a personal test account only with owner enablement and informed account-holder consent.
2. Connect using `POST /api/v1/mailboxes/connect` with the documented email/password fields. Use app passwords where the provider requires them. Verify the connected SMTP/IMAP configuration and authentication result.
3. Send one uniquely labelled email to your controlled inbox using `/api/v1/communications/email`. Use `from_mailbox`, `to`, `subject`, `body`, and `track:false`. Check the provider inbox and Sent folder independently. SMTP acceptance is not proof of delivery.
4. Send a small text attachment through `/api/v1/communications/email/send-multipart`. Verify bytes and filename in the recipient mailbox. Reply, move the message to a test folder, and invoke `/api/v1/mailboxes/{mailbox_id}/sync`. Verify folders, thread association, attachment and reply exactly once across repeated sync and restart.
5. Save a draft using the documented draft route. With incorrect outgoing credentials, attempt send and verify the draft remains. Restore credentials and retry only after definitive rejection. For a dropped connection after submission, check provider logs/Message-ID first; never blindly resend an unknown outcome.
6. Disconnect or disable the personal test mailbox. Confirm active credentials are cleared, personal content is absent from CRM persistence, and provider mail remains intact. Do not dump private content into test evidence.

## 6. Controlled email and SMS campaigns

1. Create two synthetic leads. Lead A has two consenting test addresses; lead B has a third address. Mark A's primary address. Create a published test template through the existing template API and copy its ID.
2. Use `POST /api/v1/email/campaigns` with owner, sender, mailbox and template IDs. Set `start_at`, timezone and your selected intervals. Add only these recipients via its `/recipients/bulk` route. Start via `/state` with `{action:'start'}`.
3. Check the actual received source: one message per same-lead group, primary in To, secondary in SMTP envelope BCC, no Bcc header delivered, no cross-lead grouping. Verify each recipient's accepted/refused status separately.
4. Pause before the next scheduled job. Wait beyond its due time and confirm no send. Resume, then stop a separate trial. Restart the backend during a paused trial and confirm state persists. For interruption during send, compare recipient logs and provider Message-IDs; no uncertain job may be automatically duplicated.
5. Opt out one email recipient and one SMS number before dispatch. Verify each is excluded without blocking unrelated recipients. Repeat a deliberately new campaign; do not confuse intended new jobs with retrying an old job.
6. Use `/api/v1/sms/campaigns` with a test template, `routing_mode:'fixed'`, and A's ID; then use a separate campaign with `routing_mode:'round_robin'` and `[A,B]` in `phone_pool_json`. Add only consenting test numbers. Verify actual handset usage, recipient history and no duplicates when two clients invoke `/enqueue-next` for the same campaign concurrently.
7. Check user-selected zero intervals and absence of an extra approval/cooldown requirement. Record any rejection. Keep recipient count small for human safety; this is a test choice, not a proposed product sending limit.

## 7. Real statement scanner

1. Use locally held, authorized statements; do not upload them to this qualification PR. Prepare a text PDF, image-only PDF, multi-page statement, corrupt copy, identical duplicate, and two distinct statements with similar filenames. Hand-calculate deposits, opening/closing balances and monthly totals.
2. Create a job at `/api/v1/scanner/jobs`, upload through its `/upload` multipart route, and invoke `/extract`. Use `/ocr` for weak/image pages. Consult the exact request schemas before each action.
3. Compare every page and total to the manual worksheet. Check dates, negative amounts, transfers, deposit classification and balances. A plausible total without page-level evidence is not a pass.
4. Resolve one correction through `/review/{result_id}/resolve`; check `/financial-history`. Repeat OCR/extraction and verify previous results and correction history remain available.
5. Retry the duplicate and corrupt files. Expect no duplicate result overwrite, truthful errors, and preserved prior results. Test a document near and above 48 MiB and above 60 pages; record actual rejection/truncation. The current ceilings are known qualification concerns, not proof of large-file support.

## 8. Restart, configuration and WhatsApp

1. Save selected phone and test configuration. Close and relaunch the launcher; verify persistence and healthy API. Restart only the test PostgreSQL service, checking `/ready` becomes unavailable then recovers. Do not restart any production service.
2. End the test backend process unexpectedly during an idle period, relaunch, and verify stored history and campaign state. Repeat a controlled in-flight case only with the reconciliation procedure above.
3. Open the local WhatsApp `/link` page printed by the engine (default `http://127.0.0.1:8766/link`). Complete CRM approval, then scan the QR with a dedicated consenting test WhatsApp account. Verify `/api/v1/wa/health` reports linkage.
4. Send and receive one controlled WhatsApp message using documented communication routes. Restart the engine, confirm account identity is unchanged, then unlink with `/api/v1/wa/logout`. Verify disconnected state and no cross-account inbox data.

## Evidence and failure diagnostics

For each case save: source commit, start/end time, expected result, observed result, PASS/FAIL/BLOCKED, redacted request/response, device ID, provider Message-ID where applicable, and log filename. Save launcher stdout/stderr, native TRX and the PhoneEngine diagnostic directory reported at startup. Check Windows Event Viewer → Windows Logs → Application for crashes and Bluetooth device status in Device Manager. For mail, retain sanitized SMTP stage/status and provider delivery trace. For scanners, retain a local expected-versus-actual worksheet with account details removed. Never interpret a timeout or HTTP 200 alone as delivery evidence.

Stop a failed campaign before investigation. Do not repeatedly click Send. Reconcile uncertain jobs against actual recipient/provider evidence. Do not change application source as part of this handoff. Report unsupported iOS profiles or missing frontend approval as BLOCKED with the exact device/version and step.
