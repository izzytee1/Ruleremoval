"""Periodic local device visibility; no contacts, messages, calls, or dispatch."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

INTERVAL_SECONDS = 15
MAX_AGE_SECONDS = 35
_snapshot: list[dict] = []
_state = "starting"
sampled_at: float | None = None


def enabled() -> bool:
    return os.name == "nt" and os.environ.get("AURORA_PHONE_DISCOVERY") == "1"


def normalize(rows: list[dict]) -> list[dict]:
    seen: dict[str, dict] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = row.get("id")
        name = row.get("name")
        if not isinstance(key, str) or not isinstance(name, str):
            continue
        key = key.strip().casefold().replace("-", ":")
        name = name.strip()
        if not key or not name:
            continue
        state = row.get("connected") is True
        prior = seen.get(key)
        if prior and (prior["windows_connected"] or not state):
            continue
        seen[key] = {
            "id": "windows-paired:" + hashlib.sha256(key.encode("utf-8")).hexdigest(),
            "name": name,
            "windows_connected": state,
            "discovery_only": True,
        }
    return sorted(seen.values(), key=lambda row: (not row["windows_connected"], row["name"].casefold(), row["id"]))


def _read_windows() -> list[dict]:
    script = Path(__file__).with_name("windows_phone_discovery.ps1")
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-Command", script.read_text(encoding="utf-8")],
        check=True, capture_output=True, encoding="utf-8", timeout=13,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    rows = json.loads(result.stdout)
    if not isinstance(rows, list):
        raise ValueError("Unexpected discovery result")
    return normalize(rows)


async def run_inventory() -> None:
    global _snapshot, _state, sampled_at
    while True:
        started = time.monotonic()
        try:
            _snapshot = await asyncio.to_thread(_read_windows)
        except (OSError, ValueError, subprocess.SubprocessError):
            _state = "unavailable"
            _snapshot = []
        else:
            sampled_at = time.monotonic()
            _state = "ready"
        await asyncio.sleep(max(0, INTERVAL_SECONDS - (time.monotonic() - started)))


def snapshot() -> dict:
    state = _state if enabled() else "disabled"
    if state == "ready" and (sampled_at is None or time.monotonic() - sampled_at > MAX_AGE_SECONDS):
        state = "unavailable"
    return {"status": state, "refresh_seconds": INTERVAL_SECONDS,
            "devices": [row.copy() for row in _snapshot] if state == "ready" else []}
