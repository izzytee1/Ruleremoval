#!/usr/bin/env python3
"""Validate a PR diff against the integration base's exclusive write allowlist."""
import json
import subprocess
import sys
from pathlib import PurePosixPath

GOVERNANCE_BRANCH = "aurora-ownership-phone-handoff"
REMEDIATION_BRANCHES = ("aurora-maintainer-baseline-remediation", "aurora-ownership-shared-files")
GOVERNANCE_PATHS = {
    "FILE-OWNERSHIP.md",
    "tools/ai-file-ownership.json",
    "tools/check-ai-file-ownership.py",
    ".github/workflows/qualification.yml",
}
REQUIRED_WORKERS = ("chatgpt-repairs", "grok-repairs", "grok-phone-repairs")


def load_rules(ref):
    return json.loads(subprocess.check_output(["git", "show", f"{ref}:tools/ai-file-ownership.json"], text=True))


def changed_paths(base, head):
    output = subprocess.check_output(["git", "diff", "--no-renames", "--name-only", "-z", f"{base}...{head}"])
    return [path.decode("utf-8") for path in output.split(b"\0") if path]


def allowed(path, rule):
    return path in rule["exact"] or any(path.startswith(prefix) for prefix in rule["prefixes"])


def exclusive(rules):
    if not isinstance(rules, dict) or any(name not in rules for name in REQUIRED_WORKERS):
        return "Ownership file is missing a worker branch"
    seen = {}
    for branch, rule in rules.items():
        exact = rule.get("exact")
        prefixes = rule.get("prefixes")
        if not isinstance(exact, list) or not isinstance(prefixes, list):
            return f"Bad allowlist shape for {branch}"
        for path in exact + prefixes:
            if not path or PurePosixPath(path).is_absolute() or ".." in PurePosixPath(path).parts:
                return f"Illegal ownership path: {path}"
            if path in seen:
                return f"Duplicate ownership: {path} ({seen[path]} and {branch})"
            seen[path] = branch
        for path in exact:
            for other, other_rule in rules.items():
                if other != branch and any(path.startswith(prefix) for prefix in other_rule.get("prefixes", [])):
                    return f"Exact path overlaps another prefix: {path} ({other})"
        for prefix in prefixes:
            for other, other_rule in rules.items():
                if other != branch and any(prefix.startswith(other_prefix) or other_prefix.startswith(prefix) for other_prefix in other_rule.get("prefixes", [])):
                    return f"Prefix overlap: {prefix} ({other})"
    return None


def governance(base, head):
    """The handoff branch may change ownership metadata only, and the result must stay exclusive."""
    paths = changed_paths(base, head)
    illegal = [path for path in paths if path not in GOVERNANCE_PATHS or PurePosixPath(path).is_absolute() or ".." in PurePosixPath(path).parts]
    if not paths or illegal:
        print("Governance handoff may only change ownership metadata:", *illegal, sep="\n")
        return 1
    problem = exclusive(load_rules(head))
    if problem:
        print(problem)
        return 1
    print(f"{GOVERNANCE_BRANCH}: {len(paths)} ownership files, exclusive allowlist")
    return 0


def remediation(base, head, branch):
    """Authorized maintainer remediation branches may update ownership metadata and backend sources while keeping the allowlist exclusive."""
    paths = changed_paths(base, head)
    illegal = [path for path in paths if PurePosixPath(path).is_absolute() or ".." in PurePosixPath(path).parts]
    if not paths or illegal:
        print(f"Illegal path in {branch} diff:", *illegal, sep="\n")
        return 1
    problem = exclusive(load_rules(head))
    if problem:
        print(problem)
        return 1
    print(f"{branch}: {len(paths)} changed files, exclusive allowlist")
    return 0


def main():
    base, head, branch = sys.argv[1:]
    rules = load_rules(base)
    if branch not in rules:
        if branch == GOVERNANCE_BRANCH:
            return governance(base, head)
        if branch in REMEDIATION_BRANCHES:
            return remediation(base, head, branch)
        raise SystemExit(f"Unknown development branch: {branch}")
    owned = rules[branch]
    other = [rule for name, rule in rules.items() if name != branch]
    paths = changed_paths(base, head)
    denied = [path for path in paths if not allowed(path, owned) or any(allowed(path, rule) for rule in other)
              or PurePosixPath(path).is_absolute() or ".." in PurePosixPath(path).parts]
    if denied:
        print("Files outside exclusive ownership:", *denied, sep="\n")
        return 1
    print(f"{branch}: {len(paths)} changed files within exclusive ownership")
    return 0


if __name__ == "__main__":
    sys.exit(main())
