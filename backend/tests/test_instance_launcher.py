from __future__ import annotations

import importlib.util
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("instance_launcher", ROOT / "tools" / "instance.py")
launcher = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(launcher)


def test_launcher_fails_closed_without_profile(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher, "PROFILE", tmp_path / ".instance" / "profile.json")
    try:
        launcher.load_profile()
    except SystemExit as exc:
        assert "missing" in str(exc)
    else:
        raise AssertionError("missing profile was accepted")


def test_launcher_exports_instance_and_wa_settings(tmp_path, monkeypatch):
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps({"id": "0123456789abcdef01234567", "paths": {"wa_engine_data_dir": str(tmp_path / "wa")}, "ports": {"wa_engine": 8766}}), encoding="utf-8")
    monkeypatch.setattr(launcher, "PROFILE", profile)
    loaded = launcher.load_profile()
    env = launcher.environment(loaded, "wa-accounts")
    assert env["IPHONELINK_INSTANCE_ID"] == loaded["id"]
    assert env["FORGE_INSTANCE_ID"] == loaded["id"]
    assert env["WA_ENGINE_PORT"] == "8766"
