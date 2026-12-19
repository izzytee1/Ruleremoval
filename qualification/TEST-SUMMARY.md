# Test summary

| Suite | Passed | Failed/errors | Skipped | Evidence |
|---|---:|---:|---:|---|
| regression | 1883 | 0 | 0 | [JUnit](logs/regression.xml) |
| email-focused | 32 | 0 | 0 | [JUnit](logs/email-focused.xml) |
| business-focused | 192 | 0 | 0 | [JUnit](logs/business-focused.xml) |
| independent | 6 | 2 | 0 | [JUnit](logs/independent.xml) |
| swagger | 0 | 1 | 0 | [JUnit](logs/swagger.xml) |
| smtp-wire | 4 | 0 | 0 | [JUnit](logs/smtp-wire.xml) |
| private-capacity | 1 | 1 | 0 | [JUnit](logs/private-capacity.xml) |
| Windows PhoneEngine | 221 | 0 | 0 | [Actions log](logs/windows-phone.log) |
| Linux PhoneEngine | 221 | 0 | 0 | [TRX](logs/phone-linux.trx) |
| WhatsApp | 10 | 0 | 0 | [Log](logs/whatsapp.log) |
| Voice helper | 7 | 0 | 0 | [Log](logs/voice.log) |
| Actions backend | 1877 | 0 | 6 | [Log](logs/actions-backend.log); native OCR prerequisites absent |

The local backend total includes all six native OCR tests. Focused suites overlap the full backend total. The independent suite has two strict policy-expectation failures; Swagger has one confirmed functional failure and private-capacity has one confirmed 100-group rejection. The 99-group boundary passes. All added independent probes together: 11 passed, 4 failed (15 cases). The four SMTP wire cases add independent loopback protocol coverage after the baseline run; no application source changed and the unchanged baseline was not repeated.

## Full regression coverage

Statements: 11210/13009 (86.17%). Branches: 3083/4102 (75.16%). Combined coverage: 83.53%. Missing statements: 1799; missing branches: 1019. These metrics cover forge_backend, not native C#/Node/launcher code.

| Lowest combined coverage | Percent |
|---|---:|
| src/forge_backend/services/private_schedule_store.py | 14.15% |
| src/forge_backend/services/private_campaigns.py | 16.50% |
| src/forge_backend/api/private_campaign_router.py | 30.19% |
| src/forge_backend/services/sending_policy.py | 43.48% |
| src/forge_backend/services/whatsapp_enrichment.py | 50.54% |
| src/forge_backend/api/live_router.py | 50.72% |
| src/forge_backend/api/aurora_selected_phone_cache.py | 58.11% |
| src/forge_backend/services/voice_command.py | 63.08% |
| src/forge_backend/api/scanner_router.py | 69.81% |
| src/forge_backend/services/aurora_lead_history.py | 70.24% |
| src/forge_backend/api/voice_agent_router.py | 73.68% |
| src/forge_backend/services/private_mail.py | 74.04% |

## Native OCR test IDs

- `tests.scanner_engine.test_native_ocr::test_forced_ocr_reads_synthetic_image_only_pdf` — PASS
- `tests.scanner_engine.test_native_ocr::test_regular_scan_recommends_without_invoking_ocr` — PASS
- `tests.scanner_engine.test_native_ocr::test_manual_weak_page_ocr_actually_reads_image` — PASS
- `tests.scanner_engine.test_native_ocr::test_image_conversion_hash_is_stable_for_second_pass` — PASS
- `tests.scanner_engine.test_native_ocr::test_corrupt_empty_and_password_protected_pdf` — PASS
- `tests.scanner_engine.test_native_ocr::test_mixed_pdf_ocr_targets_only_weak_pages` — PASS

## Retained independent failure IDs

- `qualification.test_private_capacity::test_empty_provider_accepts_selected_private_campaign_audience[100]`

- `qualification.test_independent::test_removal_target_70_no_global_request_quota`
- `qualification.test_independent::test_removal_target_73_upload_limit_is_configurable_above_48_mib`
- `qualification.test_independent::test_documented_swagger_ui_can_execute_its_bootstrap`

## Exact Actions skips

- `tests.test_scanner_manual_ocr::test_regular_then_explicit_ocr_only_for_recommended_files`: Native OCR CLI tools required
- `tests.test_scanner_manual_ocr::test_selected_rescan_leaves_other_original_unchanged`: Native OCR CLI tools required
- `tests.scanner_engine.test_native_ocr::test_forced_ocr_reads_synthetic_image_only_pdf`: Ghostscript and Tesseract required for the native OCR gate
- `tests.scanner_engine.test_native_ocr::test_manual_weak_page_ocr_actually_reads_image`: Poppler and Tesseract required
- `tests.scanner_engine.test_native_ocr::test_corrupt_empty_and_password_protected_pdf`: Ghostscript is required to generate the password-protected fixture
- `tests.scanner_engine.test_native_ocr::test_mixed_pdf_ocr_targets_only_weak_pages`: Poppler and Tesseract required
