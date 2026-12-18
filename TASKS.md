# Assigned development tasks

| ID | Owner | Priority and scope | Status |
|---|---|---|---|
| C-01 | ChatGPT | Calling/Bluetooth bridge, selected handset, native acknowledgment, history and SMS | Ready; simulated tests only |
| C-02 | ChatGPT | Backend startup/session stability and shared access | Audit first; shared-file handoff required for edits outside allowlist |
| G-01 | Grok | Email SMTP/IMAP auto-config, multiple accounts, continuous sync, sender selection | Ready; simulate providers |
| G-02 | Grok | Email campaign workers, scheduler, opt-outs, BCC, duplicate prevention and pause/resume | Ready; shared-file handoff required outside allowlist |
| G-03 | Grok | Independent review of ChatGPT changes and regression evidence (read only) | Ready |
| C-03 | ChatGPT | Independent review of Grok changes and integration qualification | Ready; no direct production edits |

Postpone WhatsApp, scanner, frontend and unrelated failures. Do not redo completed V6 repairs. If a task needs a locked shared file, record exact path, bug, proposed change and needed tests in the issue/PR discussion; do not edit it until exclusive ownership is granted on the integration branch. Each worker must keep its own task status in its PR description.
