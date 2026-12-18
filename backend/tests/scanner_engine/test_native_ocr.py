"""Actual Ghostscript + Tesseract qualification using newly generated pixels."""
import shutil
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from forge_backend.services.scanner_intake import extract_pdf_document


def synthetic_font():
    for path in (Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'),
                 Path('C:/Windows/Fonts/arial.ttf')):
        if path.is_file():
            return ImageFont.truetype(str(path), 60)
    pytest.skip('A readable TrueType font is required for the synthetic PDF fixture')


def test_forced_ocr_reads_synthetic_image_only_pdf(tmp_path):
    if not shutil.which('gs') or not shutil.which('tesseract'):
        pytest.skip('Ghostscript and Tesseract required for the native OCR gate')
    image = Image.new('RGB', (1800, 600), 'white')
    ImageDraw.Draw(image).text((80, 160), 'SYNTHETIC SCANNER TEST 123456', font=synthetic_font(), fill='black')
    source = tmp_path / 'synthetic-image.pdf'
    image.save(source, 'PDF', resolution=150)
    result = extract_pdf_document(source.name, source.read_bytes(), regular_pages=1, ocr_pages=1, force_ocr=True)
    assert 'SYNTHETIC SCANNER TEST 123456' in result['text']
    assert result['meta']['used_ocr'] is True
    assert result['meta']['ocr_status'] == 'completed'
    assert result['meta']['ocr_pages'] == 1
    assert not result['meta']['page_errors']


def image_only_pdf():
    from io import BytesIO
    image = Image.new('RGB', (1800, 800), 'white')
    ImageDraw.Draw(image).text((50, 80), 'SYNTHETIC SCANNER TEST 123456', font=synthetic_font(), fill='black')
    out = BytesIO()
    image.save(out, 'PDF', resolution=150)
    return out.getvalue()


def test_regular_scan_recommends_without_invoking_ocr(monkeypatch):
    from forge_backend.services import scanner_intake
    original = image_only_pdf()
    def forbidden(*args, **kwargs):
        pytest.fail('Native scan must never start an OCR subprocess')
    monkeypatch.setattr(scanner_intake.subprocess, 'run', forbidden)
    result = extract_pdf_document('image.pdf', original, regular_pages=10, ocr_pages=0)
    assert result['meta']['ocr_status'] == 'recommended'
    assert result['meta']['ocr_attempted_pages'] == 0
    assert not result['meta']['used_ocr']
    assert not result['text'].strip()


def test_manual_weak_page_ocr_actually_reads_image():
    if not shutil.which('pdftoppm') or not shutil.which('tesseract'):
        pytest.skip('Poppler and Tesseract required')
    result = extract_pdf_document('image.pdf', image_only_pdf(), regular_pages=10, ocr_pages=1)
    assert 'SYNTHETIC SCANNER TEST 123456' in result['text']
    assert result['meta']['ocr_status'] == 'completed'
    assert result['meta']['ocr_attempted_pages'] == 1
    assert result['meta']['used_ocr']


def test_image_conversion_hash_is_stable_for_second_pass():
    from io import BytesIO
    from forge_backend.services.scanner_intake import unpack_inputs
    out = BytesIO(); Image.new('RGB', (30, 30), 'white').save(out, 'PNG')
    inputs = [('original.png', out.getvalue())]
    assert unpack_inputs(inputs) == unpack_inputs(inputs)


def test_corrupt_empty_and_password_protected_pdf(tmp_path):
    import subprocess
    from test_scanner_intake_end_to_end import pdf_with_lines
    for content in (b'', b'not pdf', b'%PDF-1.4\ncorrupt'):
        result = extract_pdf_document('bad.pdf', content, 8, 0)
        assert result['meta']['read_error'] and not result['text']
    empty = extract_pdf_document('blank.pdf', pdf_with_lines(), 8, 0)
    assert not empty['text'].strip() and not empty['meta']['used_ocr']
    if not shutil.which('gs'):
        pytest.skip('Ghostscript is required to generate the password-protected fixture')
    source = tmp_path / 'plain.pdf'; source.write_bytes(pdf_with_lines('Synthetic protected statement'))
    protected = tmp_path / 'protected.pdf'
    subprocess.run(['gs', '-q', '-dBATCH', '-dNOPAUSE', '-sDEVICE=pdfwrite',
                    '-sOwnerPassword=fixture-owner', '-sUserPassword=fixture-user',
                    '-dEncryptionR=3', '-dKeyLength=128', f'-sOutputFile={protected}', str(source)],
                   check=True, timeout=15, capture_output=True)
    result = extract_pdf_document('protected.pdf', protected.read_bytes(), 8, 0)
    assert result['meta']['read_error'] and not result['text']


def test_mixed_pdf_ocr_targets_only_weak_pages(monkeypatch):
    import subprocess
    from io import BytesIO
    import pypdfium2 as pdfium
    from test_scanner_intake_end_to_end import pdf_with_lines
    if not shutil.which('pdftoppm') or not shutil.which('tesseract'):
        pytest.skip('Poppler and Tesseract required')
    native_text = 'Native digital statement text must remain unchanged during the explicit OCR pass. ' * 2
    native = pdfium.PdfDocument(pdf_with_lines(native_text))
    scanned = pdfium.PdfDocument(image_only_pdf())
    merged = pdfium.PdfDocument.new(); out = BytesIO()
    try:
        merged.import_pages(native); merged.import_pages(scanned); merged.save(out)
    finally:
        merged.close(); native.close(); scanned.close()
    calls = []
    original = subprocess.run
    def tracked(args, *a, **kw):
        if args[0] == 'pdftoppm':
            calls.append(args[args.index('-f')+1])
        return original(args, *a, **kw)
    monkeypatch.setattr(subprocess, 'run', tracked)
    first = extract_pdf_document('mixed.pdf', out.getvalue(), 8, 0)
    assert first['meta']['ocr_status'] == 'recommended' and calls == []
    second = extract_pdf_document('mixed.pdf', out.getvalue(), 8, 1)
    assert calls == ['2']
    assert first['first_page_text'] == second['first_page_text']
    assert 'SYNTHETIC SCANNER TEST 123456' in second['text']
    assert second['meta']['ocr_status'] == 'completed'
