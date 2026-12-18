#!/usr/bin/env python3
"""Run one iPhoneLink service inside its initialized instance boundary.

This launcher is deliberately fail-closed: it never creates a profile, accepts
an instance id from the command line, or falls back to a legacy data directory.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

INSTANCE_ID = re.compile(r"^[0-9a-f]{24}$")
ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / ".instance" / "profile.json"


def load_profile() -> dict:
    if not PROFILE.is_file():
        raise SystemExit(f"Initialized instance profile is missing: {PROFILE}")
    try:
        data = json.loads(PROFILE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"Invalid instance profile: {PROFILE}") from exc
    instance_id = data.get("id")
    if not isinstance(instance_id, str) or not INSTANCE_ID.fullmatch(instance_id):
        raise SystemExit("Instance profile has an invalid id")
    if data.get("id") != instance_id:
        raise SystemExit("Instance profile id validation failed")
    return data


def environment(profile: dict, service: str) -> dict[str, str]:
    env = os.environ.copy()
    env["IPHONELINK_INSTANCE_ID"] = profile["id"]
    env["FORGE_INSTANCE_ID"] = profile["id"]
    if service == "wa-accounts":
        paths = profile.get("paths", {})
        ports = profile.get("ports", {})
        data_dir = paths.get("wa_engine_data_dir") if isinstance(paths, dict) else None
        port = ports.get("wa_engine") if isinstance(ports, dict) else None
        if not isinstance(data_dir, str) or not data_dir or not isinstance(port, int):
            raise SystemExit("Instance profile lacks validated WhatsApp engine settings")
        env["WA_ENGINE_DATA_DIR"] = data_dir
        env["WA_ENGINE_PORT"] = str(port)
    if service == "screenshot":
        path = profile.get("paths", {}).get("screenshot_config_path")
        if not isinstance(path, str) or not path:
            raise SystemExit("Instance profile lacks a screenshot config path")
        env["SCREENSHOT_CONFIG_PATH"] = path
    return env


def command(service: str, extra: list[str]) -> tuple[list[str], Path]:
    if service == "backend":
        return [sys.executable, str(ROOT / "backend" / "backend" / "run_backend.py"), *extra], ROOT / "backend" / "backend"
    if service == "voice":
        return [sys.executable, str(ROOT / "backend" / "voice-agent" / "forge_voice.py"), *extra], ROOT / "backend" / "voice-agent"
    if service == "screenshot":
        return [sys.executable, str(ROOT / "backend" / "pc-screenshot" / "src" / "main.py"), *extra], ROOT / "backend" / "pc-screenshot"
    if service == "wa":
        return ["node", "src/server.js", *extra], ROOT / "backend" / "wa-engine"
    if service == "wa-accounts":
        if os.name != "nt":
            raise SystemExit("wa-accounts requires Windows PowerShell")
        return ["powershell.exe", "-NoProfile", "-File", str(ROOT / "backend" / "wa-engine" / "wa-accounts.ps1"), *extra], ROOT / "backend" / "wa-engine"
    raise SystemExit(f"Unsupported service: {service}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run an initialized iPhoneLink service")
    sub = parser.add_subparsers(dest="action", required=True)
    run = sub.add_parser("run", help="run a guarded service")
    run.add_argument("service", choices=("backend", "voice", "screenshot", "wa", "wa-accounts"))
    run.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    profile = load_profile()
    argv, cwd = command(args.service, args.args)
    return subprocess.call(argv, cwd=cwd, env=environment(profile, args.service))


if __name__ == "__main__":
    raise SystemExit(main())
