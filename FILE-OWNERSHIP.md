# Exclusive file ownership

The machine-readable [tools/ai-file-ownership.json](tools/ai-file-ownership.json) is the exact allowlist. A path may belong to only one branch. The checker denies a file that another branch's exact path or prefix also matches. `phone-engine/`, `wa-engine/`, and `backend/tests/test_chatgpt_` stay on `chatgpt-repairs`. `backend/scanner_engine/`, `backend/tests/scanner_engine/`, and `backend/tests/test_grok_` stay on `grok-repairs`. `grok-phone-repairs` has no prefix.

`aurora-ownership-phone-handoff` is the ownership handoff branch for metadata-only allowlist updates, and `aurora-ownership-shared-files` is the authorized shared-file ownership and backend startup/mail-sync remediation branch. Worker branches are always checked against the protected-base allowlist. Do not disable the ownership, backend, phone, or WhatsApp checks, and do not admin-merge or self-approve.

## chatgpt-repairs

Phone, bridge, WhatsApp, session, account, `phone-engine/`, and `wa-engine/` ownership, including:
- `backend/src/forge_backend/core/config.py`
- `backend/src/forge_backend/api/wa_router.py`
- `backend/src/forge_backend/services/wa_engine.py`
- `backend/src/forge_backend/services/wa_relay.py`
- `backend/src/forge_backend/services/whatsapp_enrichment.py`
- `backend/src/forge_backend/services/aurora_lead_history.py`
- `backend/tests/test_failure_paths.py`, `test_master10_backend.py`, `test_rep_bridges_and_controls.py`, `test_startup_and_concurrency.py`, `test_strict_services.py`, `test_wa_relay.py`
- Prefixes: `phone-engine/`, `wa-engine/`, `backend/tests/test_chatgpt_`

## grok-repairs

Mail, email-campaign, provider, scanner (`backend/scanner_engine/`, `backend/tests/scanner_engine/`, `scanner_*.py`, `test_scanner_*.py`, `test_team_phone_scanner_access.py`), and the assigned regression test files (`test_auto_send_cascade.py`, `test_auth_rls.py`, `test_master22_scale.py`, `test_iphonelink17_database.py`, `test_lead_scoring.py`, `test_master08_reliability.py`, `test_master15_registry.py`, `test_master17_read.py`, `test_master18_activity_assignment.py`, `test_master20_registry.py`, `test_master22_lead_management.py`, `test_object_storage_and_database.py`, `test_sol01_contacts.py`, `test_voice_command.py`). Do not restore removed `role_permissions`, `permissions`, `Permission`, `SendingPolicy`, `get_policy`, `check_send_allowed`, or feature gates. Preserve retained rules, including rules 4, 6, 8, 23, 27, and 28.

Exclusive shared-file assignments added to `grok-repairs`: `backend/src/forge_backend/main.py`, `backend/src/forge_backend/services/inbound_sync.py`, `backend/tests/test_inbound_sync.py`, and `desktop-launcher/launch.py`.

Previously unowned files assigned exclusively during the MASTER repair: `ui_router.py`, `voice_agent_router.py`, `lead_scoring_router.py`, `openapi_contracts.py`, `docs_ui.py`, and `docs_assets/` to `grok-repairs`; `key_pool_router.py` and `cascade_router.py` to `chatgpt-repairs`.

Exclusive phone/campaign assignments added to `chatgpt-repairs`: `backend/src/forge_backend/services/campaign_engine.py`, `backend/src/forge_backend/api/router.py`, `backend/src/forge_backend/services/sending_policy.py`, and `backend/tests/test_routes_communications.py`.

Remaining shared sources stay locked: `auto_send_cascade.py`, migrations, and CI.

## grok-phone-repairs

Retired after its two PhoneEngine commits were transferred to `chatgpt-repairs`. Allowlist is now empty (`exact: []`, `prefixes: []`); its prior paths were reassigned exclusively to `chatgpt-repairs` (`router.py`, `sending_policy.py`, `test_routes_communications.py`) and `grok-repairs` (`desktop-launcher/launch.py`).
