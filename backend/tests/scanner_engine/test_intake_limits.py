"""Real archive bytes, small explicit limits, no DB or provider dependencies."""
from io import BytesIO
import hashlib
import random
import stat
import struct
from zipfile import ZIP_BZIP2, ZIP_DEFLATED, ZIP_LZMA, ZIP_STORED, ZipFile, ZipInfo

import pytest
from PIL import Image, PngImagePlugin
from forge_backend.services import scanner_intake as intake


def archive(*members, compression=ZIP_DEFLATED):
    out = BytesIO()
    with ZipFile(out, 'w', compression) as z:
        for name, content in members:
            z.writestr(name, content)
    return out.getvalue()


def compressible(size):
    # Moderate compression, below the individual 100:1 guard.
    return random.Random(7).randbytes(1024) * (size // 1024)


def test_combined_expansion_rejected_before_opening_oversize_member(monkeypatch):
    data = compressible(8192)
    raw = archive(('one.pdf', data), ('two.pdf', data))
    opened = []
    original = ZipFile.open
    def tracked(self, member, *args, **kwargs):
        opened.append(member.filename)
        return original(self, member, *args, **kwargs)
    monkeypatch.setattr(ZipFile, 'open', tracked)
    with pytest.raises(intake.ScannerIntakeError, match='Cumulative ZIP expansion'):
        intake.unpack_inputs([('batch.zip', raw)], max_bytes=12000)
    assert opened == ['one.pdf']


def test_nested_archive_bytes_count_even_when_not_retained():
    data = compressible(8192)
    inner = archive(('one.pdf', data))
    outer = archive(('inner.zip', inner))
    with pytest.raises(intake.ScannerIntakeError, match='Cumulative ZIP expansion'):
        intake.unpack_inputs([('outer.zip', outer)], max_bytes=len(data))
    assert intake.unpack_inputs([('outer.zip', outer)], max_bytes=len(inner)+len(data)) == [('outer/inner/one.pdf', data)]


def test_budget_shared_across_top_level_archives_and_direct_output():
    data = compressible(8192)
    raw = archive(('one.pdf', data))
    with pytest.raises(intake.ScannerIntakeError, match='Cumulative ZIP expansion'):
        intake.unpack_inputs([('a.zip', raw), ('b.zip', raw)], max_bytes=12000)
    with pytest.raises(intake.ScannerIntakeError, match='Total expanded PDF output'):
        intake.unpack_inputs([('a.zip', raw), ('b.pdf', data)], max_bytes=12000)
    assert len(intake.unpack_inputs([('a.zip', raw), ('b.pdf', data)], max_bytes=16384)) == 2


def test_direct_input_exact_boundary():
    assert intake.unpack_inputs([('a.pdf', b'1234')], max_bytes=4) == [('a.pdf', b'1234')]
    with pytest.raises(intake.ScannerIntakeError, match='input exceeds'):
        intake.unpack_inputs([('a.pdf', b'12345')], max_bytes=4)


def test_reads_are_bounded(monkeypatch):
    data = compressible(8192)
    raw = archive(('a.pdf', data))
    monkeypatch.setattr(intake, 'READ_CHUNK_BYTES', 256)
    from zipfile import ZipExtFile
    original = ZipExtFile.read
    calls = []
    def tracked(self, n=-1):
        calls.append(n)
        return original(self, n)
    monkeypatch.setattr(ZipExtFile, 'read', tracked)
    assert intake.unpack_inputs([('a.zip', raw)]) == [('a/a.pdf', data)]
    assert len(calls) > 1 and all(0 < n <= 256 for n in calls)


@pytest.mark.parametrize('compression', [ZIP_BZIP2, ZIP_LZMA])
def test_unbounded_decompressors_are_rejected(compression):
    raw = archive(('a.pdf', b'abc'), compression=compression)
    with pytest.raises(intake.ScannerIntakeError, match='compression method'):
        intake.unpack_inputs([('a.zip', raw)])


def test_depth_and_member_limits(monkeypatch):
    inner = archive(('a.pdf', b'abc'))
    double = archive(('inner.zip', inner))
    triple = archive(('double.zip', double))
    assert len(intake.unpack_inputs([('triple.zip', triple)])) == 1
    with pytest.raises(intake.ScannerIntakeError, match='depth'):
        intake.unpack_inputs([('four.zip', archive(('triple.zip', triple)))])
    monkeypatch.setattr(intake, 'MAX_ARCHIVE_MEMBERS', 2)
    with pytest.raises(intake.ScannerIntakeError, match='Too many ZIP members'):
        intake.unpack_inputs([('triple.zip', triple)])


@pytest.mark.parametrize('name', ['../a.pdf', '/a.pdf', 'C:/a.pdf', 'x/../../a.pdf', '..\\a.pdf'])
def test_traversal_paths(name):
    with pytest.raises(intake.ScannerIntakeError, match='Unsafe archive member'):
        intake.unpack_inputs([('a.zip', archive((name, b'abc')))])


def test_links_encryption_duplicate_and_ratio_rejected():
    link = ZipInfo('link.pdf'); link.create_system = 3; link.external_attr = (stat.S_IFLNK | 0o777) << 16
    with pytest.raises(intake.ScannerIntakeError, match='links and encrypted'):
        intake.unpack_inputs([('a.zip', archive((link, b'a.pdf')))])
    raw = bytearray(archive(('a.pdf', b'abc'), compression=ZIP_STORED))
    # Set the encrypted flag in both file and central headers. No secret needed.
    for signature, offset in [(b'PK\x03\x04', 6), (b'PK\x01\x02', 8)]:
        position = raw.index(signature) + offset
        struct.pack_into('<H', raw, position, 1)
    with pytest.raises(intake.ScannerIntakeError, match='links and encrypted'):
        intake.unpack_inputs([('a.zip', bytes(raw))])
    with pytest.raises(intake.ScannerIntakeError, match='Duplicate document path'):
        intake.unpack_inputs([('a.pdf', b'a'), ('a.pdf', b'b')])
    with pytest.raises(intake.ScannerIntakeError, match='compression ratio'):
        intake.unpack_inputs([('a.zip', archive(('a.pdf', b'x'*65536)))])


def test_corruption_empty_and_long_path():
    raw = bytearray(archive(('a.pdf', b'abc'), compression=ZIP_STORED))
    raw[raw.index(b'abc')] ^= 1  # CRC mismatch
    for bad in (b'not zip', bytes(raw)):
        with pytest.raises(intake.ScannerIntakeError, match='Corrupt ZIP'):
            intake.unpack_inputs([('a.zip', bad)])
    with pytest.raises(intake.ScannerIntakeError, match='No PDF'):
        intake.unpack_inputs([('a.zip', archive())])
    with pytest.raises(intake.ScannerIntakeError, match='path exceeds'):
        intake.unpack_inputs([('a'*501+'.pdf', b'abc')])


def test_original_image_hash_and_converted_output_limit():
    def png(label):
        out = BytesIO(); meta = PngImagePlugin.PngInfo(); meta.add_text('fixture', label)
        Image.new('RGB', (30, 30), 'white').save(out, 'PNG', pnginfo=meta)
        return out.getvalue()
    a, b = png('one'), png('two')
    h1, h2 = {}, {}
    first = intake.unpack_inputs([('a.png', a)], source_hashes=h1)
    second = intake.unpack_inputs([('a.png', b)], source_hashes=h2)
    assert first == second  # image content identical after conversion
    assert h1 == {'a.png.pdf': hashlib.sha256(a).hexdigest()}
    assert h2 == {'a.png.pdf': hashlib.sha256(b).hexdigest()}
    assert h1 != h2
    with pytest.raises(intake.ScannerIntakeError, match='Total expanded PDF output'):
        intake.unpack_inputs([('a.png', a)], max_bytes=len(a))
