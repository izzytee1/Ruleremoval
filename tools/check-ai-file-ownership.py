#!/usr/bin/env python3
"""Validate a PR diff against the integration base's exclusive write allowlist."""
import json
import subprocess
import sys
from pathlib import PurePosixPath

def main():
    base, head, branch = sys.argv[1:]
    rules = json.loads(subprocess.check_output(
        ["git", "show", f"{base}:tools/ai-file-ownership.json"], text=True))
    if branch not in rules:
        raise SystemExit(f"Unknown development branch: {branch}")
    owned = rules[branch]
    other = [v for k, v in rules.items() if k != branch]
    def allowed(path, rule):
        return path in rule["exact"] or any(path.startswith(p) for p in rule["prefixes"])
    # Disable rename detection so the old and new paths are independently checked.
    output = subprocess.check_output(["git", "diff", "--no-renames", "--name-only", "-z", f"{base}...{head}"])
    paths = [p.decode("utf-8") for p in output.split(b"\0") if p]
    denied = [p for p in paths if not allowed(p, owned) or any(allowed(p, v) for v in other)
              or PurePosixPath(p).is_absolute() or ".." in PurePosixPath(p).parts]
    if denied:
        print("Files outside exclusive ownership:", *denied, sep="\n")
        return 1
    print(f"{branch}: {len(paths)} changed files within exclusive ownership")
    return 0

if __name__ == "__main__":
    sys.exit(main())
