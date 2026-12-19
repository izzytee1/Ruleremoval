# Exclusive file ownership

The machine-readable [tools/ai-file-ownership.json](tools/ai-file-ownership.json) is the exact allowlist. A path may belong to only one branch. The checker denies a file that another branch's exact path or prefix also matches. `phone-engine/` and `backend/tests/test_chatgpt_` stay on `chatgpt-repairs`. `backend/tests/test_grok_` stays on `grok-repairs`. `grok-phone-repairs` has no prefix.

`aurora-ownership-phone-handoff` is the ownership handoff branch, not a product branch. Until this change is on the protected base, the base checker reports that branch name as unknown. The qualification workflow then applies the same fixed rule without loading a checker from the pull request head: the diff may contain only this file, `tools/ai-file-ownership.json`, `tools/check-ai-file-ownership.py`, and `.github/workflows/qualification.yml`, and the allowlist must stay exclusive. Worker branches are still checked against the protected-base allowlist. This branch receives no CRM path. Do not disable the ownership, backend, phone, or WhatsApp checks, and do not admin-merge or self-approve.

## chatgpt-repairs

Unchanged phone, bridge, session, account, and `phone-engine/` ownership, plus these additions:

- `backend/src/forge_backend/core/config.py` (source for the missing `phone_engine_token` and `phone_engine_url` settings; not itself one of the 66)
- `backend/tests/test_failure_paths.py` (1)
- `backend/tests/test_master10_backend.py` (1)
- `backend/tests/test_startup_and_concurrency.py` (1)
- `backend/tests/test_strict_services.py` (4)

That is 7 of the phone-side failures. `test_phone_engine_repairs.py` was already on this list and holds the 8th (`test_shared_routing_state_is_guarded_by_the_state_lock`). Do not restore house-bridge behavior or weaken rule 25. Do not edit `EngineHost.cs` to chase that lock assertion while `grok-phone-repairs` commits `08df910` and `619f942` are the only unmerged edits there. This proposal does not transfer `phone-engine/`.

## grok-repairs

Unchanged mail, campaign, and provider ownership, plus the fourteen test files that contain the 46 assigned failures. Two WhatsApp cases inside `test_auto_send_cascade.py` stay unmodified. Do not restore `role_permissions`, `permissions`, `Permission`, `SendingPolicy`, `get_policy`, `check_send_allowed`, or feature gates. Preserve retained rules, including rules 4, 6, 8, 23, 27, and 28.

These sources stay locked and are not granted here: `auto_send_cascade.py`, `campaign_engine.py`, `inbound_sync.py`, `ui_router.py`, migrations, and CI. A failure whose only fix is in one of those files remains blocked after this grant.

## grok-phone-repairs

Only these four paths:

- `backend/src/forge_backend/api/router.py`
- `backend/src/forge_backend/services/sending_policy.py`
- `backend/tests/test_routes_communications.py`
- `desktop-launcher/launch.py`

Scope is call actions, hold, DTMF, hangup, manual SMS, incoming correlation, and the local launcher restart. No email, WhatsApp, or campaign business logic. Do not restore removed policy symbols. The one failure in this set is `test_productivity_aggregates_events_and_call_time_per_operator`.

## Still locked (11 of the 66)

WhatsApp, postponed, 9: seven tests in unassigned `backend/tests/test_rep_bridges_and_controls.py` (including the legacy house-token relay case) and two WhatsApp cases inside `test_auto_send_cascade.py`. That cascade file is otherwise on `grok-repairs`; those two cases are not to be edited.

Scanner, postponed, 2: `backend/tests/test_scanner_export22.py` and `backend/tests/test_scanner_intake_end_to_end.py`.

Count: 7 newly granted ChatGPT tests + 1 already-owned ChatGPT test + 1 grok-phone test + 46 grok-repairs tests + 9 WhatsApp + 2 scanner = 66.
