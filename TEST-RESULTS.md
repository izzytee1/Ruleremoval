# Test results and required gates

Baseline evidence: docs/ESSENTIAL-BACKEND-QUALIFICATION-V6.md, docs/ESSENTIAL-BACKEND-FOCUSED-TESTS.txt, docs/ESSENTIAL-BACKEND-SENDER-POOL-TEST.txt. 147 passed, zero failed, plus a separate passing rerun of an extended sender-pool test (overlap). Latest completed historical GitHub regression: 1,715 passed, 72 failed, 6 skipped on prior commit; exact current count not certified. 161 prior Windows PhoneEngine tests passed. No physical Bluetooth or real provider qualification.

Required before integration:
1. PR file ownership check passes.
2. Isolated PostgreSQL historical and consolidated migration, restricted-runtime readiness, focused suite and full backend regression; preserve JUnit artifacts and exact failure IDs.
3. Windows PhoneEngine test suite and unchanged WhatsApp regression where applicable; workflow retains both.
4. Review of diff and approved rules by the other AI, no new regressions or privacy leaks. Current baseline is not fully qualified; any remaining external blocker must be explicitly documented and owner-reviewed.
5. No live communications or real production data.

The new workflow runs on pull requests targeting aurora-ai-integration, pushes to aurora-ai-integration, and manual dispatch. GitHub branch protection is an owner/admin action if unavailable to the connector; the workflow alone does not prevent direct pushes or merges. Use repository settings to require PR review and successful checks, disallow force pushes and deletions, and make no bypass exceptions for AI agents. Do not enable automatic merges.
