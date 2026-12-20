# Independent Aurora MASTER qualification

**Verdict: not fully qualified; not production readiness.** Existing automated baseline results were independently reproduced, but new confirmed defects, contract gaps, and incomplete physical/provider evidence prevent an unconditional pass. No application code was repaired. A passing baseline is not a clean source audit.

## Source and controls

- Repository: `izzytee1/Ruleremoval`; tested application commit: `1480f3f7141d8717c405ab39ca8a442e77c239d6`.
- Separate branch: `master-qualification`; draft PR: https://github.com/izzytee1/Ruleremoval/pull/7 . The integration branch was not modified.
- All 445 Git-tracked files match the supplied MASTER ZIP byte for byte. Seven extra ZIP files are release instructions and deliverables, not committed application source. See `logs/source-identity.json`.
- Read START-HERE, approved inventory, ownership rules, historical dispositions, installation guide, prior qualification report, and OpenAPI. Prior reports were not used as test evidence.
- All additions are under `qualification/`. The protected ownership map has no entry for this branch; the ownership gate fails with `Unknown development branch: master-qualification`. A maintainer must assign this directory through normal governance before integration. No bypass, merge, deployment, production access, or live communication occurred.
- GitHub Actions run: https://github.com/izzytee1/Ruleremoval/actions/runs/50470356559 . It tests qualification commit `bb90e23aaa5ee4fcf1c43ebe1b86ac71f6489f42`, whose application source is unchanged from the source commit above. Subsequent qualification-only commits do not change that application result.

## Environment

Debian 13 x86_64; Python 3.12.14; PostgreSQL 17.12; .NET SDK 8.0.428; Node 24.22.3; Ghostscript 10.05.1; Tesseract 5.5.0; Poppler 26.05.0. Python packages installed from the hash-locked test file. Full versions: `logs/environment.txt` and `logs/python-versions.txt`. Windows runner details and test output: `logs/windows-phone.log`.

No sudo or usable apt package indexes were available. The attempted source build stopped at missing bison; official Debian PostgreSQL packages were then extracted and run as the ordinary user. The disposable cluster listens only on 127.0.0.1:55432. Native OCR tools were already installed. PostgreSQL and .NET were successfully made available; these are not remaining blockers. The failed setup attempts are retained in logs.

## Test evidence

**Local full backend: 1,883 passed, zero failures, zero skips in 347.45 seconds, including all six native OCR tests.** Actions backend: 1,877 passed and six native-tool skips (four in test_native_ocr and two manual-OCR integration cases; exact IDs in logs/actions-skipped.json) because its workflow lacks OCR prerequisites.

Final totals and per-test results are in `TEST-SUMMARY.md` and the JUnit/TRX logs. Focused results overlap the full regression and must not be added to its total.

- Focused SMTP/private-provider tests: 32 passed (`email-focused.xml`).
- Focused email campaigns, cascade, inbound history and continuation: 192 passed (`business-focused.xml`).
- PhoneEngine: 221 passed, zero skipped, both locally on Linux and independently on Windows Actions (`phone-linux.trx`, `windows-phone.log`). These are hardware-free tests.
- WhatsApp: 10 passed, zero skipped (`whatsapp.log`); Actions also passed.
- Voice helper: seven hardware-free lifecycle tests passed (`voice.log`). No speech model, audio hardware or live AI provider was exercised.
- Additional real loopback SMTP wire tests: four passed, verifying envelope-only BCC, accepted delivery submission, acceptance surviving lost QUIT, definitive DATA rejection and unknown connection loss. No external mail server was contacted.
- Independent probes: 11 passing cases and four retained failures across `independent.xml`, `swagger.xml`, `smtp-wire.xml` and `private-capacity.xml`. Two failures are policy expectation probes with the disputed interpretation described below; one confirms the Swagger CSP defect, and one confirms a hidden private-campaign audience ceiling.
- Historical ledger: 81/81 applied and verified on a clean database. Consolidated schema: all 26 migrations applied independently. Restricted-role startup, health and readiness returned 200.
- Independent upgrade probe preserved explicitly shared and private owner-lead states across the historical privacy transition. Transaction rollback preserved prior records. Runtime CREATE TABLE and reservation DELETE were denied; all public runtime tables had forced RLS. See `database-probe.log`.
- First independent upgrade attempt had a fixture missing required `organizations.slug`; the qualification fixture was corrected and rerun. This was not an application defect; original failure evidence is retained.

## Confirmed findings and recommended repair order

### Q1 — Global request quota can deny health checks and ordinary shared-client traffic (high operational impact)

`backend/src/forge_backend/main.py:305` invokes `enforce_rate_limit` for every HTTP request. `core/request_security.py:29` keys by client host; `core/config.py:30` defaults to 120 per minute. Independent requests 1–120 to `/health` succeed and request 121 returns 429. This is an observed availability limitation, including public health/docs traffic, not proof of a provider sending limit. Multiple clients behind one host share the bucket.

Removal target 70 names the API limit, but `docs/REMOVAL-TARGETS-V5.tsv:43` explicitly retains bounded security safeguards. Therefore the failure of the strict no-quota probe is a **policy discrepancy to resolve**, not authorization to remove all abuse controls. Recommend separate operational health handling and a reviewed security-control design consistent with rule 25. Preserve authentication and request security.

### Q2 — Advertised interactive API docs are blocked by their own CSP (medium)

`backend/src/forge_backend/main.py:318` sets `script-src 'self'` for responses. The stock FastAPI `/docs` HTML includes an inline `SwaggerUIBundle` bootstrap and external CDN assets, neither allowed by that policy. The independent `test_documented_swagger_ui_can_execute_its_bootstrap` fails on the actual returned page/header. The Windows guide advertises this UI. Recommend serving compatible local documentation assets with an appropriately scoped nonce/hash policy; do not broadly weaken application CSP. This result is an HTML/header incompatibility proof, not a screenshot-based browser run.

### Q3 — API response and authentication contracts are incomplete (high frontend impact)

The generated spec exactly matches the release: **207 paths, 223 operations, 105 schemas**. All schema references resolve and operation IDs are unique. However, **215 operations declare an empty JSON schema for HTTP 200**, and there are **zero OpenAPI security schemes or operation security declarations**. Examples include `api/auth_router.py:103` (`/auth/me`) and `api/phone_router.py:62` (`/phone/devices`); handlers return untyped dictionaries. See the complete operation inventory in `logs/api-contract.json` and gaps in `logs/api-gaps.json`.

These facts do not imply unauthenticated access: actual authentication is implemented by dependencies and covered by tests. They do mean a generated frontend client cannot infer most successful response fields or auth requirements from OpenAPI alone. The route sweep uses an empty simulated database and often exercises missing-row errors, so it is not end-to-end success validation of all 223 operations. Recommend explicit response models and security documentation, followed by success/error contract tests against migrated PostgreSQL. No APIs or frontend were invented here.

### Q4 — Mailbox synchronization lock registry never evicts entries (medium, long-lived process)

`backend/src/forge_backend/services/inbound_sync.py:58`–65 stores a strong reference for every mailbox ID. No removal site exists. An isolated probe of 10,000 distinct synthetic IDs leaves 10,000 locks after returned references are dropped and garbage collection runs (`memory-probe.log`). Growth is proportional to lifetime distinct IDs, not each polling cycle. Production memory pressure was not measured. Recommend safe lifecycle cleanup that does not replace a lock while waiters exist; test create/delete churn and overlapping sync.

### Q5 — Duplicate call phone-key implementation (low maintenance risk)

Identical function bodies exist at `api/live_router.py:143` (`_phone_key`) and `api/router.py:1546` (`_native_call_phone_key`). Both normalize a call-control phone identity. Consolidate under the owning team's approved handoff when repairs are authorized. Another identical body occurs in two email validators at `router.py:115` and `router.py:785`; this is duplicated validation, not a duplicate route override. No duplicate top-level Python definitions or syntax errors were found by the structural scan.

### Q6 — Fixed upload ceilings constrain large-document qualification (policy question)

`core/config.py:14` and `core/config.py:82` impose a non-increasable 48 MiB ceiling; a 49 MiB configured value fails validation. Scanner intake and attachment routes also enforce byte limits (`api/scanner_router.py:761`, `api/router.py:3029`). Native image/page limits are additional resource controls. The probe does not allocate a large upload; it proves configuration rejection.

Target 73 names upload limits, while `docs/REMOVAL-TARGETS-V5.tsv:45` retains parser/ZIP resource safeguards. Do not call all such safeguards unnecessary or remove safe ZIP protections. The unresolved business question is whether legitimate large statements must be supported by streaming/chunking/configurable budgets. Test the chosen maximum with real multi-page statements before claiming large-file support.

### Q7 — Private campaigns have a hidden 99-group ceiling even on an empty provider (high business impact)

`services/private_schedule_store.py:24` fixes the folder budget at 200 records. `_required_remaining_records` at line 136 reserves two records per pending group plus a stop record; `_put` at line 160 adds another creation record. A fresh campaign therefore requires `2 + 2*N <= 200`, allowing 99 groups but refusing 100 before any provider write. The independent simulated-IMAP boundary test passes at 99 and fails at 100 with HTTP 409, even though the provider folder is empty and available. `api/private_campaign_router.py:30` exposes no corresponding audience maximum, so this is also an undocumented contract limit.

The ledger protects unknown-outcome and privacy integrity, which must remain. However, its fixed total creates a sending restriction and eventual maintenance dependency, unlike a real provider rejection. No automated compaction path was found in this module. Recommend a reviewed provider-only paginated/compacted ledger design with safe revision retention and recovery, then test 100+ groups, churn, stop/resume and crashes. Do not simply delete the safety check or persist private content in CRM to make the test pass. This is distinct from the disputed generic resource controls Q1/Q6.

## Security findings

No confirmed new cross-tenant data leak or authentication bypass was established in this qualification. That is not proof of absence. The dedicated migrated-schema tests, account tests and personal-mail tests provide bounded automated evidence; historical production copies, backups and external browser storage were not accessible or audited.

`npm audit` reported zero known advisories for the installed WhatsApp dependency graph. `pip-audit` reported 14 advisory entries across two packages, with duplicate IDs: environment pip 25.0.1 and locked test dependency pytest 8.4.2. See `logs/python-audit.json`; these are packaging/test-tool findings, not demonstrated runtime vulnerabilities. The raw 14 entries include duplicate advisory IDs: six distinct pip IDs and one pytest ID. Pip was supplied by the venv, not by application requirements. Pytest 8.4.2 is pinned in `backend/requirements-test.lock:871`, and `backend/pyproject.toml` restricts pytest to <9, while the reported fixed version is 9.0.3. Recommend a separately tested tooling update. No exploit work or application dependency changes were performed.

## Suspected issues and unproven limits

- `services/live_events.py:257` schedules a task for every engine event without a bounded admission queue. Completed tasks are discarded; this is not a demonstrated permanent leak. A sustained slow-database/event-storm load test is still needed.
- `services/live_events.py:59` documents a single-process hub; bridge registries and private scheduler state are also process-local. Multi-process deployment correctness was not established. Do not extrapolate single-process tests to multiple backend workers.
- Native `BluetoothDiagnosticService.cs:42` discovers already-paired devices, and `PhoneLinkPlanner.cs` describes attachment to an already-paired preferred phone. No `PairAsync` invocation was found. Unattended first-time OS pairing is not established; distinguish it from automatic reconnection/association.
- PhoneEngine holds one HFP connection and serializes profile work. Multiple detected devices do not prove simultaneous live calls on two handsets or zero-latency switching. Physical tests must establish supported behavior.
- Migration bootstrap validates version membership, not checksums of already-applied SQL. Tampered historical ledgers or every previously deployed schema variant were not qualified. Only the supplied migration chain and the explicitly seeded privacy transition were tested.
- Source-marker searches include exception classes, abstract storage methods and cleanup exception handlers. These are not automatically fake functions. No exhaustive proof of zero dead code or zero temporary semantic workarounds is claimed.

## Coverage and audit boundaries

`COVERAGE-CHECKLIST.md` maps every requested feature area and all 30 retained rule groups to evidence and remaining work. `logs/source-inventory.json` covers 378 code/configuration files with hashes and line counts, syntax checks and duplicate-body candidates. Structural inventory is not a claim of line-by-line semantic review of every engine. Manual review focused on sending/reservations, mailbox privacy/sync, phone relay/routing/history, account/lead access, scanner intake, launcher, migrations, and API generation. Automated coverage and executed test IDs identify further exercised code. Statement coverage is 86.17% and branch coverage is 75.16%. Private schedule storage (14.15% combined), private campaigns (16.50%) and private campaign routes (30.19%) need substantial additional failure/restart coverage; these are material privacy/sending gaps even though the baseline passes.

A complete semantic audit of every path, all 50 removal targets, all 223 operation outcomes, every upgrade state, and sustained load behavior is **not established** by this run. The historical reports' blanket cleanliness and 30/30 wording should not be treated as stronger evidence than the detailed checks. Untested or partially tested items remain visible; they are not silently converted to passes.

## Ranked repair plan

1. Q7: remove the hidden private-campaign capacity bottleneck through a privacy-preserving ledger design, with crash/unknown-outcome tests.
2. Q3: define response/auth contracts and cover successful operations on the migrated schema before frontend integration.
3. Q1: resolve global quota/health availability without discarding approved request security.
4. Q2: make the advertised docs usable under a scoped CSP.
5. Q4: bound mailbox lock lifetime safely; add churn/concurrency tests.
6. Q6: resolve large-statement capacity requirements with bounded processing; preserve ZIP safety.
7. Q5 and tooling advisories: consolidate duplicated normalization under ownership handoff and test supported dependency updates.

## Physical and production readiness

Use `WINDOWS-LIVE-TESTING.md` for exact local setup, controlled calls/SMS/email/campaigns, real statements, pairing, reconnect, launcher and WhatsApp checks, expected outcomes and failure diagnostics. All such live checks remain unperformed here. No production readiness or deployment approval is given. Prioritize the private-campaign cap, API contract/doc repairs and operational limits, then lock lifecycle and duplicated normalization, while preserving approved privacy, opt-outs, truthful provider outcomes and duplicate-job protection.
