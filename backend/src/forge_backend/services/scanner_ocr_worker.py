"""One-document forced-OCR subprocess. Uses only bounded external PDF tools."""
from __future__ import annotations
import json, subprocess, sys
from pathlib import Path


def _run(args, *, data: bytes | None = None, timeout: int = 12):
    try:
        return subprocess.run(args, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=timeout, check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None


def main() -> int:
    if len(sys.argv) != 6:
        return 2
    source_path, output_path, name, regular_pages, ocr_pages = sys.argv[1:]
    content = Path(source_path).read_bytes()
    max_ocr = max(0, int(ocr_pages))
    result = {"source_id": name, "name": name, "mime_type": "application/pdf", "text": "",
              "first_page_text": "", "content_base64": "", "meta": {"pages": 0, "used_ocr": False}}
    # Forced OCR deliberately avoids in-process PDF libraries and Poppler.
    # Protected corpus PDFs can wedge those renderers after repeated use.
    texts=[]; attempted=0; used=0; page_errors=[]; unavailable=False
    for page in range(1, max_ocr + 1):
        rendered = _run(["gs", "-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-sDEVICE=pnggray", "-r120",
                         f"-dFirstPage={page}", f"-dLastPage={page}", "-sOutputFile=-", source_path], timeout=12)
        if not rendered or rendered.returncode != 0 or not rendered.stdout:
            page_errors.append(page); unavailable=True; continue
        attempted += 1
        ocr = _run(["tesseract", "stdin", "stdout"], data=rendered.stdout, timeout=20)
        if not ocr or ocr.returncode != 0:
            page_errors.append(page); unavailable=True; continue
        text=ocr.stdout.decode("utf-8","replace")
        texts.append(text)
        if text.strip(): used += 1
    result["text"]="\n".join(texts)
    result["first_page_text"]=texts[0] if texts else ""
    result["meta"].update({"used_ocr": bool(used), "ocr_pages": attempted, "ocr_attempted_pages": attempted,
                           "ocr_chars": len(result["text"]), "embedded_chars": 0, "page_errors": page_errors,
                           "ocr_status": "completed" if used else "unavailable" if unavailable else "no_text"})
    if not result["text"].strip(): result["meta"]["read_error"]="PDF contains no readable OCR text"
    Path(output_path).write_text(json.dumps(result), encoding="utf-8")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
