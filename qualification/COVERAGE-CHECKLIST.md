# Coverage checklist

All 30 groups are individually indexed below. PASS evidence means the listed automated cases passed, not that every clause is certified. All rule groups remain PARTIAL at system qualification level where the stated remaining work applies. Counts overlap between groups. This does not reproduce a blanket 30/30 certification.

| # | Approved group | Automated evidence | Remaining qualification |
|---|---|---|---|
| 1 | Username/password login | 39/39 selected cases passed; PARTIAL overall | Synthetic identity only |
| 2 | Signed sessions and ordinary expiry | 45/45 selected cases passed; PARTIAL overall | No multi-day soak |
| 3 | Logout ends access | 4/4 selected cases passed; PARTIAL overall | No browser session integration |
| 4 | Ben-only rep administration | 23/23 selected cases passed; PARTIAL overall | Synthetic owner; no real Ben identity used |
| 5 | Unique accounts | 6/6 selected cases passed; PARTIAL overall | Concurrent signup behavior limited to existing suite |
| 6 | Deactivation revokes access | 15/15 selected cases passed; PARTIAL overall | Synthetic account lifecycle |
| 7 | Owner work-account switch and return | 9/9 selected cases passed; PARTIAL overall | No frontend one-click verification |
| 8 | Default shared and owner privacy | 19/19 selected cases passed; PARTIAL overall | Seeded privacy upgrade also passed; no production migration audit |
| 9 | Live phones associated with authenticated rep | 20/20 selected cases passed; PARTIAL overall | Physical pairing/grouping pending |
| 10 | Automatic local PhoneEngine token | 20/20 selected cases passed; PARTIAL overall | Windows unit suite passed; physical launch pending |
| 11 | Detection and disconnect cleanup | 24/24 selected cases passed; PARTIAL overall | Physical Bluetooth pending |
| 12 | Selected phone routing | 32/32 selected cases passed; PARTIAL overall | Physical selected handset pending |
| 13 | Truthful results and independent actions | 20/20 selected cases passed; PARTIAL overall | Real carrier/provider outcomes pending |
| 14 | WhatsApp connection authentication | 9/9 selected cases passed; PARTIAL overall | Actual authenticated provider session pending |
| 15 | WhatsApp normal linking | 5/5 selected cases passed; PARTIAL overall | WhatsApp 10 tests also pass; QR scan pending |
| 16 | Exact company-domain sharing | 3/3 selected cases passed; PARTIAL overall | Five independent domain boundary probes also pass |
| 17 | Personal mail default-off and provider-only privacy | 24/24 selected cases passed; PARTIAL overall | Historical backups/browser persistence and live-provider consent flows untested |
| 18 | Secure mail connections | 66/66 selected cases passed; PARTIAL overall | Live provider TLS/authentication pending |
| 19 | SMS opt-outs | 27/27 selected cases passed; PARTIAL overall | Controlled live SMS pending |
| 20 | Email unsubscribe | 60/60 selected cases passed; PARTIAL overall | Live provider unsubscribe pending |
| 21 | Individual Start/Pause/Resume/Stop | 58/58 selected cases passed; PARTIAL overall | Live interrupted campaigns pending |
| 22 | Selected schedules and intervals | 48/48 selected cases passed; PARTIAL overall | Long-duration clock changes not exhaustively tested |
| 23 | Same queued job cannot execute twice | 14/14 selected cases passed; PARTIAL overall | Real provider crash ambiguity still requires reconciliation |
| 24 | Fixed and round-robin phone selection | 11/11 selected cases passed; PARTIAL overall | Physical multi-phone behavior pending |
| 25 | Website/API request security | 16/16 selected cases passed; PARTIAL overall | CSP docs defect and quota policy finding remain |
| 26 | Safe ZIP extraction | 23/23 selected cases passed; PARTIAL overall | Not exhaustive malformed archive fuzzing |
| 27 | Timeouts do not block unrelated attempts | 37/37 selected cases passed; PARTIAL overall | Mailbox lock retention finding; live reconnect pending |
| 28 | Correct duplicate lead identity | 17/17 selected cases passed; PARTIAL overall | No production dataset |
| 29 | Identical document detection | 21/21 selected cases passed; PARTIAL overall | Real statements pending |
| 30 | Incoming history preserves independent rows | 64/64 selected cases passed; PARTIAL overall | Physical device histories pending |

## Business feature checklist

| Requested area | Evidence | Limit |
|---|---|---|
| SMTP authentication, sending, rejection vs unknown, accepted vs sent, drafts, retries | email-focused, business-focused, regression; SMTP diagnostics and sent-evidence tests | Simulated providers only |
| IMAP sync, attachments, folders, threads | mail/inbound/private-mail regression suites | No live mailbox or long-running sync soak |
| Email blasting, same-lead To/BCC, opt-outs, interruptions, concurrent sends | email_campaigns, auto_send_cascade, backend_continuation, reservations | No live blast; native provider acceptance not delivery |
| Sending caps/cooldowns/approval | send_limits_end_to_end and source audit | Confirmed private 99-group cap Q7; HTTP rate/upload policy questions Q1/Q6; no new restrictions added |
| Pairing, connect/disconnect/reconnect, calls/SMS, multi-phone, switching, shared access | Windows 221; backend phone, routing, recovery and history suites | Physical devices and simultaneous handset behavior pending |
| SMS campaigns and cross-device history isolation | campaign/phone history regression; Windows unit tests | Live carrier pending |
| Ben/rep accounts, lifecycle, switching, privacy | authentication, account settings, account contract and privacy suites | No production Ben account; frontend absent |
| Invitations | account test explicitly rejects removed invitation path | Removed behavior must not be restored merely to satisfy feature list |
| Leads CRUD/search/import/export/contact/history | lead route, identity, workbook, shared-sheet and history suites | No production dataset or full-scale soak |
| PDF/native OCR/bank extraction/deposit/balance calculations | scanner suites and six native OCR cases in local full regression | Synthetic inputs; real bank diversity pending |
| Scanner corrections, previous results, duplicates/corruption/large files | scanner control/commit/intake/native suites | Resource limits retained; very large/long real statements unqualified |
| Launcher/install/DB readiness/restart/config | instance launcher/startup tests; restricted-runtime probes | Physical Windows installation/crash recovery pending |
| WhatsApp | 10 Node tests plus backend relay tests | QR/provider linking pending |
| Voice | seven helper tests plus backend voice suites | Microphone, speech quality, model download/provider calls untested |
| Remaining modules | structural inventory and per-file coverage | Structural scan is not complete semantic review |
| 81 historical migrations; clean install; upgrades | clean ledger, 26 consolidated scripts, seeded privacy upgrade, dedicated PostgreSQL tests | Every deployed upgrade state not established |
| Restricted role, transaction integrity/concurrency | database-probe and postgres regression | No production backup/restore rehearsal |
| 207 paths/223 operations/105 schemas | exact release match, resolvable refs, unique IDs, existing route matrix | 215 untyped success contracts; complete behavioral matrix absent |
| Security/performance | RLS/auth/privacy suites; dependency audit; coverage; lock-retention probe | No exhaustive security review, sustained load or multi-process test |
| Source cleanliness/duplicates/dead code | 378-file inventory, AST parse/definition and body comparisons | Duplicate normalizers confirmed; no claim of zero dead code |
| Production readiness | Not assessed | No deployment, production data or live communications |

## Original 50 removal targets

The controlling inventory includes exceptions/dependencies, notably target 68. No restriction was restored. The following is an explicit completion ledger, not a copied historical PASS claim. Every target needs full source-to-rule review before a blanket removal certification.

| Target | Wording | Independent disposition |
|---|---|---|
| 04 | Idle session timeout [Identity] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 05 | Active organization and membership [Identity] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 06 | Owner and representative role consistency [Identity] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 09 | Invitation and password reset lifecycle [Identity] | Removed invitations covered by account tests; no restoration |
| 11 | Legacy and Supabase authentication paths [Identity] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 12 | 19 named member feature gates [Identity] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 13 | Legacy permission matrix tables [Identity] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 14 | Organization/member permission JSON [Identity] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 15 | Organization row isolation [Privacy] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 20 | Active rep assignment and lead ownership checks [Privacy] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 21 | Permanent bridge key registration [Phone / WhatsApp] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 22 | Manual bridge token registration UI [Phone / WhatsApp] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 23 | Registered key cannot move between users without disconnect [Phone / WhatsApp] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 24 | Manual remove/revoke bridge endpoint [Phone / WhatsApp] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 25 | Replace existing WhatsApp registration [Phone / WhatsApp] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 26 | House bridge organization and legacy exception [Phone / WhatsApp] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 29 | Per-command registered key revalidation [Phone / WhatsApp] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 30 | Per-event registered key revalidation [Phone / WhatsApp] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 31 | Replaced socket frame rejection [Phone / WhatsApp] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 33 | Inventory expiry and malformed device validation [Phone / WhatsApp] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 35 | Connection ID tied to bridge owner [Phone / WhatsApp] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 41 | Exact enabled sender lookup [Email] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 44 | Private attachments blocked for current upload implementation [Email] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 46 | Private mailbox excluded from campaigns [Email] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 47 | Legacy mailbox grants and rep sending controls [Email] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 48 | Required outgoing message idempotency key [Sending] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 49 | Durable exact-operation reservation [Sending] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 50 | Unresolved manual attempt blocks later messages [Sending] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 51 | Private email process-memory resend protection [Sending] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 52 | Frontend retained email send reference [Sending] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 53 | Frontend overlapping send/save prevention [Sending] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 54 | Reply and saved draft mailbox locked [Sending] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 55 | Organization-wide dispatch lock [Sending] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 56 | Organization-wide pause [Sending] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 59 | Invalid email suppression [Sending] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 60 | Campaign owner and sender authorization rechecks [Campaign] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 64 | Automated uncertain outcome pause [Campaign] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 65 | Campaign audience duplicate destination constraint [Campaign] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 66 | Campaign retry scheduling and max retry rule [Campaign] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 68 | Grouped company emails and BCC eligibility [Campaign] — USER CORRECTION: KEEP automatic same-lead To/BCC grouping; remove only obsolete extra eligibility restrictions unrelated to consent, audience, account security, scheduling or valid group membership. Do not remove grouping. | Same-lead BCC covered by passing campaign/cascade tests; live headers pending |
| 69 | Legacy campaign quotas/windows/cooldowns/blast approval [Campaign] | Existing suites pass but independent 100-group private campaign probe fails (Q7); live behavior pending |
| 70 | API request rate limit [Technical] | Observed 120/min quota; historical security dependency retained; Q1 policy review |
| 72 | PostgreSQL outbound transaction requirement [Technical] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 73 | Upload size limit [Technical] | Observed fixed 48 MiB ceiling; historical ZIP/parser dependency retained; Q6 policy review |
| 75 | Scanner allowed file types [Technical] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 76 | Scanner workflow state and review eligibility [Technical] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 77 | Scanner actor checks [Technical] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 78 | AI provider cooldown [Technical] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 79 | IMAP fetch window and folder cap [Technical] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
| 81 | Lead financial field protection [Technical] | Partial: relevant baseline regressions executed; no independent complete target disposition certified |
