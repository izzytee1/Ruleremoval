"""Bounded PDF, image, and ZIP text acquisition for the backend-owned v44 core."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path, PurePosixPath
import stat
import hashlib
import json
import os
import signal
import sys
import tempfile
import subprocess
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
from zlib import error as ZlibError


MAX_ARCHIVE_MEMBERS = 1000
MAX_ZIP_DEPTH = 3
MAX_INTAKE_BYTES = 48 * 1024 * 1024
ABSOLUTE_MAX_INTAKE_BYTES = 256 * 1024 * 1024
READ_CHUNK_BYTES = 1024 * 1024
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".tif", ".tiff")
OCR_REVIEW_STATUSES = frozenset({"recommended", "needs_ocr", "partial", "unavailable", "no_text", "timeout", "failed"})


def is_ocr_recommended(status: str | None) -> bool:
    return str(status or "").replace("-", "_") in OCR_REVIEW_STATUSES


class ScannerIntakeError(ValueError):
    pass


def _safe_name(name: str) -> str:
    normalized = name.replace("\\", "/")
    path = PurePosixPath(normalized)
    if not normalized or path.is_absolute() or ".." in path.parts or ":" in normalized or "\x00" in normalized:
        raise ScannerIntakeError("Unsafe archive member path")
    return str(path)


def unpack_inputs(inputs: list[tuple[str, bytes]], *, max_bytes: int = MAX_INTAKE_BYTES,
                  source_hashes: dict[str, str] | None = None) -> list[tuple[str, bytes]]:
    """Bound input, cumulative archive expansion (including nested ZIPs), and retained PDFs independently."""
    max_bytes = min(max_bytes, ABSOLUTE_MAX_INTAKE_BYTES)
    if max_bytes <= 0 or sum(len(content) for _, content in inputs) > max_bytes:
        raise ScannerIntakeError("Scanner input exceeds the byte limit")
    output: list[tuple[str, bytes]] = []
    hashes: dict[str, str] = {}
    archive_members = 0
    expanded_bytes = 0
    output_bytes = 0

    def visit(name: str, content: bytes, depth: int) -> None:
        nonlocal archive_members, expanded_bytes, output_bytes
        name = _safe_name(name)
        if name.lower().endswith(".zip"):
            if depth >= MAX_ZIP_DEPTH:
                raise ScannerIntakeError("Nested ZIP depth limit exceeded")
            try:
                with ZipFile(BytesIO(content)) as archive:
                    members = archive.infolist()
                    archive_members += len(members)
                    if archive_members > MAX_ARCHIVE_MEMBERS:
                        raise ScannerIntakeError("Too many ZIP members")
                    for member in members:
                        if member.is_dir():
                            continue
                        member_name = _safe_name(member.filename)
                        mode = member.external_attr >> 16
                        if stat.S_ISLNK(mode) or member.flag_bits & 1:
                            raise ScannerIntakeError("ZIP links and encrypted members are not supported")
                        # These codecs support bounded decompression in Python's ZipExtFile.
                        # Other codecs can allocate an unbounded output buffer/dictionary.
                        if member.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
                            raise ScannerIntakeError("ZIP compression method is not supported")
                        if member.file_size > 100 * member.compress_size:
                            raise ScannerIntakeError("ZIP compression ratio exceeds limit")
                        if member.file_size > max_bytes - expanded_bytes:
                            raise ScannerIntakeError("Cumulative ZIP expansion exceeds the byte limit")
                        with archive.open(member) as stream, BytesIO() as buffer:
                            remaining = member.file_size
                            while remaining:
                                chunk = stream.read(min(READ_CHUNK_BYTES, remaining))
                                if not chunk:
                                    raise ScannerIntakeError("ZIP member size mismatch")
                                buffer.write(chunk)
                                remaining -= len(chunk)
                                expanded_bytes += len(chunk)
                            if stream.read(1):
                                raise ScannerIntakeError("ZIP member size mismatch")
                            data = buffer.getvalue()
                        visit(f"{name[:-4]}/{member_name}", data, depth + 1)
            except (BadZipFile, EOFError, ZlibError) as exc:
                raise ScannerIntakeError("Corrupt ZIP archive") from exc
            return
        # Hash original document bytes, not the derived PDF (image metadata and
        # encoding are otherwise lost before the manual OCR identity check).
        digest = hashlib.sha256(content).hexdigest()
        if name.lower().endswith(IMAGE_SUFFIXES):
            if len(content) > 32 * 1024 * 1024:
                raise ScannerIntakeError("Image exceeds the scanner limit")
            from PIL import Image, UnidentifiedImageError
            try:
                with Image.open(BytesIO(content)) as image:
                    if image.width * image.height > 20_000_000:
                        raise ScannerIntakeError("Image dimensions exceed the scanner limit")
                    converted = image.convert("RGB")
                    try:
                        pdf_output = BytesIO()
                        converted.save(pdf_output, format="PDF", creationDate=None, modDate=None)
                        content = pdf_output.getvalue()
                    finally:
                        converted.close()
            except ScannerIntakeError:
                raise
            except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
                raise ScannerIntakeError("Image cannot be opened") from exc
            name += ".pdf"
        if not name.lower().endswith(".pdf"):
            raise ScannerIntakeError("Only PDF or image documents are supported inside a scan")
        if name in hashes:
            raise ScannerIntakeError("Duplicate document path")
        if len(name) > 500:
            raise ScannerIntakeError("Scanner document path exceeds the length limit")
        if len(content) > max_bytes - output_bytes:
            raise ScannerIntakeError("Total expanded PDF output exceeds the byte limit")
        output_bytes += len(content)
        hashes[name] = digest
        output.append((name, content))

    for name, content in inputs:
        visit(name, content, 0)
    if not output:
        raise ScannerIntakeError("No PDF or image documents were supplied")
    if source_hashes is not None:
        source_hashes.update(hashes)
    return output


def _extract_pdf_document_local(name: str, content: bytes, regular_pages: int, ocr_pages: int) -> dict:
    """Acquire PDF text in the current process. OCR page tools have their own hard timeouts."""
    source_id = _safe_name(name)
    result = {"source_id": source_id, "name": source_id, "mime_type": "application/pdf",
              "text": "", "first_page_text": "", "content_base64": "", "meta": {"pages": 0, "used_ocr": False}}
    if b"%PDF-" not in content[:1024]:
        result["meta"]["read_error"] = "PDF header missing"
        return result
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise ScannerIntakeError("PDF extraction dependency pypdfium2 is unavailable") from exc
    try:
        pdf = pdfium.PdfDocument(content)
    except Exception as exc:
        result["meta"]["read_error"] = f"PDF cannot be opened: {type(exc).__name__}"
        return result
    try:
        page_count = len(pdf)
        result["meta"]["pages"] = page_count
        result["meta"]["page_errors"] = []
        text_parts: list[str] = []
        first_page = ""
        ocr_used = 0
        ocr_attempted = 0
        ocr_chars = 0
        embedded_chars = 0
        ocr_unavailable = False
        weak_pages = 0
        # Keep the configured page budget, but for long statements include the final
        # pages where many banks print monthly totals/reconciliation summaries.
        budget = min(page_count, regular_pages)
        if page_count > budget and budget >= 4:
            head = max(2, budget - 2)
            page_indexes = list(range(head)) + list(range(max(head, page_count - (budget - head)), page_count))
        else:
            page_indexes = list(range(budget))
        for index in page_indexes:
            try:
                page = pdf[index]
                try:
                    text_page = page.get_textpage()
                    try:
                        extracted = text_page.get_text_bounded() or ""
                    finally:
                        text_page.close()
                    embedded_chars += len(extracted)
                    # The regular pass has a zero OCR budget. Weak pages remain
                    # visible as recommendations; no image rendering is performed.
                    weak = len("".join(ch for ch in extracted if ch.isalnum())) < 80 and bool(extracted.strip() or next(iter(page.get_objects()), None) is not None)
                    if weak:
                        weak_pages += 1
                    if weak and ocr_attempted < ocr_pages:
                        ocr_attempted += 1
                        # Render OCR pages in a bounded external process. Some malformed/
                        # protected PDFs can hang pdfium's in-process renderer indefinitely;
                        # pdftoppm gives the scanner a hard timeout so one PDF cannot stall a job.
                        try:
                            rendered = subprocess.run(
                                ["pdftoppm", "-f", str(index + 1), "-l", str(index + 1),
                                 "-singlefile", "-gray", "-r", "120", "-png", "-"],
                                input=content, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=12, check=False,
                            )
                        except (FileNotFoundError, subprocess.TimeoutExpired):
                            ocr_unavailable = True
                        else:
                            if rendered.returncode != 0 or not rendered.stdout:
                                ocr_unavailable = True
                            else:
                                try:
                                    proc = subprocess.run(["tesseract", "stdin", "stdout"], input=rendered.stdout,
                                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                                          env={**os.environ, "OMP_THREAD_LIMIT": "1"}, timeout=20, check=False)
                                except (FileNotFoundError, subprocess.TimeoutExpired):
                                    ocr_unavailable = True
                                else:
                                    if proc.returncode == 0:
                                        recovered = proc.stdout.decode("utf-8", errors="replace")
                                        if recovered.strip():
                                            extracted = recovered
                                            ocr_used += 1
                                            ocr_chars += len(recovered)
                                    else:
                                        ocr_unavailable = True
                    if index == 0:
                        first_page = extracted
                    text_parts.append(extracted)
                finally:
                    page.close()
            except Exception:
                result["meta"]["page_errors"].append(index + 1)
        result["text"] = "\n".join(text_parts)
        result["first_page_text"] = first_page
        result["meta"].update({"used_ocr": bool(ocr_used), "ocr_pages": ocr_attempted,
                               "embedded_chars": embedded_chars, "ocr_chars": ocr_chars,
                               "ocr_attempted_pages": ocr_attempted,
                               "ocr_status": ("recommended" if not ocr_pages and weak_pages else
                                              "partial" if ocr_used and ocr_used < weak_pages else
                                              "completed" if ocr_used else "unavailable" if ocr_unavailable else
                                              "no_text" if ocr_attempted else "not_needed")})
        if not result["text"].strip() and result["meta"]["ocr_status"] != "recommended":
            result["meta"]["read_error"] = (
                "PDF contains no readable text; OCR unavailable" if ocr_unavailable
                else "PDF contains no readable text"
            )
        return result
    finally:
        pdf.close()



def extract_pdf_document(name: str, content: bytes, regular_pages: int, ocr_pages: int, force_ocr: bool = False) -> dict:
    """Acquire text; forced OCR is isolated so one PDF can never stall the scanner job."""
    if not force_ocr:
        return _extract_pdf_document_local(name, content, regular_pages, ocr_pages)

    safe_name = _safe_name(name)
    with tempfile.TemporaryDirectory(prefix="forge-ocr-") as tmp:
        source_path = os.path.join(tmp, "source.pdf")
        output_path = os.path.join(tmp, "result.json")
        with open(source_path, "wb") as stream:
            stream.write(content)
        command = [sys.executable, "-m", "forge_backend.services.scanner_ocr_worker",
                   source_path, output_path, safe_name, str(regular_pages), str(ocr_pages)]
        worker_env = os.environ.copy()
        source_root = str(Path(__file__).resolve().parents[2])
        worker_env["PYTHONPATH"] = source_root + (os.pathsep + worker_env["PYTHONPATH"] if worker_env.get("PYTHONPATH") else "")
        process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=worker_env, start_new_session=True)
        try:
            process.wait(timeout=50)
        except subprocess.TimeoutExpired:
            # The page renderer and Tesseract have their own hard timeouts; kill the
            # document worker and allow any current page tool to hit that bounded timeout.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                process.kill()
            process.wait(timeout=5)
            return {
                "source_id": safe_name, "name": safe_name, "mime_type": "application/pdf",
                "text": "", "first_page_text": "", "content_base64": "",
                "meta": {"pages": 0, "used_ocr": False, "ocr_status": "timeout",
                         "read_error": "OCR document timeout"},
            }
        if process.returncode == 0 and os.path.exists(output_path):
            try:
                payload = json.loads(open(output_path, encoding="utf-8").read())
                payload["content_base64"] = ""
                return payload
            except (OSError, json.JSONDecodeError):
                pass
        detail = ""
        return {
            "source_id": safe_name, "name": safe_name, "mime_type": "application/pdf",
            "text": "", "first_page_text": "", "content_base64": "",
            "meta": {"pages": 0, "used_ocr": False, "ocr_status": "failed",
                     "read_error": f"OCR worker failed: {detail or process.returncode}"},
        }
