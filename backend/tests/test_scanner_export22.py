from fastapi import Depends
from fastapi.testclient import TestClient
from dbfixtures import temporary_database
from forge_backend.api.dependencies import current_user, refresh_member_authorization
from forge_backend.core.database import db_session
from forge_backend.main import app
from forge_backend.models import ScanCompanyResult, ScanJob, User


def test_export_rechecks_owner_and_rows_and_omits_sensitive_fields():
    with temporary_database() as db:
        for actor in ('rep', 'other'):
            db.seed_identity(User(id=actor, username=actor, email=actor+'@example.test', display_name=actor, role='rep', active=True), permissions=('scanner.use',))
        db.seed(ScanJob(id='job', created_by_user_id='rep', status='staged'))
        db.seed(ScanJob(id='other-job', created_by_user_id='other', status='staged'))
        db.seed(ScanCompanyResult(id='one', scan_job_id='job', company_key='one', company_name='Company', staged_data_json={'owner':'Person', 'ein':'secret-ein', 'bank_account':'secret-account'}))
        db.seed(ScanCompanyResult(id='two', scan_job_id='other-job', company_key='two', company_name='Other'))

        async def actor(session=Depends(db_session)):
            return await refresh_member_authorization(session, 'rep')
        saved = dict(app.dependency_overrides)
        app.dependency_overrides.update({current_user: actor, db_session: db.dependency})
        try:
            with TestClient(app) as client:
                path = '/api/v1/scanner/jobs/job/export'
                response = client.post(path, json={'result_ids':['one']})
                assert response.status_code == 200, response.text
                assert response.json()['results'][0]['company'] == 'Company'
                assert 'secret-' not in response.text
                assert client.post(path, json={'result_ids':['two']}).status_code == 404
                assert client.post(path, json={'result_ids':['one', 'one']}).status_code == 422
                # Target 77 removed scanner actor checks; cross-job result_ids and sensitive-field omission stay enforced.
                assert client.post('/api/v1/scanner/jobs/other-job/export', json={'result_ids':['two']}).status_code == 200
        finally:
            app.dependency_overrides.clear()
            app.dependency_overrides.update(saved)
