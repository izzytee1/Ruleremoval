"""Real native/CLI OCR + Node staging on local SQLite, using a sync session adapter.
Not a substitute for the PostgreSQL/HTTP integration test suite.
"""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
import shutil
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from fastapi import HTTPException
from forge_backend.api import scanner_router as router
from forge_backend.core.database import Base
from forge_backend.models import ScanJob, ScanDocument, ScanCompanyResult, ScanFieldResult
from test_scanner_intake_end_to_end import pdf_with_lines
from scanner_engine.test_native_ocr import image_only_pdf


class LocalSession:
    def __init__(self, session): self.session = session; self.info = session.info
    def add(self, obj): self.session.add(obj)
    async def get(self, *a, **kw): return self.session.get(*a, **kw)
    async def refresh(self, *a, **kw): return self.session.refresh(*a, **kw)
    async def scalar(self, query): return self.session.scalar(query)
    async def scalars(self, query): return self.session.scalars(query)
    async def execute(self, query): return self.session.execute(query)
    async def delete(self, obj): self.session.delete(obj)
    async def flush(self): self.session.flush()
    async def commit(self): self.session.commit()
    async def rollback(self): self.session.rollback()
    @asynccontextmanager
    async def begin_nested(self):
        with self.session.begin_nested():
            yield


@pytest.fixture
def local_scan(tmp_path, monkeypatch):
    engine = create_engine(f'sqlite:///{tmp_path / "ocr.sqlite"}')
    Base.metadata.create_all(engine)
    actor = SimpleNamespace(id='owner', role='owner', _forge_organization_id='local-org')
    async def authorize(db, job, actor_id):
        assert actor_id == actor.id
        return actor
    monkeypatch.setattr(router, 'authorize_scan_actor', authorize)
    from forge_backend.services import scanner_commit
    monkeypatch.setattr(scanner_commit, 'authorize_scan_actor', authorize)
    with Session(engine, expire_on_commit=False) as session:
        job = ScanJob(id='scan', created_by_user_id=actor.id, status='created', settings_json={'regular_pages': 10, 'ocr_pages': 1})
        session.add(job); session.commit()
        yield LocalSession(session), actor, job
    engine.dispose()


def test_regular_then_explicit_ocr_only_for_recommended_files(local_scan, monkeypatch):
    if not shutil.which('pdftoppm') or not shutil.which('tesseract'):
        pytest.skip('Native OCR CLI tools required')
    db, actor, job = local_scan
    good = pdf_with_lines('Business Name: Acme LLC', 'Owner Name: John Smith', 'Monthly Revenue: $87001', 'Business Address: 123 Main Street Miami Florida 33101')
    inputs = [('Acme/application.pdf', good), ('Acme/image.pdf', image_only_pdf())]
    calls = []
    original = router.extract_pdf_document
    def counted(*args, **kwargs):
        calls.append((args[0], args[3])); return original(*args, **kwargs)
    monkeypatch.setattr(router, 'extract_pdf_document', counted)
    async def flow():
        first = await router._process_scan_inputs(job, inputs, actor, db)
        assert first['job']['status'] == 'staged'
        assert first['job']['settings_json']['ocr_recommended_count'] == 1
        assert first['job']['ocr_files'] == 0
        assert calls == [('Acme/application.pdf', 0), ('Acme/image.pdf', 0)]
        docs = {d.source_id:d for d in (await db.scalars(select(ScanDocument))).all()}
        assert docs['Acme/application.pdf'].ocr_status == 'not_needed'
        assert docs['Acme/image.pdf'].ocr_status == 'recommended'
        original_text = docs['Acme/application.pdf'].extracted_text
        with pytest.raises(HTTPException) as exc:
            await router._process_recommended_ocr(job.id, [('Acme/image.pdf', b'not the original')], 1, actor, db)
        assert exc.value.status_code == 409
        assert job.status == 'staged' and len(calls) == 2
        db.session.rollback()
        second = await router._process_recommended_ocr(job.id, inputs, 1, actor, db)
        assert second['job']['status'] == 'staged'
        assert second['job']['settings_json']['ocr_recommended_count'] == 0
        assert second['job']['ocr_files'] == 1
        assert calls[-1] == ('Acme/image.pdf', 1) and len(calls) == 3
        docs = {d.source_id:d for d in (await db.scalars(select(ScanDocument))).all()}
        assert docs['Acme/application.pdf'].extracted_text == original_text
        assert 'SYNTHETIC SCANNER TEST 123456' in docs['Acme/image.pdf'].extracted_text
        assert all(d.object_key is None for d in docs.values())
        assert len(docs) == 2
        with pytest.raises(HTTPException) as exc:
            await router._process_recommended_ocr(job.id, inputs, 1, actor, db)
        assert exc.value.status_code == 409
    asyncio.run(flow())


def test_ocr_cannot_overwrite_reviewed_or_committed_results(local_scan):
    db, actor, job = local_scan
    job.status = 'staged'
    row = ScanCompanyResult(scan_job_id=job.id, company_key='a', company_name='a', review_reasons_json=['RESOLVED_BY_REVIEW'])
    db.add(row); db.session.commit()
    async def flow():
        with pytest.raises(HTTPException) as exc:
            await router._process_recommended_ocr(job.id, [('a.pdf', b'%PDF-')], 1, actor, db)
        assert exc.value.status_code == 409
        assert row.review_reasons_json == ['RESOLVED_BY_REVIEW']
    asyncio.run(flow())


def test_rejected_zip_sets_failed_job_without_staging(local_scan):
    db, actor, job = local_scan
    async def flow():
        with pytest.raises(HTTPException) as exc:
            await router._process_scan_inputs(job, [('broken.zip', b'not a zip')], actor, db)
        assert exc.value.status_code == 422
        assert job.status == 'failed' and job.completed_at is not None
        assert job.error_text == 'Corrupt ZIP archive'
        assert not (await db.scalars(select(ScanDocument))).all()
    asyncio.run(flow())


def test_ocr_requires_exact_original_image_bytes_and_rejects_new_paths(local_scan):
    from io import BytesIO
    from PIL import Image, PngImagePlugin
    import hashlib
    db, actor, job = local_scan
    def png(label):
        out = BytesIO(); info = PngImagePlugin.PngInfo(); info.add_text('fixture', label)
        Image.new('RGB', (100, 100), 'white').save(out, 'PNG', pnginfo=info)
        return out.getvalue()
    a, b = png('one'), png('two')
    async def flow():
        await router._process_scan_inputs(job, [('image.png', a)], actor, db)
        stored = await db.scalar(select(ScanDocument))
        assert stored.sha256 == hashlib.sha256(a).hexdigest()
        assert stored.ocr_status == 'recommended'
        for files in [[('image.png', b)], [('image.png', a), ('extra.pdf', b'%PDF-')]]:
            with pytest.raises(HTTPException) as exc:
                await router._process_recommended_ocr(job.id, files, 1, actor, db)
            assert exc.value.status_code == 409
            assert job.status == 'staged'
    asyncio.run(flow())


@pytest.mark.parametrize("needs_review", [True, False])
def test_manual_financial_corrections_reach_actual_commit_with_provenance(local_scan, needs_review):
    from forge_backend.models import Lead
    db, actor, job = local_scan
    job.status = 'staged'
    row = ScanCompanyResult(scan_job_id=job.id, company_key='Acme', company_name='Acme LLC', needs_review=needs_review,
                            staged_data_json={'revenue_amount':100000, 'revenue_source':'application monthly revenue',
                                              'monthly_deposits_amount':87500, 'ending_balance_amount':500})
    db.add(row); db.session.flush()
    db.add(ScanFieldResult(scan_company_result_id=row.id, field_name='revenue', value_text='100000',
                           value_number=100000, source_type='application', selected=True))
    db.session.commit()
    async def flow():
        for corrections in ([{'field_name':'revenue','value_text':'invalid'}],
                            [{'field_name':'revenue','value_number':100}, {'field_name':'revenue_amount','value_number':200}]):
            with pytest.raises(HTTPException) as exc:
                await router.resolve_scan_review(job.id, row.id, router.ScanReviewResolveIn(corrections=corrections), actor, db)
            assert exc.value.status_code == 422 and row.needs_review == needs_review
        review = router.ScanReviewResolveIn(corrections=[{'field_name':'revenue','value_text':'$112,001'},
                      {'field_name':'monthly_deposits_amount','value_text':'$87,500.25'},
                      {'field_name':'ending_balance','value_text':'($500.75)'}])
        response = await router.resolve_scan_review(job.id, row.id, review, actor, db)
        assert response['resolved'] and not row.needs_review
        assert row.staged_data_json['revenue_amount'] == 112001
        assert row.staged_data_json['revenue_source'] == 'manual review'
        fields = (await db.scalars(select(ScanFieldResult))).all()
        assert any(f.field_name=='revenue' and not f.selected and f.value_number==100000 for f in fields)
        assert any(f.field_name=='revenue' and f.selected and f.value_number==112001 for f in fields)
        committed = await router.commit_scan_job(job.id, actor, db)
        assert committed['committed'] == 1
        lead = await db.scalar(select(Lead))
        assert (lead.revenue_amount, lead.approval_amount) == (150000, 300000)
        assert (lead.monthly_deposits_amount, lead.ending_balance_amount) == (87500.25, -500.75)
        assert lead.revenue_source == 'manual review' and lead.owner_user_id == actor.id
        assert lead.scanner_provenance_json['revenue']['method'] == 'manual_review'
        assert (await router.commit_scan_job(job.id, actor, db))['committed'] == 0
        with pytest.raises(HTTPException) as exc:
            await router.resolve_scan_review(job.id, row.id, review, actor, db)
        assert exc.value.status_code == 409
    asyncio.run(flow())


def test_selected_rescan_leaves_other_original_unchanged(local_scan, monkeypatch):
    if not shutil.which('pdftoppm') or not shutil.which('tesseract'):
        pytest.skip('Native OCR CLI tools required')
    db, actor, job = local_scan
    inputs=[('first.pdf',image_only_pdf()),('second.pdf',image_only_pdf())]
    calls=[]; original=router.extract_pdf_document
    def counted(*args,**kwargs):
        calls.append((args[0],args[3]));return original(*args,**kwargs)
    monkeypatch.setattr(router,'extract_pdf_document',counted)
    async def flow():
        await router._process_scan_inputs(job,inputs,actor,db)
        docs={d.source_id:d for d in (await db.scalars(select(ScanDocument))).all()}
        assert all(d.ocr_status=='recommended' for d in docs.values())
        # Native retry never silently runs OCR, even on an eligible textless failure.
        docs['first.pdf'].extraction_status='read_error'
        await db.commit()
        await router._process_recommended_ocr(job.id,inputs[:1],1,actor,db,source_ids=['first.pdf'],native_retry=True)
        assert calls[-1]==('first.pdf',0) and len(calls)==3
        await router._process_recommended_ocr(job.id,inputs[:1],1,actor,db,source_ids=['first.pdf'])
        assert calls[-1]==('first.pdf',1) and len(calls)==4
        docs={d.source_id:d for d in (await db.scalars(select(ScanDocument))).all()}
        assert docs['first.pdf'].ocr_status=='completed'
        assert docs['second.pdf'].ocr_status=='recommended' and not docs['second.pdf'].extracted_text.strip()
        with pytest.raises(HTTPException) as err:
            await router._process_recommended_ocr(job.id,inputs[:1],1,actor,db,source_ids=['first.pdf'])
        assert err.value.status_code==409 and len(calls)==4
    asyncio.run(flow())
