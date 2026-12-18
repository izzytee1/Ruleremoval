# Forge CRM backend

Headless FastAPI backend for CRM data, communications, email, lead workflows,
campaigns, document storage, and the local phone-engine bridge. No UI, no
templates, no static assets.

## Run

1. Follow `../../DEPLOYMENT.md` for a local test database, locked dependencies and a safe `.env`.
2. Phone and WhatsApp engines are optional for software-only testing; connect real hardware later.
3. Run `python run_backend.py`, or
   `uvicorn forge_backend.main:app --host 127.0.0.1 --port 8780`.

`FORGE_BACKEND_PORT` overrides the default 8780. The browser/React/Electron
frontend should connect only to this backend; the phone-engine token stays
server-side.

For secret-manager or environment-only deployment, set `FORGE_CONFIG_FILE` to an
empty value before importing or starting the application. If unset, the original
`.env` behavior is unchanged. A nonempty value selects the specified file.
See `operations/README.md` for encrypted logical backup and restore-drill guidance.

## Test

    python -m pip install --require-hashes -r requirements-test.lock
    python -m pip install --no-deps -e .
    python -m pytest
    python -m pytest --cov=forge_backend

Requires Python 3.12 or newer and pytest 8.3 or newer; `minversion` in
`pyproject.toml` refuses anything older rather than running with different
fixture semantics.

The default suite uses local test fixtures. PostgreSQL-specific migration and
role enforcement must additionally be tested on an isolated PostgreSQL instance.
The test suite ignores private application .env files and uses test-only settings.
Some transport tests use test doubles; these do not certify live integrations.

- Routes run against a real SQLite engine built from the shipping models, so
  DDL, inserts, unique constraints and commits are all real. PostgreSQL-only SQL
  is checked separately against the compiled PostgreSQL dialect.
- The phone bridge and Supabase Storage are driven against real local HTTP
  servers, so headers, query strings, ranges, and error mapping are real.
- SMTP is the only fully stubbed dependency, and the stub records the envelope
  so recipient assembly is asserted rather than assumed.
