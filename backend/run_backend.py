import os
import json
from pathlib import Path

import uvicorn

profile = Path(__file__).resolve().parents[2] / '.instance' / 'profile.json'
if __name__ == '__main__' and profile.exists() and os.environ.get('FORGE_INSTANCE_ID') != json.loads(profile.read_text(encoding='utf-8'))['id']:
    raise SystemExit('Use tools/instance.py run backend for this initialized installation')

from forge_backend.main import app


def backend_port() -> int:
    try:
        port = int(os.environ.get("FORGE_BACKEND_PORT", "8780"))
    except ValueError as exc:
        raise RuntimeError("FORGE_BACKEND_PORT must be an integer") from exc
    if not 1 <= port <= 65535:
        raise RuntimeError("FORGE_BACKEND_PORT must be between 1 and 65535")
    return port


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=backend_port(), access_log=False)
