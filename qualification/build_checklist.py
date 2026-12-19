"""Generate an evidence index from completed JUnit; no inferred blanket passes."""
import json,re,xml.etree.ElementTree as ET
from pathlib import Path
root=Path(__file__).resolve().parent
xml=ET.parse(root/'logs/regression.xml')
cases=list(xml.iter('testcase'))
def case_id(c):return c.get('classname','')+'::'+c.get('name','')
rows=[{'id':case_id(c),'seconds':float(c.get('time','0')),'result':'failed' if c.find('failure') is not None or c.find('error') is not None else 'skipped' if c.find('skipped') is not None else 'passed'} for c in cases]
(root/'logs/test-index.json').write_text(json.dumps(rows,indent=2))
rules=[
('Username/password login','test_authentication','Synthetic identity only'),
('Signed sessions and ordinary expiry','test_authentication|test_account_settings','No multi-day soak'),
('Logout ends access','logout|session_revok','No browser session integration'),
('Ben-only rep administration','test_account_settings|test_rep_bridges_and_controls','Synthetic owner; no real Ben identity used'),
('Unique accounts','duplicate.*(account|user)|test_account_settings','Concurrent signup behavior limited to existing suite'),
('Deactivation revokes access','deactiv|test_account_settings','Synthetic account lifecycle'),
('Owner work-account switch and return','switch|impersonat','No frontend one-click verification'),
('Default shared and owner privacy','test_account_settings|test_continuation_privacy|test_shared_sheet','Seeded privacy upgrade also passed; no production migration audit'),
('Live phones associated with authenticated rep','test_aurora_phone_inventory|test_rep_bridges_and_controls','Physical pairing/grouping pending'),
('Automatic local PhoneEngine token','test_phone_bridge|test_master11_bridge_security','Windows unit suite passed; physical launch pending'),
('Detection and disconnect cleanup','test_phone_relay|test_aurora_phone_inventory','Physical Bluetooth pending'),
('Selected phone routing','test_chatgpt_exact_phone_dispatch|test_chat1_phone_routing','Physical selected handset pending'),
('Truthful results and independent actions','test_sms_sent_evidence|test_chat2_independent_operations|test_smtp_diagnostics','Real carrier/provider outcomes pending'),
('WhatsApp connection authentication','test_wa_relay|test_master11_bridge_security','Actual authenticated provider session pending'),
('WhatsApp normal linking','test_wa_relay','WhatsApp 10 tests also pass; QR scan pending'),
('Exact company-domain sharing','test_member_mailbox_access','Five independent domain boundary probes also pass'),
('Personal mail default-off and provider-only privacy','test_private_provider_mail|test_continuation_privacy|test_member_mailbox_access','Historical backups/browser persistence and live-provider consent flows untested'),
('Secure mail connections','test_smtp_diagnostics|test_mail_connect|test_grok_simulated_mail','Live provider TLS/authentication pending'),
('SMS opt-outs','opt_out|optout|unsubscribe','Controlled live SMS pending'),
('Email unsubscribe','unsubscribe|test_invalid_email','Live provider unsubscribe pending'),
('Individual Start/Pause/Resume/Stop','test_email_campaigns|test_backend_continuation','Live interrupted campaigns pending'),
('Selected schedules and intervals','test_send_limits_end_to_end|test_email_campaigns','Long-duration clock changes not exhaustively tested'),
('Same queued job cannot execute twice','test_reservations|test_chat2_independent_operations','Real provider crash ambiguity still requires reconciliation'),
('Fixed and round-robin phone selection','round_robin|fixed_phone|test_chatgpt_exact_phone_dispatch','Physical multi-phone behavior pending'),
('Website/API request security','test_master07_security|test_backend_release_security','CSP docs defect and quota policy finding remain'),
('Safe ZIP extraction','test_scanner_manual_ocr|test_intake_limits','Not exhaustive malformed archive fuzzing'),
('Timeouts do not block unrelated attempts','test_grok_shared_startup_and_mail_sync|test_chatgpt_native_recovery|test_phone_relay','Mailbox lock retention finding; live reconnect pending'),
('Correct duplicate lead identity','test_sol01_contacts|test_master20_lead_creation|test_master22_lead_management','No production dataset'),
('Identical document detection','test_scanner_intake_end_to_end|test_scanner_manual_ocr|test_native_ocr','Real statements pending'),
('Incoming history preserves independent rows','test_inbound_sync|test_chatgpt_lead_history','Physical device histories pending'),
]
text=['# Coverage checklist','', 'All 30 groups are individually indexed below. PASS evidence means the listed automated cases passed, not that every clause is certified. All rule groups remain PARTIAL at system qualification level where the stated remaining work applies. Counts overlap between groups. This does not reproduce a blanket 30/30 certification.','', '| # | Approved group | Automated evidence | Remaining qualification |','|---|---|---|---|']
rule_data=[]
for i,(name,pattern,remaining) in enumerate(rules,1):
 matches=[r for r in rows if re.search(pattern,r['id'],re.I)]
 passed=sum(r['result']=='passed' for r in matches)
 status=f'{passed}/{len(matches)} selected cases passed' if matches else 'No matching evidence; unverified'
 text.append(f'| {i} | {name} | {status}; PARTIAL overall | {remaining} |')
 rule_data.append({'group':i,'name':name,'status':'PARTIAL','remaining':remaining,'evidence':matches})
(root/'logs/rule-evidence.json').write_text(json.dumps(rule_data,indent=2))
text+=['','## Business feature checklist','','| Requested area | Evidence | Limit |','|---|---|---|',
'| SMTP authentication, sending, rejection vs unknown, accepted vs sent, drafts, retries | email-focused, business-focused, regression; SMTP diagnostics and sent-evidence tests | Simulated providers only |',
'| IMAP sync, attachments, folders, threads | mail/inbound/private-mail regression suites | No live mailbox or long-running sync soak |',
'| Email blasting, same-lead To/BCC, opt-outs, interruptions, concurrent sends | email_campaigns, auto_send_cascade, backend_continuation, reservations | No live blast; native provider acceptance not delivery |',
'| Sending caps/cooldowns/approval | send_limits_end_to_end and source audit | Confirmed private 99-group cap Q7; HTTP rate/upload policy questions Q1/Q6; no new restrictions added |',
'| Pairing, connect/disconnect/reconnect, calls/SMS, multi-phone, switching, shared access | Windows 221; backend phone, routing, recovery and history suites | Physical devices and simultaneous handset behavior pending |',
'| SMS campaigns and cross-device history isolation | campaign/phone history regression; Windows unit tests | Live carrier pending |',
'| Ben/rep accounts, lifecycle, switching, privacy | authentication, account settings, account contract and privacy suites | No production Ben account; frontend absent |',
'| Invitations | account test explicitly rejects removed invitation path | Removed behavior must not be restored merely to satisfy feature list |',
'| Leads CRUD/search/import/export/contact/history | lead route, identity, workbook, shared-sheet and history suites | No production dataset or full-scale soak |',
'| PDF/native OCR/bank extraction/deposit/balance calculations | scanner suites and six native OCR cases in local full regression | Synthetic inputs; real bank diversity pending |',
'| Scanner corrections, previous results, duplicates/corruption/large files | scanner control/commit/intake/native suites | Resource limits retained; very large/long real statements unqualified |',
'| Launcher/install/DB readiness/restart/config | instance launcher/startup tests; restricted-runtime probes | Physical Windows installation/crash recovery pending |',
'| WhatsApp | 10 Node tests plus backend relay tests | QR/provider linking pending |',
'| Voice | seven helper tests plus backend voice suites | Microphone, speech quality, model download/provider calls untested |',
'| Remaining modules | structural inventory and per-file coverage | Structural scan is not complete semantic review |',
'| 81 historical migrations; clean install; upgrades | clean ledger, 26 consolidated scripts, seeded privacy upgrade, dedicated PostgreSQL tests | Every deployed upgrade state not established |',
'| Restricted role, transaction integrity/concurrency | database-probe and postgres regression | No production backup/restore rehearsal |',
'| 207 paths/223 operations/105 schemas | exact release match, resolvable refs, unique IDs, existing route matrix | 215 untyped success contracts; complete behavioral matrix absent |',
'| Security/performance | RLS/auth/privacy suites; dependency audit; coverage; lock-retention probe | No exhaustive security review, sustained load or multi-process test |',
'| Source cleanliness/duplicates/dead code | 378-file inventory, AST parse/definition and body comparisons | Duplicate normalizers confirmed; no claim of zero dead code |',
'| Production readiness | Not assessed | No deployment, production data or live communications |',
'','## Original 50 removal targets','', 'The controlling inventory includes exceptions/dependencies, notably target 68. No restriction was restored. The following is an explicit completion ledger, not a copied historical PASS claim. Every target needs full source-to-rule review before a blanket removal certification.','', '| Target | Wording | Independent disposition |','|---|---|---|']
inventory=(root.parent/'docs/APPROVED-RULE-INVENTORY.txt').read_text()
section=inventory.split('6. ORIGINAL 50 TARGETS')[1].split('7. ORIGINAL TARGET')[0]
for num,name in re.findall(r'(?m)^(\d+)\. (.+)$',section):
 n=int(num)
 disposition={68:'Same-lead BCC covered by passing campaign/cascade tests; live headers pending',70:'Observed 120/min quota; historical security dependency retained; Q1 policy review',73:'Observed fixed 48 MiB ceiling; historical ZIP/parser dependency retained; Q6 policy review',9:'Removed invitations covered by account tests; no restoration',69:'Existing suites pass but independent 100-group private campaign probe fails (Q7); live behavior pending'}.get(n,'Partial: relevant baseline regressions executed; no independent complete target disposition certified')
 text.append(f'| {num} | {name} | {disposition} |')
(root/'COVERAGE-CHECKLIST.md').write_text('\n'.join(text)+'\n')
