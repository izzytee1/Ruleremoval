"""Bounded, read-only OOXML import for one ordinary lead worksheet.
No formulas, macros, external relationships or disk extraction. No storage.
"""
from io import BytesIO
import posixpath
import re
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

MAX_UPLOAD = 10 * 1024 * 1024
MAX_EXPANDED = 32 * 1024 * 1024
NS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
REL = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
PKG = '{http://schemas.openxmlformats.org/package/2006/relationships}'


def read_lead_workbook(data: bytes) -> list[list[str | None]]:
    if not data or len(data) > MAX_UPLOAD:
        raise ValueError('Choose an XLSX file up to 10 MB')
    try:
        with ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            names = {entry.filename for entry in entries}
            if len(entries) > 256 or len(names) != len(entries) or sum(entry.file_size for entry in entries) > MAX_EXPANDED:
                raise ValueError('Workbook exceeds safe archive limits')
            for entry in entries:
                name = entry.filename
                if (name.startswith('/') or '\\' in name or '..' in name.split('/') or entry.flag_bits & 1
                    or any(x in name.lower() for x in ('vbaproject', 'externallinks', 'embeddings', 'activex'))):
                    raise ValueError('Unsafe workbook content')
            def xml(name):
                if name not in names:
                    raise ValueError('Workbook is missing a required XML part')
                raw = archive.read(name)
                # Reject alternative encodings and all declarations before parsing.
                text = raw.decode('utf-8-sig')
                if '\x00' in text or re.search(r'<!\s*(?:DOCTYPE|ENTITY)', text, re.I):
                    raise ValueError('Unsafe workbook XML')
                return ET.fromstring(text)
            for name in names:
                if name.endswith('.rels'):
                    if any(rel.get('TargetMode', '').lower() == 'external' for rel in xml(name)):
                        raise ValueError('External workbook relationships are not supported')
            workbook = xml('xl/workbook.xml')
            sheets = workbook.findall(f'{NS}sheets/{NS}sheet')
            if len(sheets) != 1 or sheets[0].get('state', 'visible') != 'visible':
                raise ValueError('Use one visible worksheet per import')
            rels = xml('xl/_rels/workbook.xml.rels')
            sheet_id = sheets[0].get(REL + 'id')
            targets = [rel.get('Target', '') for rel in rels if rel.get('Id') == sheet_id and rel.get('Type', '').endswith('/worksheet')]
            if len(targets) != 1:
                raise ValueError('Invalid worksheet relationship')
            target = targets[0]
            path = posixpath.normpath(target.lstrip('/') if target.startswith('/') else 'xl/' + target)
            if not path.startswith('xl/worksheets/') or not path.endswith('.xml'):
                raise ValueError('Invalid worksheet path')
            strings = []
            if 'xl/sharedStrings.xml' in names:
                strings = [''.join(node.text or '' for node in item.iter(NS + 't')) for item in xml('xl/sharedStrings.xml').findall(NS + 'si')]
                if len(strings) > 32000 or any(len(item)>4000 for item in strings):
                    raise ValueError('Workbook shared strings exceed limits')
            sheet = xml(path)
            if sheet.find('.//' + NS + 'f') is not None:
                raise ValueError('Formulas are not supported; paste values into a new worksheet')
            if sheet.find(NS + 'mergeCells') is not None:
                raise ValueError('Merged cells are not supported')
            rows = []
            previous_row = 0
            for row in sheet.findall(f'{NS}sheetData/{NS}row'):
                row_num = int(row.get('r', '0'))
                if row_num <= previous_row or row_num > 501:
                    raise ValueError('Use a header and at most 500 rows')
                while len(rows) < row_num - 1:
                    rows.append([])
                previous_row = row_num
                cells = {}
                for cell in row.findall(NS + 'c'):
                    match = re.fullmatch(r'([A-Z]{1,3})([1-9][0-9]*)', cell.get('r', ''))
                    if not match or int(match[2]) != row_num:
                        raise ValueError('Invalid cell reference')
                    col = 0
                    for ch in match[1]:
                        col = col * 26 + ord(ch) - 64
                    if col > 64 or col in cells:
                        raise ValueError('Use at most 64 columns with unique cell references')
                    kind = cell.get('t', 'n')
                    value = cell.findtext(NS + 'v')
                    if kind == 'inlineStr':
                        value = ''.join(node.text or '' for node in cell.iter(NS + 't'))
                    elif kind == 's':
                        index = int(value or '-1')
                        if index < 0 or index >= len(strings):
                            raise ValueError('Invalid shared string index')
                        value = strings[index]
                    elif kind not in ('n', 'str'):
                        raise ValueError('Unsupported cell type; use plain text or numbers')
                    if value is not None and len(value) > 4000:
                        raise ValueError('Workbook cell exceeds text limit')
                    cells[col] = value
                rows.append([cells.get(i) for i in range(1, max(cells, default=0)+1)])
            if len(rows) < 2:
                raise ValueError('Workbook must contain a header and data')
            return rows
    except (BadZipFile, ET.ParseError, UnicodeError, KeyError, TypeError, RuntimeError, NotImplementedError) as exc:
        raise ValueError('Invalid or unsupported XLSX workbook') from exc
