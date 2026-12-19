#!/usr/bin/env python3
"""Fail closed unless a governance PR only proposes an exclusive allowlist."""
import json
import subprocess
import sys
from pathlib import PurePosixPath

ALLOWED = {
    "FILE-OWNERSHIP.md",
    "tools/ai-file-ownership.json",
    "tools/validate-governance-ownership.py",
    ".github/workflows/qualification.yml",
}
REQUIRED = ("chatgpt-repairs", "grok-repairs", "grok-phone-repairs")
# Every one of the 66 failure IDs lives in one of these files.
FAILURE_FILES = {
    "chatgpt-repairs": {
        "backend/tests/test_routes_communications.py",
        "backend/tests/test_phone_engine_repairs.py",
        "backend/tests/test_failure_paths.py",
        "backend/tests/test_master10_backend.py",
        "backend/tests/test_startup_and_concurrency.py",
        "backend/tests/test_strict_services.py",
        "backend/tests/test_rep_bridges_and_controls.py",
    },
    "grok-repairs": {
        "backend/tests/postgres/test_auth_rls.py",
        "backend/tests/postgres/test_master22_scale.py",
        "backend/tests/test_auto_send_cascade.py",
        "backend/tests/test_iphonelink17_database.py",
        "backend/tests/test_lead_scoring.py",
        "backend/tests/test_master08_reliability.py",
        "backend/tests/test_master15_registry.py",
        "backend/tests/test_master17_read.py",
        "backend/tests/test_master18_activity_assignment.py",
        "backend/tests/test_master20_registry.py",
        "backend/tests/test_master22_lead_management.py",
        "backend/tests/test_object_storage_and_database.py",
        "backend/tests/test_sol01_contacts.py",
        "backend/tests/test_voice_command.py",
        "backend/tests/test_scanner_export22.py",
        "backend/tests/test_scanner_intake_end_to_end.py",
    },
}


def covered(path, rule):
    return path in rule["exact"] or any(path.startswith(prefix) for prefix in rule["prefixes"])


def main():
    base, head = sys.argv[1:]
    output = subprocess.check_output(["git", "diff", "--no-renames", "--name-only", "-z", f"{base}...{head}"])
    paths = [item.decode() for item in output.split(b"\0") if item]
    illegal = [path for path in paths if path not in ALLOWED or PurePosixPath(path).is_absolute() or ".." in PurePosixPath(path).parts]
    if illegal or not paths:
        print("Governance PR may only change ownership metadata:", *illegal, sep="\n")
        return 1
    rules = json.loads(subprocess.check_output(["git", "show", f"{head}:tools/ai-file-ownership.json"], text=True))
    if tuple(rules) != REQUIRED:
        print("Ownership keys must be exactly:", ", ".join(REQUIRED))
        return 1
    if rules["grok-phone-repairs"]["prefixes"] != ["phone-engine/"] or rules["grok-phone-repairs"]["exact"]:
        print("grok-phone-repairs must own only the phone-engine/ prefix")
        return 1
    if "phone-engine/" in rules["chatgpt-repairs"]["prefixes"] or "phone-engine/" in rules["grok-repairs"]["prefixes"]:
        print("phone-engine/ must not also belong to another branch")
        return 1
    seen = {}
    for branch, rule in rules.items():
        if not isinstance(rule.get("exact"), list) or not isinstance(rule.get("prefixes"), list):
            print("Bad allowlist shape:", branch)
            return 1
        for path in rule["exact"] + rule["prefixes"]:
            if not path or PurePosixPath(path).is_absolute() or ".." in PurePosixPath(path).parts:
                print("Illegal ownership path:", path)
                return 1
            if path in seen:
                print("Duplicate ownership:", path, seen[path], branch)
                return 1
            seen[path] = branch
    for branch, rule in rules.items():
        for path in rule["exact"]:
            for other, other_rule in rules.items():
                if other != branch and any(path.startswith(prefix) for prefix in other_rule["prefixes"]):
                    print("Exact path overlaps another prefix:", path, other)
                    return 1
        for prefix in rule["prefixes"]:
            for other, other_rule in rules.items():
                if other != branch and any(prefix.startswith(other_prefix) or other_prefix.startswith(prefix) for other_prefix in other_rule["prefixes"]):
                    print("Prefix overlap:", prefix, other)
                    return 1
    for branch, files in FAILURE_FILES.items():
        missing = [path for path in sorted(files) if not covered(path, rules[branch])]
        if missing:
            print(f"{branch} is missing regression files:", *missing, sep="\n")
            return 1
        for path in files:
            if any(covered(path, rules[other]) for other in rules if other != branch):
                print("Regression file is not exclusive:", path)
                return 1
    print(f"Exclusive ownership proposal covers the 66 failure files ({len(paths)} governance paths)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
