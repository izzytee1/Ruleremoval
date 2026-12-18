from collections import defaultdict, deque
from time import monotonic
from threading import Lock

from fastapi import HTTPException, Request

from forge_backend.core.config import settings

TRACKED_CLIENT_LIMIT = 1024

_hits: dict[str, deque[float]] = defaultdict(deque)
_lock = Lock()


def client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _drop_expired_clients(window: float, keep: str) -> None:
    """Forget clients with no request inside the window.

    Without this, every distinct remote address a long-running process ever
    served keeps a bucket for the life of the process.
    """
    for name in [name for name, hits in _hits.items() if name != keep and (not hits or hits[-1] < window)]:
        del _hits[name]


def enforce_rate_limit(request: Request) -> None:
    key = client_key(request)
    with _lock:
        now = monotonic()
        window = now - 60
        if key not in _hits and len(_hits) >= TRACKED_CLIENT_LIMIT:
            _drop_expired_clients(window, key)
            if len(_hits) >= TRACKED_CLIENT_LIMIT:
                raise HTTPException(429, "Request rate limit exceeded")
        bucket = _hits[key]
        while bucket and bucket[0] < window:
            bucket.popleft()
        if len(bucket) >= settings.request_rate_limit_per_minute:
            raise HTTPException(429, "Request rate limit exceeded")
        bucket.append(now)


def enforce_json_content_type(request: Request) -> None:
    """Validate browser origins and request media types at the existing HTTP guard.

    CORS controls whether browsers can read a response, not whether they can
    send a state-changing request. Native clients without an Origin retain
    their existing bearer/cookie authentication behavior.
    """
    if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
        return
    origin = request.headers.get("origin")
    if origin is not None and origin not in settings.origin_list:
        raise HTTPException(403, "Request origin is not allowed")
    if origin is None and request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "Request origin is not allowed")
    length = request.headers.get("content-length")
    transfer = request.headers.get("transfer-encoding")
    content_type = request.headers.get("content-type", "")
    # Bodyless commands are supported; chunked bodies must not bypass the guard.
    if not transfer and (length == "0" or (length is None and not content_type)):
        return
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type not in {"application/json", "multipart/form-data"}:
        raise HTTPException(415, "Unsupported content type")
