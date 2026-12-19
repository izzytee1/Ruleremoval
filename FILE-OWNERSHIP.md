# Exclusive file ownership

The machine-readable [tools/ai-file-ownership.json](tools/ai-file-ownership.json) is the exact allowlist. `chatgpt-repairs` owns listed phone/bridge/session/account files and `phone-engine/`. `grok-repairs` owns listed mail, email-campaign and provider files. `grok-phone-repairs` owns only the four exact paths in its own key. ChatGPT may add tests prefixed `test_chatgpt_`. Grok mail work may add tests prefixed `test_grok_`. `grok-phone-repairs` has no prefix: a `test_grok_` or `test_chatgpt_` name would also match another owner, and the checker denies every shared path. All other files stay locked shared, including `inbound_sync.py`, `auto_send_cascade.py`, `campaign_engine.py`, `campaign_schedule.py`, `mailbox_access.py`, `lead_access.py`, `outbound_reservations.py`, shared tests/fixtures, database migrations, dependencies, CI, this file, the ownership checker, and approved rules.

To change a shared file: document the required change and tests in the PR or issue, let the integration maintainer grant the file exclusively to one branch in the allowlist (remove any other owner first), synchronize both branches from the updated integration head, then edit. If work overlaps, finish/review one task before transferring ownership. Never resolve overlapping code by blindly accepting either side. The PR check reads the allowlist from the trusted base commit; worker branches cannot modify it. This check is not a substitute for branch protection or human review.

## Proposed temporary handoff (not effective on this branch)

Assign these exact paths only to `grok-phone-repairs`, and do not add them to `chatgpt-repairs` or `grok-repairs`:

- `backend/src/forge_backend/api/router.py`
- `backend/src/forge_backend/services/sending_policy.py`
- `backend/tests/test_routes_communications.py`
- `desktop-launcher/launch.py`

Inside those files, only incoming and outgoing call actions, hold/DTMF/hangup, manual SMS, incoming native correlation, and the local launcher/PhoneEngine restart lifecycle may change. No email, WhatsApp, or campaign business-logic edits. No new secrets and no auth bypass.

`phone-engine/` stays on `chatgpt-repairs`. Commits `08df910` and `619f942` on `grok-phone-repairs` touch that prefix; this proposal does not take them. A pull request from the current `grok-phone-repairs` tip still fails the ownership check on `phone-engine/` until that prefix is merged through the ChatGPT branch or a later exclusive transfer removes it from ChatGPT first.

`inbound_sync.py`, `campaign_engine.py`, `auto_send_cascade.py`, shared RLS tests, and every other unlisted path stay locked.

This proposal becomes effective only when the owner places this allowlist on the protected integration base. The ownership job loads `tools/ai-file-ownership.json` and `tools/check-ai-file-ownership.py` from that base, not from the pull request. Do not disable the check, do not dismiss it, do not admin-merge this pull request, and do not self-approve it.
