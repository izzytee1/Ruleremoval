# V6 repair progress — NOT QUALIFIED

Initial parent: 47c8ae3410515c679e9290c1fcd2a6892c2105c6, branch aurora-backend-repairs. Reconstructed all 24 source parts; every Git blob SHA matched, archive integrity passed, and all source-manifest entries matched. Original archive SHA-256: 8a53773032c6b9020ebc19d717d9d6c3e7987770f3d8259e30b0601156b44bb6.

## Verified repair

- Incoming answer/decline now use the same exact-handset acknowledgment validation as outbound call and SMS. Missing/contradictory success, an explicitly unknown outcome, or a nonmatching handset cannot open a successful CRM call. Explicit rejections remain supported. This does not claim native incoming-call correlation or shared phone control is solved.
- Added four acknowledgment regression cases and corrected an obsolete permission-only incoming-call test fixture to carry the authenticated tenant identifier and native handset acknowledgment. No production authorization was removed. Existing V5 rule inventory and dispositions are retained unchanged.

- Relay disconnect cleanup now releases the exact disconnected socket and rejects its pending commands before waiting for watchdog teardown. Shield the cleanup from ASGI cancellation. New regression reproduced the old connected-during-cleanup state and passed after the change. Both phone and WhatsApp use this registry. No native hardware claim.

## Test evidence

- Locked Python dependencies installed; 1,788 tests collected at the unchanged V5 baseline.
- Local PostgreSQL 16.2, loopback-only, disposable forge_test database: 81/81 historical migrations applied. No production database, production credentials or real communication used.
- Candidate focused PostgreSQL suite: 49 passed (11.29s). Command: `python -m pytest --require-postgres -q tests/test_backend_continuation.py tests/test_live_events.py tests/test_master08_reliability.py::test_phone_acknowledgment_preserves_explicit_rejection_and_read_operations tests/test_master08_reliability.py::test_phone_send_cannot_succeed_without_acknowledgment --tb=short`, with both PostgreSQL test URLs set to the disposable database.
- WhatsApp engine on unchanged source: 10 passed, 0 failed.
- GitHub qualification run 50362027535, parent commit: 1,708 passed, 74 failed, 6 skipped; Windows PhoneEngine 161 passed, 0 failed. Failure IDs are in GITHUB-REGRESSION-50362027535.txt. Download objects were returned by GitHub but binary access from the coding environment failed; counts and IDs were recovered from the actual job logs instead.
- Repeated the unchanged exact V5 source baseline on isolated PostgreSQL 16.2: **1,714 passed, 73 failed, 1 skipped (534.87 seconds)**. All 73 failure IDs match REMAINING-REGRESSION-V5.tsv exactly. The GitHub run has the same 73 plus the relay connection cleanup test.
- Both V6 repairs together: **69 passed, 0 failed** on isolated PostgreSQL (13.58 seconds) using the candidate focused command above with tests/test_phone_relay.py and tests/test_wa_relay.py added. Broader optional SQLite-only bridge-control run: 30 passed, 7 failed; not a PostgreSQL qualification run. Do not add overlapping focused counts or claim full candidate regression passed.

## Blockers

Matching integrated frontend is absent from this exact snapshot and was already unavailable per V5 report; no historical frontend may be substituted. Full candidate regression, outstanding rules, shared incoming-call control/correlation, frontend build and integration remain incomplete. Do not merge or deploy. No completed V6 master ZIP or final qualification claim.
