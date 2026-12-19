# Exclusive file ownership

The machine-readable [tools/ai-file-ownership.json](tools/ai-file-ownership.json) is the exact allowlist. A path may belong to only one branch. The checker denies a file that another branch's exact path or prefix also matches. `phone-engine/`, `wa-engine/`, and `backend/tests/test_chatgpt_` stay on `chatgpt-repairs`. `backend/scanner_engine/`, `backend/tests/scanner_engine/`, and `backend/tests/test_grok_` stay on `grok-repairs`. `grok-phone-repairs` has no prefix.

`aurora-ownership-phone-handoff` is the ownership handoff branch for metadata-only allowlist updates. Worker branches are always checked against the protected-base allowlist. Do not disable the ownership, backend, phone, or WhatsApp checks, and do not admin-merge or self-approve.

## chatgpt-repairs

Phone, bridge, WhatsApp, session, account, `phone-engine/`, and `wa-engine/` ownership, including:
- `backend/src/forge_backend/core/config.py`
- `backend/src/forge_backend/api/wa_router.py`
- `backend/src/forge_backend/services/wa_engine.py`
- `backend/src/forge_backend/services/wa_relay.py`
- `backend/src/forge_backend/services/whatsapp_enrichment.py`
- `backend/tests/test_failure_paths.py`, `test_master10_backend.py`, `test_rep_bridges_and_controls.py`, `test_startup_and_concurrency.py`, `test_strict_services.py`, `test_wa_relay.py`
- Prefixes: `phone-engine/`, `wa-engine/`, `backend/tests/test_chatgpt_`

## grok-repairs

Mail, email-campaign, provider, scanner (`backend/scanner_engine/`, `backend/tests/scanner_engine/`, `scanner_*.py`, `test_scanner_*.py`, `test_team_phone_scanner_access.py`), and the assigned regression test files (`test_auto_send_cascade.py`, `test_auth_rls.py`, `test_master22_scale.py`, `test_iphonelink17_database.py`, `test_lead_scoring.py`, `test_master08_reliability.py`, `test_master15_registry.py`, `test_master17_read.py`, `test_master18_activity_assignment.py`, `test_master20_registry.py`, `test_master22_lead_management.py`, `test_object_storage_and_database.py`, `test_sol01_contacts.py`, `test_voice_command.py`). Do not restore removed `role_permissions`, `permissions`, `Permission`, `SendingPolicy`, `get_policy`, `check_send_allowed`, or feature gates. Preserve retained rules, including rules 4, 6, 8, 23, 27, and 28.

Shared sources remain locked: `auto_send_cascade.py`, `campaign_engine.py`, `inbound_sync.py`, `ui_router.py`, migrations, and CI.

## grok-phone-repairs

Only these four paths (no prefix):
- `backend/src/forge_backend/api/router.py`
- `backend/src/forge_backend/services/sending_policy.py`
- `backend/tests/test_routes_communications.py`
- `desktop-launcher/launch.py`
