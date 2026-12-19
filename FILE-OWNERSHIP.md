# Exclusive file ownership

The machine-readable [tools/ai-file-ownership.json](tools/ai-file-ownership.json) is the exact allowlist. A path belongs to one branch only. The checker denies a file when another branch's exact path or prefix also matches.

`chatgpt-repairs` owns backend phone, bridge, session, and account files, `backend/tests/test_chatgpt_`, and the phone regression tests named below. It does not own `phone-engine/`.

`grok-repairs` owns mail, campaign, provider, and the non-phone regression sources and tests named below, plus `backend/tests/test_grok_`.

`grok-phone-repairs` owns only `phone-engine/`.

Do not restore `role_permissions`, `permissions`, `Permission`, `SendingPolicy`, `get_policy`, `check_send_allowed`, feature gates, or house-bridge behavior. Preserve all 30 retained rule groups, including rules 4, 6, 8, 23, 25, 27, and 28. `wa-engine/` is not granted. Do not change WhatsApp product behavior; the two WhatsApp cases inside `test_auto_send_cascade.py` stay as they are.

## 66 regression IDs

ChatGPT, 16:

- `tests/test_routes_communications.py::test_productivity_aggregates_events_and_call_time_per_operator`
- `tests/test_phone_engine_repairs.py::test_shared_routing_state_is_guarded_by_the_state_lock`
- `tests/test_failure_paths.py::test_a_query_whose_values_are_all_empty_adds_no_query_string`
- `tests/test_master10_backend.py::test_private_config_is_not_loaded_by_tests`
- `tests/test_startup_and_concurrency.py::test_the_default_backend_port_avoids_the_phone_engine_port`
- `tests/test_strict_services.py::test_settings_validators_and_origins`
- `tests/test_strict_services.py::test_phone_token_loading_and_request_errors`
- `tests/test_strict_services.py::test_campaign_engine_device_and_failure_paths`
- `tests/test_strict_services.py::test_campaign_enqueue_early_branches`
- `tests/test_rep_bridges_and_controls.py::test_wa_request_goes_through_the_reps_own_bridge`
- `tests/test_rep_bridges_and_controls.py::test_a_whatsapp_blast_goes_out_from_the_owners_own_whatsapp`
- `tests/test_rep_bridges_and_controls.py::test_a_whatsapp_blast_waits_while_the_owners_whatsapp_is_offline`
- `tests/test_rep_bridges_and_controls.py::test_owner_sends_from_a_reps_own_whatsapp`
- `tests/test_rep_bridges_and_controls.py::test_optout_added_after_queueing_blocks_whatsapp_dispatch`
- `tests/test_rep_bridges_and_controls.py::test_queued_campaign_rechecks_owner_and_recipient_before_provider[inactive_membership]`
- `tests/test_rep_bridges_and_controls.py::test_phone_relay_refuses_legacy_house_token`

`grok-phone-repairs`, native `phone-engine/` only. It does not own one of the 66 Python IDs. `test_shared_routing_state_is_guarded_by_the_state_lock` reads `EngineHost.cs`; that source is this branch, and the Python test stays on `chatgpt-repairs`.

`grok-repairs`, 50:

- `tests/postgres/test_auth_rls.py` — 6
- `tests/postgres/test_master22_scale.py` — 1
- `tests/test_auto_send_cascade.py` — 15, including the two WhatsApp cases that stay unmodified
- `tests/test_iphonelink17_database.py` — 2
- `tests/test_lead_scoring.py` — 2
- `tests/test_master08_reliability.py` — 2
- `tests/test_master15_registry.py` — 2
- `tests/test_master17_read.py` — 6
- `tests/test_master18_activity_assignment.py` — 5
- `tests/test_master20_registry.py` — 1
- `tests/test_master22_lead_management.py` — 3
- `tests/test_object_storage_and_database.py` — 1
- `tests/test_sol01_contacts.py` — 1
- `tests/test_voice_command.py` — 1
- `tests/test_scanner_export22.py` — 1
- `tests/test_scanner_intake_end_to_end.py` — 1

16 + 50 = 66. Sources granted with those tests are `router.py`, `ui_router.py`, `cascade_router.py`, `lead_scoring_router.py`, `voice_agent_router.py`, `scanner_router.py`, `auto_send_cascade.py`, `campaign_engine.py`, `lead_access.py`, `lead_identity.py`, and `scanner_intake.py` on `grok-repairs`, and `core/config.py` on `chatgpt-repairs`. `sending_policy.py`, migrations, CI, and `wa-engine/` stay locked.
