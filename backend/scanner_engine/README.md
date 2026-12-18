# Scanner-v44 backend engine

`v44_engine.cjs` is the extracted Scanner-v44 processing core for
classification, application and bank-statement parsing, company matching,
financial normalization, scoring, and audit output. `v44_runner.cjs` is its
headless JSON stdin/stdout boundary. The FastAPI scanner service invokes this
runner after the backend PDF/ZIP intake adapter extracts text. The HTML scanner
is not part of this package or the production execution path.

The production API entry point is `POST /api/v1/scanner/jobs/{job_id}/upload`.
The `extract`, `sync`, `documents`, and `results` routes are development
compatibility endpoints and return 410 in production. Image-only PDFs require
Tesseract on the backend host for OCR. An unreadable PDF is recorded as a
document failure while other documents continue processing.

## MCA intelligence (Master-NEW-08)

`funder_directory.json` remains the only local funder catalog. It contains 499
candidate identities/related names, including the original 70, the 358-record
supplied directory, and additions from both research rounds and the V2 guide.
Related names, processors and mixed financing providers are not independent
verified MCA funders. 816 supplied generated alias records were reviewed; only
non-ambiguous, non-conflicting candidates are indexed. The 96 guide-based
bank descriptors remain illustrative claims. 50 ACH observations (35 distinct
nonempty raw IDs), including non-MCA examples, are contextual evidence only.
No registration-list data or automatic ACH-ID confirmation is used. Source
claims are retained; the underlying research was not independently re-verified
in this implementation.

`mca_detection.cjs` extends the existing scanner with bounded indexed matching,
conservative labeled-originator fuzzy matching, Chase multiline/BofA field
parsing, numeric/alphanumeric/short observed IDs, contextual exclusions,
unknown recurring ACH review, selected-account historical cadence, credit and
return evidence, balance discrepancy checks, possible catch-up/overlap/payment
adjustment review signals, and an uncalibrated evidence score. The Financials
panel displays safe evidence, not private raw descriptions or account IDs.
Observed payments are separate from unverified obligations. Credits do not
alter revenue or approval automatically. Return codes do not all mean NSF.
No inferred active balance, payoff, separate stack, or automatic DBA merge.
Existing native PDF/OCR path and two-month financial display remain unchanged.

## Consolidated Master-NEW-11 checkpoint

The same MCA module now uses a standard Federal Reserve banking holiday calendar,
links explicit return traces across unique complete statement months for the same
bank/account and funder, and flags possible name changes with exact full originator
ID, stable amount, repeated cadence and non-overlapping dates. These links are
review evidence, not a verified change of lender or a net obligation. Identifiers
and raw descriptions are not included in the Financials evidence. Multiple or
conflicting learned identities stay review-only. The existing learning database
remains organization-scoped and requires its staged migration and grants.

A funding credit before a first recurring debit series, or absence from a later
statement, is a lifecycle review signal, not proof of a new contract or payoff.
Eligible fixed schedules have a conditional next-period projection, separate
from actual payments and approval calculations. At lead commit, unique matching
catalog observations can be compared with a previous committed scan only when
bank and complete account agree; older records are not summed or merged.

Import additional candidate names from a JSON array or a funders directory via
`node import_funder_candidates.cjs input.json review.json`. The tool does not
modify the canonical catalog automatically; it rejects exact normalized duplicate
names, excludes Virginia source links and never promotes supplied ACH IDs or
claimed descriptors. Review before replacing the catalog. The current catalog
still contains 499 candidates, not 499 independently verified direct funders.

Benchmark: `node --max-old-space-size=256 benchmark_mca.cjs` exercises 300
synthetic extracted statements for 100 companies; this is not a PDF/OCR,
database, browser or 4GB-system benchmark. No changes were made to native PDF/OCR
or revenue/approval rules. Run the focused scanner suite and the existing
frontend checks. The opt-in PostgreSQL tests require a disposable migrated local
database. Production qualification also requires actual labeled statement
validation, full browser testing, full end-to-end ZIP/OCR benchmark, and review
of processor-switch identity evidence, more robust stacked-position tracking and
verified descriptor enrichment. No detection-accuracy percentage is established.

### Regular scan and manual OCR

Regular uploads use a native-text-only pass. Weak visible pages inside the configured page budget produce a `recommended` document status, and the server reports the file count. The explicit `/jobs/{job_id}/ocr` multipart endpoint accepts the original uploads before manual review/commit, verifies target hashes, runs the existing weak-page OCR path only for recommended files, and restages the same job. It keeps non-target extracted text and reports partial/failed OCR separately. The browser retains the current batch only in memory; original files are never retained by the server. The user can increase the OCR page budget and retry unresolved files. The regular scan does not invoke Tesseract. Actual full-batch performance and live DB/browser integration remain unqualified.
