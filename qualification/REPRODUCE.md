# Reproduce this qualification

Start at commit `1480f3f7141d8717c405ab39ca8a442e77c239d6`; use branch `master-qualification`. Application source must remain unchanged. Do not use production databases or provider accounts.

1. Install `backend/requirements-test.lock` into a Python 3.12 virtual environment with `pip install --require-hashes -r backend/requirements-test.lock`.
2. Install PostgreSQL 17, .NET SDK 8, Node, Ghostscript, Tesseract, Poppler, and DejaVu Sans. This run extracted official Debian PostgreSQL 17.12 packages into `/workspace/aurora-tools/root` because sudo and apt indexes were unavailable. It used a fresh local cluster on port 55432, loopback only, trust authentication in a disposable private cloud machine. This is a test setup, not installation advice for a shared/production host.
3. Create `forge_test`; export both `IPHONELINK_TEST_POSTGRES_URL` and `IPHONELINK_ROUTE_POSTGRES_URL` as `postgresql://postgres@127.0.0.1:55432/forge_test`. Run `python tools/bootstrap-test-postgres.py`.
4. Create a separate `forge_consolidated_test`, apply `database/migrations/*.sql` in sorted order with `psql -X -v ON_ERROR_STOP=1`, create `aurora_runtime` with all elevated privileges disabled, and apply `database/scripts/grant_runtime.sql -v runtime_role=aurora_runtime`.
5. In `backend`, run the focused email tests and business tests recorded in the report. Then run the full regression once:

```sh
python -m pytest --require-postgres -q -n 4 --dist loadfile \
  --cov=forge_backend --cov-report=json:../qualification/logs/coverage.json \
  --cov-report=term --junitxml=../qualification/logs/regression.xml
```

6. In `wa-engine`: `npm ci --ignore-scripts` then `npm test`. In the root: `dotnet test phone-engine/tests/PhoneEngine.Tests/PhoneEngine.Tests.csproj -c Release --logger trx`. Windows execution uses the existing `.github/workflows/qualification.yml` PR job. No workflow or ownership gate was changed.
7. Install the voice helper's pinned numpy into the test environment, then `python -m unittest discover -s voice-agent -p 'test_*.py' -v`. These tests supply a simulated audio module; no microphone/model/provider was used.
8. For independent tests, set `PYTHONPATH=backend/src`, `FORGE_CONFIG_FILE=''`, a synthetic `FORGE_SECRET_KEY`, and a loopback `FORGE_DATABASE_URL`, then `python -m pytest -q qualification/test_independent.py qualification/test_smtp_wire.py qualification/test_private_capacity.py --junitxml=qualification/logs/independent-all.xml`. Expected qualification issues must remain visible as failures; do not xfail them or alter application behavior.
9. `qualification/audit_inventory.py` inventories source structure. `qualification/database_probe.py` checks a seeded historical privacy upgrade, rollback and restricted-role permissions. It uses only explicitly named disposable local databases on 55432. `qualification/probe_contract.py` compares the generated OpenAPI with the attached release at `/workspace/aurora-release/deliverables/openapi.json` and checks startup/health/readiness; set `AURORA_QUALIFICATION_OPENAPI` to your own extracted release specification when using another workspace.

Logs contain separate focused and complete suites. Do not add overlapping suite counts. Tests using ORM-created databases are not proof of migrated-schema RLS; use the dedicated PostgreSQL suite and runtime probes for that evidence. Existing suite fixtures disable unrelated background tenant polling and simulate external providers. Schema counts and route sweeps do not certify every success and failure contract.

The two removal-target expectation tests intentionally expose a policy question: the original target list names rate/upload limits, while the historical disposition retains them as security dependencies. Their failures demonstrate enforced behavior; they are not conclusive evidence that all resource controls should be removed. Review the controlling rules before a repair.
