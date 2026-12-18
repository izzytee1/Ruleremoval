# Aurora V6 essential backend checkpoint — NOT FULLY QUALIFIED

Scope approved December 18: work-enabling calling, SMS, email, campaigns, shared access and stability. Frontend, scanner, WhatsApp and unrelated regression failures intentionally deferred. No production data, live communication, deployment or merge.

## Provenance
- Repair branch: aurora-backend-repairs, GitHub repository izzytee1/Ruleremoval.
- Exact starting head verified: 7f687b2f3dc22746c12553ef7251e4699b80355f. Reconstructed V6 progress archive SHA-256 9a84420ec4d7f2af8037e859e40becdd1bf8a6227affb62eeb6aabdafd481446; prior source manifest verified.
- Earlier V5 baseline: isolated PostgreSQL 1,714 passed, 73 failed, 1 skipped. Latest completed GitHub regression for the starting head: run 50367523383, 1,715 passed, 72 failed, 6 skipped. These are historical counts, not current full-regression results.
- All prior source files, migrations, lockfiles and approved-rule inventory are preserved; see CHANGED-FILES-V6-ESSENTIAL.tsv for this checkpoint changes.

## Source repairs
- Cascade calling and SMS: distinguish a pre-dispatch PhoneRouteUnavailable (definite failure, recorded reservation) from an ambiguous PhoneEngineError (uncertain, never automatically retried). Exact phone acknowledgment validation retained.
- Email campaigns: validate every effective sender pool slot before start/resume; on worker dispatch, pause before consuming or reserving recipients if selected mailbox is unconfigured. Resume after configuration. Domain sharing and authenticated sender/owner checks remain intact.
- Cascade email chooses an enabled, configured company mailbox, preferring the selected representative's mailbox. Do not attempt SMTP from unconfigured or private mailboxes.
- Tests changed only for directly relevant approved behaviors: no retired per-lead cooldown; eligibility per distinct number with opt-out; handset acknowledgment required; ended call without disposition remains uncertain rather than inventing no-answer; shared company campaign permitted; realistic configured synthetic mailboxes for existing BCC and attribution checks. Additional test covers actual PostgreSQL durable reservation and sender-pool pause/resume/selected sender. No security policy was removed.

## Verified test results
Local PostgreSQL 16.2 on loopback, disposable test databases, synthetic rows and simulated providers. Existing 81 historical migrations had applied successfully on isolated PostgreSQL during earlier work.
- Targeted essential suite: 147 passed, 0 failed (54.58s).
- Extended sender pool test rerun after adding real reservation, selected sender and retry assertions: 1 passed (2.90s), overlaps the 147; do not present as 148 independent passed tests.
- Covers selected cascade calling/SMS rejection and unknown handling, SMS opt-out, cascade same-lead BCC and per-recipient outcome; all email campaign tests including sender-pool checks; backend continuation, email setup/automatic scheduler, relay, mailbox access, authentication, SMS evidence, SMTP diagnostics, and migrated-schema reservations.
- Earlier exploratory run of cascade/email-campaign suites before final fixture updates: 81 passed, 21 failed; several failures were unconfigured synthetic mailbox fixtures subsequently corrected and rerun successfully. Fifteen unrelated or retired-rule cascade tests remained outside the final focused selection. Full regression was not repeated. Exact remaining count on the new commit is unknown.
- Earlier GitHub Windows PhoneEngine suite: 161 tests passed on the previous source. This batch did not edit Windows engine or physically test Bluetooth. Continuous live email provider synchronization and real-world native phone pairing are not certified. Do not use this checkpoint for production sending or deploy it.

## Scope disposition
- Calling/SMS: cascade pre-dispatch/unknown handling fixed and simulated; incoming exact-handset and relay disconnect previous repairs preserved. Native phone pairing/call correlation and shared hardware control remain unqualified.
- Email: selected connected company senders and BCC/opt-outs/duplicate reservations verified in targeted tests; provider auto-setup and scheduler synthetic tests passed. Real provider login/sync intentionally not attempted. No new privacy-policy changes.
- Shared access: focused representative campaign creation and mailbox/auth tests passed. Existing rule documents govern; complete 30-group disposition and full tenant/RLS regression are not certified.
- Startup/session: prior isolated migration evidence retained, authentication suite passed. Full startup/runtime and long-lived session persistence across actual frontend are not newly certified.
- Deferred: WhatsApp, scanner, matching frontend, unrelated regression and full qualification. No claim all 72 prior regressions are fixed.

## Reproduce
Use Python 3.12+, locked backend dependencies and disposable PostgreSQL 16+ with both IPHONELINK_TEST_POSTGRES_URL and IPHONELINK_ROUTE_POSTGRES_URL pointing to a loopback database ending in _test. Never use production credentials. From backend run:
```sh
PYTHONPATH=src python -m pytest --require-postgres -q tests/test_auto_send_cascade.py::test_calling_phase_records_a_failed_attempt_when_the_engine_rejects_the_call tests/test_auto_send_cascade.py::test_calling_phase_quarantines_uncertain_phone_engine_error tests/test_auto_send_cascade.py::test_calling_phase_resolves_the_attempt_when_a_call_ends_unanswered tests/test_auto_send_cascade.py::test_texting_phase_sends_to_each_eligible_mobile tests/test_auto_send_cascade.py::test_texting_phase_records_a_failed_attempt_when_the_engine_rejects_the_send tests/test_auto_send_cascade.py::test_texting_phase_quarantines_uncertain_phone_engine_error tests/test_auto_send_cascade.py::test_emailing_phase_quarantines_generic_smtp_error tests/test_auto_send_cascade.py::test_emailing_phase_preserves_same_lead_bcc_and_reports_outcome tests/test_auto_send_cascade.py::test_acting_for_email_uses_rep_mailbox_and_sender_attribution tests/test_auto_send_cascade.py::test_emailing_phase_skips_when_no_mailbox_is_connected tests/test_email_campaigns.py tests/test_backend_continuation.py tests/test_aurora_email_setup.py tests/test_phone_relay.py tests/test_member_mailbox_access.py tests/test_authentication.py tests/test_sms_sent_evidence.py tests/test_smtp_diagnostics.py tests/postgres/test_reservations.py --tb=short
```
See START-HERE-V6-ESSENTIAL.txt, DEPLOYMENT.md and backend/README.md for safe startup. Do not enable production workers. The final ZIP SHA-256 and Git commit are reported separately to avoid self-referential archive hashes.
