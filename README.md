# iPhoneLink CRM — backend components

This package contains the CRM API, database migrations, Scanner-v44 engine,
phone and WhatsApp bridges, voice helper, and screenshot helper. The matching CRM frontend is not present in this continuation archive; see docs/QUALIFICATION-V5.md. The WhatsApp bridge's local service dashboard and the
FastAPI `/docs` page are service resources, not a CRM application.

## Components

- `backend/`: FastAPI API, SQLAlchemy models, services, tests, and the
  backend-owned Scanner-v44 core and Node runner.
- `supabase/migrations/`: ordered PostgreSQL/Supabase schema changes.
- `phone-engine/`: Windows .NET Bluetooth bridge and xUnit tests.
- `wa-engine/`: Node/Baileys WhatsApp bridge and Node tests.
- `voice-agent/`: optional local voice helper.
- `pc-screenshot/`: Windows screenshot helper and tests.
- `API_ROUTE_INVENTORY.md`: routes generated from the current FastAPI OpenAPI
  document.

## Runtime requirements

Install the backend package with `pip install -e backend`; its Python
dependencies include PDF text extraction and rendering. Node.js is required
to run `backend/scanner_engine/v44_runner.cjs`. Tesseract must be installed on
the host and on `PATH` to OCR image-only PDFs; the scanner records an
unavailable/read-error state when it cannot recover text. The phone engine
requires .NET 8 and Windows Bluetooth support. Real WhatsApp use requires a
linked account in the local WhatsApp bridge.

Set `FORGE_DATABASE_URL` to a PostgreSQL `postgresql+asyncpg://` URL and
`FORGE_SECRET_KEY` to a secret of at least 32 characters. Configure a storage
backend with `FORGE_STORAGE_BACKEND=local` and `FORGE_STORAGE_LOCAL_ROOT`, or
configure the Supabase storage URL, service key, and buckets. Apply the SQL
migrations in timestamp order before starting the API.

## Scanner flow

Create a job with `POST /api/v1/scanner/jobs`, upload one or more PDFs or ZIPs
with `POST /api/v1/scanner/jobs/{job_id}/upload`, inspect the staged result with
`GET /api/v1/scanner/jobs/{job_id}`, then commit eligible results with
`POST /api/v1/scanner/jobs/{job_id}/commit`. The backend extracts PDF text,
invokes the actual v44 Node core, stages fields and provenance, and promotes
committed data to normal leads and documents. The current API accepts up to 200 top-level uploads; archive parsing limits 1,000 members, three ZIP levels and individual compression ratios. The current archive expander in scanner_intake.py enforces independent cumulative input, ZIP expansion and retained PDF-output byte budgets (maximum 48 MiB). The R23 focused intake-limit tests passed; authenticated intake remains unverified. Do not interpret the top-level count as a total PDF limit.

Direct text/result staging endpoints remain available for development and
legacy tests but return 410 in production. The R23 frontend does not yet connect to the upload path. Regular scan is native-text only; the manual OCR endpoint runs only after user action and requires the original matching files. See `../REPAIR-REPORT.txt` and `../DEPLOYMENT.md` for tested coverage and remaining blockers.
