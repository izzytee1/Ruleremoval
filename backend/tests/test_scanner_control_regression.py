"""Scanner control tests that exercise the real async pause/stop loop."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from fastapi import HTTPException

from forge_backend.api import scanner_router


@pytest.fixture(autouse=True)
def isolate_authorization_in_control_unit_tests(monkeypatch):
    # These isolated state-machine tests use DB doubles. Separate Scanner
    # integration tests exercise the actual SQL membership and grant resolver.
    monkeypatch.setattr(scanner_router, 'authorize_scan_actor', AsyncMock())
    monkeypatch.setattr(scanner_router, 'require_scan_job_access', AsyncMock())


class FakeSession:
    def __init__(self, transitions):
        self.transitions = iter(transitions)
        self.refresh_count = 0

    async def refresh(self, job):
        self.refresh_count += 1
        try:
            job.status = next(self.transitions)
        except StopIteration:
            pass


def run(job, session):
    return asyncio.run(asyncio.wait_for(scanner_router.wait_for_scan_control(job, session, actor_id='rep'), timeout=0.65))


def test_scanner_running_may_continue():
    job = SimpleNamespace(status='running')
    db = FakeSession(['running'])
    assert run(job, db) is True
    assert db.refresh_count == 1


def test_scanner_stop_interrupts_instead_of_hanging():
    job = SimpleNamespace(status='paused')
    db = FakeSession(['stopped'])
    assert run(job, db) is False
    assert db.refresh_count == 1


def test_scanner_pause_then_resume():
    job = SimpleNamespace(status='paused')
    db = FakeSession(['paused', 'running'])
    assert run(job, db) is True
    assert db.refresh_count == 2


def test_scanner_pause_then_stop():
    job = SimpleNamespace(status='paused')
    db = FakeSession(['paused', 'stopped'])
    assert run(job, db) is False
    assert db.refresh_count == 2


def test_scanner_unsupported_file_is_rejected():
    for name in ['example.xls', 'example.csv', 'example.exe', 'something.pdf.exe']:
        try:
            scanner_router._scanner_upload_type(name)
        except HTTPException as exc:
            assert exc.status_code == 422
        else:
            raise AssertionError(f'Unexpected accepted file: {name}')


def test_scanner_allowed_file_extensions():
    assert scanner_router._scanner_upload_type('bank.PDF') == 'application/pdf'
    assert scanner_router._scanner_upload_type('batch.ZIP') == 'application/zip'
    assert scanner_router._scanner_upload_type('example.png') == 'image'
    assert scanner_router._scanner_upload_type('example.JPG') == 'image'


def test_scanner_corrupt_and_oversized_images_are_rejected():
    from forge_backend.services.scanner_intake import ScannerIntakeError, unpack_inputs

    with pytest.raises(ScannerIntakeError, match='cannot be opened'):
        unpack_inputs([('broken.png', b'not an image')])
    with pytest.raises(ScannerIntakeError, match='exceeds the scanner limit'):
        unpack_inputs([('large.png', b'x' * (32 * 1024 * 1024 + 1))])


def scanner_job(status):
    from forge_backend.models import ScanJob
    return ScanJob(id='test-job', created_by_user_id='rep', status=status, settings_json={})


class LockedSession:
    def __init__(self, job, transitions=()):
        self.job = job
        self.transitions = iter(transitions)
        self.lock_requests = []
        self.commits = 0

    async def get(self, model, key, **kwargs):
        self.lock_requests.append(kwargs.get('with_for_update', False))
        return self.job

    async def refresh(self, job, **kwargs):
        self.lock_requests.append(kwargs.get('with_for_update', False))
        job.status = next(self.transitions, job.status)

    async def commit(self):
        self.commits += 1


def test_stopped_job_is_terminal_and_repeated_stop_is_idempotent():
    import pytest
    job = scanner_job('stopped')
    db = LockedSession(job)
    user = SimpleNamespace(id='rep', role='rep')
    control = scanner_router.control_scan_job
    action = scanner_router.ScanJobStateIn
    assert asyncio.run(control(job.id, action(action='stop'), user, db))['job']['status'] == 'stopped'
    for name in ('pause', 'continue'):
        with pytest.raises(HTTPException) as exc:
            asyncio.run(control(job.id, action(action=name), user, db))
        assert exc.value.status_code == 409
    assert db.commits == 0
    assert db.lock_requests == [True, True, True]


def test_commit_rejects_non_staged_jobs_under_row_lock():
    import pytest
    user = SimpleNamespace(id='rep', role='rep')
    for status in ('created', 'running', 'paused', 'stopped', 'failed'):
        job = scanner_job(status)
        db = LockedSession(job)
        with pytest.raises(HTTPException) as exc:
            asyncio.run(scanner_router.commit_scan_job(job.id, user, db))
        assert exc.value.status_code == 409
        assert db.lock_requests == [True]
        assert db.commits == 0


def test_pause_releases_write_lock_before_polling():
    job = scanner_job('running')
    db = LockedSession(job, ('paused', 'running'))
    assert asyncio.run(scanner_router.wait_for_scan_control(job, db, actor_id='rep', lock=True)) is True
    assert db.lock_requests == [True, True]
    assert db.commits == 1


def test_stop_during_engine_prevents_staging(monkeypatch):
    job = scanner_job('running')
    db = LockedSession(job, ('stopped',))
    user = SimpleNamespace(id='rep', role='rep', _forge_organization_id='test-org')
    async def rules(_db, org):
        assert org == 'test-org'
        return []
    async def extract(_documents, learning_rules):
        assert learning_rules == []
        return {'rows': []}
    monkeypatch.setattr(scanner_router, 'authorize_scan_actor', AsyncMock(return_value=user))
    monkeypatch.setattr(scanner_router, 'active_rules', rules)
    monkeypatch.setattr(scanner_router, 'run_v44_engine', extract)
    result = asyncio.run(scanner_router._extract_with_v44(job.id, scanner_router.V44ExtractIn(), user, db))
    assert result['stopped'] is True
    assert result['job']['status'] == 'stopped'
    # The fake session has no staging/write methods: a late write would fail.
    assert db.lock_requests == [False, True]
    assert db.commits == 1
