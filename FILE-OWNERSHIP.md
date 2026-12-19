# Exclusive file ownership

The machine-readable [tools/ai-file-ownership.json](tools/ai-file-ownership.json) is the exact allowlist. A path may belong to only one branch. The checker denies a file that another branch's exact path or prefix also matches. `phone-engine/` and `backend/tests/test_chatgpt_` stay on `chatgpt-repairs`. `backend/tests/test_grok_` stays on `grok-repairs`. `grok-phone-repairs` has no prefix.

This proposal is inactive until the owner commits these two files onto protected `aurora-ai-integration`. The ownership job reads the allowlist from that base, not from this pull request. Do not disable the check, dismiss it, admin-merge this pull request, or self-approve it.

## chatgpt-repairs

Unchanged phone, bridge, session, account, and `phone-engine/` ownership, plus only these additions for the eight phone-side regression failures:

- `backend/src/forge_backend/core/config.py`
- `backend/tests/test_failure_paths.py`
- `backend/tests/test_master10_backend.py`
- `backend/tests/test_startup_and_concurrency.py`
- `backend/tests/test_strict_services.py`

`test_phone_engine_repairs.py` was already on this list. Do not restore house-bridge behavior or weaken rule 25. Do not edit `EngineHost.cs` to chase `test_shared_routing_state_is_guarded_by_the_state_lock` while `grok-phone-repairs` commits `08df910` and `619f942` are the only unmerged edits there; those commits are not transferred by this proposal.

## grok-repairs

Unchanged mail, campaign, and provider ownership, plus the fourteen test files that contain the 46 assigned failures. Two WhatsApp cases inside `test_auto_send_cascade.py` stay unmodified. Do not restore `role_permissions`, `permissions`, `Permission`, `SendingPolicy`, `get_policy`, `check_send_allowed`, or feature gates. Preserve retained rules, including rules 4, 6, 8, 23, 27, and 28.

These sources stay locked and are not granted here: `auto_send_cascade.py`, `campaign_engine.py`, `inbound_sync.py`, `ui_router.py`, migrations, and CI.

## grok-phone-repairs

Only these four paths:

- `backend/src/forge_backend/api/router.py`
- `backend/src/forge_backend/services/sending_policy.py`
- `backend/tests/test_routes_communications.py`
- `desktop-launcher/launch.py`

Scope is call actions, hold, DTMF, hangup, manual SMS, incoming correlation, and the local launcher restart. No email, WhatsApp, or campaign business logic. Do not restore removed policy symbols. The one communications failure in this set is `test_productivity_aggregates_events_and_call_time_per_operator`.

## Still locked (11 of the 66)

WhatsApp, postponed, 9: `backend/tests/test_rep_bridges_and_controls.py` (7, including the legacy house-token relay case) and the two WhatsApp cases in `test_auto_send_cascade.py` (that file is otherwise Grok's; those two cases are not to be edited).

Scanner, postponed, 2: `backend/tests/test_scanner_export22.py` and `backend/tests/test_scanner_intake_end_to_end.py`.

Count: 8 ChatGPT phone tests + 1 already-owned ChatGPT phone test + 1 grok-phone communications test + 46 grok-repairs tests + 9 WhatsApp + 2 scanner = 66. The already-owned ChatGPT phone test is not a new grant.
