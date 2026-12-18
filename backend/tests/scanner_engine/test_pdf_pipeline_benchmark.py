"""Reproducible synthetic ZIP/PDF pipeline qualification (not HTTP/DB or a laptop benchmark)."""
import asyncio
import calendar
import json
import time
from io import BytesIO
from zipfile import ZipFile, ZIP_DEFLATED

from forge_backend.services.scanner_intake import unpack_inputs, extract_pdf_document
from forge_backend.services.scanner_v44_engine import run_v44_engine, engine_rows_to_companies
from test_scanner_intake_end_to_end import pdf_with_lines


def test_native_pdf_zip_batch_300_statements():
    out = BytesIO()
    expected = []
    total_pdf_bytes = 0
    with ZipFile(out, 'w', ZIP_DEFLATED) as z:
        for i in range(100):
            for month in (1, 2, 3):
                mm = f'{month:02d}'
                last = calendar.monthrange(2026, month)[1]
                lines = [
                    'Chase Business Checking', f'Account Number: {1234567800+i}',
                    f'Statement Period: {mm}/01/2026 to {mm}/{last}/2026',
                    'CHECKING SUMMARY', 'Beginning Balance $1,000.00',
                    'Deposits and Additions $87,500.00', 'Electronic Withdrawals $88,000.00',
                    'Ending Balance $500.00', '*end*summary', 'Electronic Withdrawals',
                ] + [f'{mm}/{day:02d} BYZFUNDER MCA PAYMENT 125.00' for day in (5, 6, 7, 8, 9, 12, 13, 14)]
                name = f'Company{i}/{mm}.pdf'
                pdf = pdf_with_lines(*lines)
                total_pdf_bytes += len(pdf)
                z.writestr(name, pdf)
                expected.append({'source_id': f'batch/{name}', 'name': f'batch/{name}',
                                 'text': '\n'.join(lines), 'meta': {'pages': 1, 'used_ocr': False}})
    raw = out.getvalue()
    start = time.perf_counter()
    unpacked = unpack_inputs([('batch.zip', raw)])
    unpack_ms = round((time.perf_counter() - start) * 1000)
    acquired = [extract_pdf_document(name, content, 8, 0) for name, content in unpacked]
    extraction_ms = round((time.perf_counter() - start) * 1000) - unpack_ms
    assert len(acquired) == 300
    assert all(d['meta']['pages'] == 1 and d['meta']['ocr_status'] == 'not_needed' and not d['meta']['used_ocr'] for d in acquired)
    actual = asyncio.run(run_v44_engine(acquired))
    pipeline_ms = round((time.perf_counter() - start) * 1000)
    reference = asyncio.run(run_v44_engine(expected))
    # Match financial and MCA observations against direct text inputs. Audit
    # metadata can differ because the reference did not use a native PDF reader.
    assert len(actual['rows']) == len(reference['rows']) == 100
    def financials(result):
        return [(r['Company'], r['_revenueValue'], r['Approval'], r['_statementDetails'], r['_mcaDetails']) for r in result['rows']]
    assert financials(actual) == financials(reference)
    companies = engine_rows_to_companies(actual['rows'])
    assert all(c['staged_data']['revenue_amount'] == 100000 and c['staged_data']['monthly_deposits_amount'] == 87500 for c in companies)
    print(json.dumps({'documents':len(acquired), 'pages':300, 'companies':len(companies),
                      'zip_bytes':len(raw), 'pdf_bytes':total_pdf_bytes, 'unpack_ms':unpack_ms,
                      'native_extract_ms':extraction_ms, 'pipeline_ms':pipeline_ms}))
