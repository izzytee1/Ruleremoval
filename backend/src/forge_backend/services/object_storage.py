from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterator
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from forge_backend.core.config import settings


@dataclass(frozen=True)
class StoredObject:
    key: str
    size_bytes: int
    sha256: str
    content_type: str
    backend: str


class StorageError(RuntimeError):
    pass


class RangeNotSatisfiable(StorageError):
    def __init__(self, total: int | None = None) -> None:
        super().__init__("Requested byte range is not satisfiable")
        self.total = total


def safe_filename(value: str) -> str:
    name = Path(value or "document").name.strip().replace("\x00", "")
    cleaned = "".join(ch if ch.isalnum() or ch in {"-", "_", ".", " "} else "_" for ch in name)
    return (cleaned.strip(" .") or "document")[:240]


def content_type_for(name: str, supplied: str | None = None) -> str:
    if supplied and supplied != "application/octet-stream":
        return supplied
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def verified_content_type(fileobj: BinaryIO, name: str, supplied: str | None) -> str:
    """Check actual bytes against the allowed type, without consuming the upload."""
    expected = content_type_for(name, supplied).lower().split(";", 1)[0].strip()
    position = fileobj.tell()
    try:
        header = fileobj.read(512)
        fileobj.seek(0, 2)
        size = fileobj.tell() - position
        fileobj.seek(position)
        if size == 0:
            raise ValueError("Empty files are not allowed")
        if header.startswith(b"%PDF-"):
            actual = "application/pdf"
        elif header.startswith(b"\x89PNG\r\n\x1a\n"):
            actual = "image/png"
        elif header.startswith(b"\xff\xd8\xff"):
            actual = "image/jpeg"
        elif header.startswith(b"RIFF") and header[8:12] == b"WEBP":
            actual = "image/webp"
        elif header.startswith((b"PK\x03\x04", b"PK\x05\x06")):
            actual = "application/zip"
        else:
            try:
                text = header.decode("utf-8")
            except UnicodeDecodeError:
                actual = "application/octet-stream"
            else:
                actual = "text/plain" if "\x00" not in text and not any(ord(c) < 32 and c not in "\r\n\t" for c in text) else "application/octet-stream"
        office = {
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "word/document.xml",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xl/workbook.xml",
        }
        try:
            if actual == "application/zip" and not zipfile.is_zipfile(fileobj):
                raise ValueError("Invalid ZIP file")
            if expected in office and actual == "application/zip":
                with zipfile.ZipFile(fileobj) as archive:
                    if office[expected] not in archive.namelist():
                        raise ValueError("File contents do not match the claimed type")
                actual = expected
        except zipfile.BadZipFile as exc:
            raise ValueError("Invalid ZIP file") from exc
        if expected in {"text/csv", "text/plain"} and actual == "text/plain":
            actual = expected
        if actual != expected:
            raise ValueError("File contents do not match the claimed type")
        return actual
    finally:
        fileobj.seek(position)


def object_key(lead_external_id: str, document_id: str, filename: str) -> str:
    lead_part = "".join(ch for ch in lead_external_id if ch.isalnum() or ch in {"-", "_"})[:128] or "lead"
    return f"leads/{lead_part}/{document_id}/{safe_filename(filename)}"


class ObjectStorage:
    def put(self, key: str, fileobj: BinaryIO, content_type: str) -> StoredObject:
        raise NotImplementedError

    def put_unbounded(self, key: str, fileobj: BinaryIO, content_type: str) -> StoredObject:
        """Scanner-only source persistence without the general document upload byte cap."""
        raise NotImplementedError

    def open(self, key: str, byte_range: tuple[int, int] | None = None) -> tuple[Iterator[bytes], int, int, int]:
        raise NotImplementedError

    def delete(self, key: str) -> None:
        raise NotImplementedError


class LocalObjectStorage(ObjectStorage):
    def __init__(self, root: str) -> None:
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        candidate = (self.root / key).resolve()
        if self.root not in candidate.parents:
            raise StorageError("Invalid storage key")
        return candidate

    def _put(self, key: str, fileobj: BinaryIO, content_type: str, limit: int | None) -> StoredObject:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        size = 0
        # Match the remote store's no-upsert contract. Never truncate or remove
        # an existing document when a duplicate or failed upload occurs.
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        except FileExistsError as exc:
            raise StorageError("Stored file already exists") from exc
        try:
            with os.fdopen(fd, "wb") as output:
                while chunk := fileobj.read(1024 * 1024):
                    size += len(chunk)
                    if limit is not None and size > limit:
                        raise StorageError("File exceeds the configured upload limit")
                    digest.update(chunk)
                    output.write(chunk)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return StoredObject(key=key, size_bytes=size, sha256=digest.hexdigest(), content_type=content_type, backend="local")

    def put(self, key: str, fileobj: BinaryIO, content_type: str) -> StoredObject:
        return self._put(key, fileobj, content_type, settings.max_upload_bytes)

    def put_unbounded(self, key: str, fileobj: BinaryIO, content_type: str) -> StoredObject:
        return self._put(key, fileobj, content_type, None)

    def open(self, key: str, byte_range: tuple[int, int] | None = None) -> tuple[Iterator[bytes], int, int, int]:
        path = self._path(key)
        if not path.is_file():
            raise StorageError("Stored file not found")
        total = path.stat().st_size
        if byte_range is not None and (total == 0 or byte_range[0] >= total):
            raise RangeNotSatisfiable(total)
        start, end = byte_range or (0, max(total - 1, 0))
        start = max(0, min(start, total))
        end = max(start, min(end, max(total - 1, 0)))

        def iterator() -> Iterator[bytes]:
            with path.open("rb") as source:
                source.seek(start)
                remaining = end - start + 1
                while remaining > 0:
                    chunk = source.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk

        return iterator(), total, start, end

    def delete(self, key: str) -> None:
        path = self._path(key)
        path.unlink(missing_ok=True)
        parent = path.parent
        while parent != self.root:
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent


class SupabaseObjectStorage(ObjectStorage):
    def __init__(self, bucket: str | None = None) -> None:
        selected_bucket = (bucket or settings.storage_bucket).strip()
        if not selected_bucket:
            raise StorageError("A Supabase Storage bucket is required")
        if not settings.supabase_url or not settings.supabase_service_key:
            raise StorageError("FORGE_SUPABASE_URL and FORGE_SUPABASE_SERVICE_KEY are required for Supabase Storage")
        self.bucket = selected_bucket
        self.base_url = settings.supabase_url.rstrip("/") + "/storage/v1"
        self.service_key = settings.supabase_service_key

    def _object_url(self, key: str) -> str:
        return f"{self.base_url}/object/{quote(self.bucket, safe='')}/{quote(key, safe='/')}"

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self.service_key}", "apikey": self.service_key}
        if extra:
            headers.update(extra)
        return headers

    @staticmethod
    def _storage_error(action: str, exc: HTTPError | URLError) -> StorageError:
        return StorageError(f"Supabase Storage {action} failed")

    def put(self, key: str, fileobj: BinaryIO, content_type: str) -> StoredObject:
        digest = hashlib.sha256()
        size = 0
        chunks: list[bytes] = []
        while chunk := fileobj.read(1024 * 1024):
            size += len(chunk)
            if size > settings.max_upload_bytes:
                raise StorageError("File exceeds the configured upload limit")
            digest.update(chunk)
            chunks.append(chunk)
        body = b"".join(chunks)
        request = Request(self._object_url(key), data=body, headers=self._headers({"Content-Type": content_type, "x-upsert": "false"}), method="POST")
        try:
            with urlopen(request, timeout=60):
                pass
        except (HTTPError, URLError) as exc:
            raise self._storage_error("upload", exc) from exc
        return StoredObject(key=key, size_bytes=size, sha256=digest.hexdigest(), content_type=content_type, backend="supabase")

    def put_unbounded(self, key: str, fileobj: BinaryIO, content_type: str) -> StoredObject:
        digest = hashlib.sha256()
        chunks: list[bytes] = []
        size = 0
        while chunk := fileobj.read(1024 * 1024):
            size += len(chunk)
            digest.update(chunk)
            chunks.append(chunk)
        request = Request(self._object_url(key), data=b"".join(chunks),
                          headers=self._headers({"Content-Type": content_type, "x-upsert": "false"}), method="POST")
        try:
            with urlopen(request, timeout=60):
                pass
        except (HTTPError, URLError) as exc:
            raise self._storage_error("upload", exc) from exc
        return StoredObject(key=key, size_bytes=size, sha256=digest.hexdigest(), content_type=content_type, backend="supabase")

    def open(self, key: str, byte_range: tuple[int, int] | None = None) -> tuple[Iterator[bytes], int, int, int]:
        headers = self._headers({"Range": f"bytes={byte_range[0]}-{byte_range[1]}"} if byte_range else None)
        request = Request(self._object_url(key), headers=headers, method="GET")
        try:
            response = urlopen(request, timeout=60)
        except HTTPError as exc:
            if exc.code == 416:
                raw = exc.headers.get("Content-Range", "")
                total = int(raw.rsplit("/", 1)[1]) if "/" in raw and raw.rsplit("/", 1)[1].isdigit() else None
                raise RangeNotSatisfiable(total) from exc
            raise StorageError("Stored file not found") from exc
        except URLError as exc:
            raise StorageError("Stored file not found") from exc
        content_range = response.headers.get("Content-Range", "")
        if content_range.startswith("bytes ") and "/" in content_range:
            range_text, total_text = content_range[6:].split("/", 1)
            start_text, end_text = range_text.split("-", 1)
            start, end, total = int(start_text), int(end_text), int(total_text)
        else:
            total = int(response.headers.get("Content-Length", "0"))
            start, end = 0, max(total - 1, 0)

        def iterator() -> Iterator[bytes]:
            try:
                while chunk := response.read(1024 * 1024):
                    yield chunk
            finally:
                response.close()

        return iterator(), total, start, end

    def delete(self, key: str) -> None:
        body = json.dumps({"prefixes": [key]}).encode("utf-8")
        request = Request(f"{self.base_url}/object/{quote(self.bucket, safe='')}", data=body, headers=self._headers({"Content-Type": "application/json"}), method="DELETE")
        try:
            with urlopen(request, timeout=30):
                pass
        except (HTTPError, URLError) as exc:
            raise self._storage_error("deletion", exc) from exc


def get_object_storage() -> ObjectStorage:
    if settings.storage_backend == "supabase":
        return SupabaseObjectStorage(settings.storage_bucket)
    return LocalObjectStorage(settings.storage_local_root)
