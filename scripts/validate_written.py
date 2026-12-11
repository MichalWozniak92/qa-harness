"""Validate a file right after the model writes it (brief section 14: fast sensors, shift left).

The PostToolUse hook calls validate(); only errors go back to the agent so it fixes them at once.
Validators that later build steps add (validate_testcases.py, automation_lint.py, validate_orders.py)
are picked up automatically when their script exists.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

from scripts.common import ROOT
from scripts.jsonschema_lite import validate as schema_validate

RUN_FILES = [
    # The figma-compare subagent's proposal has its own schema (build step 7 demo: the generic envelope refused it).
    (re.compile(r"/proposals/design-review-\d+\.json$"), "config/design-review.schema.json"),
    (re.compile(r"/proposals/[^/]+\.json$"), "config/proposal.schema.json"),
    (re.compile(r"/results/exec-auto-[a-z]+-b\d+\.json$"), "config/automation-result.schema.json"),
    (re.compile(r"/results/exec-[a-z]+(-[a-z]+)?(-b\d+)?\.json$"), "config/exec-result.schema.json"),
    (re.compile(r"/requests/[^/]+\.json$"), "config/request.schema.json"),
]
CONFIG_SCHEMAS = {
    "config/project.json": None,  # merged with defaults by scripts.profile
    "config/gates.json": "config/gates.schema.json",
    "config/roles.json": None,
}
LATER = [
    (re.compile(r"^testcases/.+\.test\.md$|/testcases/.+\.test\.md$"), "scripts/validate_testcases.py"),
    (re.compile(r"^automation/(maestro|api|playwright)/.+\.(ya?ml|py|ts)$"), "scripts/automation_lint.py"),
    (re.compile(r"/automation/playwright/tests/(?!seed\.spec\.ts$)[^/]+\.spec\.ts$"), "scripts/automation_lint.py"),  # step 7
    (re.compile(r"/orders/exec-[a-z]+(-[a-z]+)?-b\d+\.md$"), "scripts/validate_orders.py"),  # not exec-*-msg-<n>.md
]


def _json(path: Path) -> tuple[object, list[str]]:
    try:
        return json.loads(path.read_text(encoding="utf-8")), []
    except json.JSONDecodeError as exc:
        return None, [f"{path.name}: invalid JSON ({exc.msg} at line {exc.lineno})"]


def _schema(root: Path, data, schema: str, label: str) -> list[str]:
    schema_data = json.loads((root / schema).read_text(encoding="utf-8"))
    return [f"{label}: {e}" for e in schema_validate(data, schema_data)][:15]


def _account_identifiers(path: Path, relpath: str, root: Path) -> list[str]:
    """A file a role writes in a run folder never holds a test account identifier, a stored password (0.7.6) or a
    one-time code (decision 2026-12-02)."""
    from scripts import account_mask
    if not any(p.startswith("task-") or p in {"discovery", "explore"} for p in relpath.split("/")[:-1]) \
            or path.suffix.lower() not in account_mask.TEXT_SUFFIXES:
        return []
    try:
        text = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return []
    problems = []
    aliases = account_mask.contains(text, account_mask.load(root))
    if aliases:
        problems.append(f"{path.name} contains the identifier or the password of test account {', '.join(aliases)}: write "
                        "the alias instead.")
    if account_mask.mask_codes(text)[1]:
        problems.append(f"{path.name} contains what looks like a one-time code (6-8 digits next to a code word): write "
                        "\"the code\" instead of its digits.")
    if problems:
        problems.append("Identifiers, passwords and one-time codes never go into results, observations, notes or "
                        "carry_over (decision 2026-12-02, 0.7.6).")
    return problems


def validate(path: str | Path, root: Path = ROOT) -> list[str]:
    path = Path(path)
    root = Path(root)
    if not path.is_file():
        return []
    try:
        relpath = path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return []
    posix = "/" + relpath
    leaks = _account_identifiers(path, relpath, root)
    if leaks:
        return leaks
    for pattern, script in LATER:
        if pattern.search(relpath) or pattern.search(posix):
            target = root / script
            if not target.is_file():
                return []
            proc = subprocess.run([sys.executable, str(target), str(path)], cwd=root, capture_output=True, text=True, timeout=60)
            return [] if proc.returncode == 0 else (proc.stdout + proc.stderr).strip().splitlines()[:15]
    if path.suffix != ".json" and path.suffix != ".jsonl":
        return []
    if path.suffix == ".jsonl":
        errors = []
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if line.strip():
                try:
                    json.loads(line)
                except json.JSONDecodeError as exc:
                    errors.append(f"{path.name} line {number}: invalid JSON ({exc.msg})")
        return errors
    data, errors = _json(path)
    if errors:
        return errors
    for pattern, schema in RUN_FILES:
        if pattern.search(posix):
            return _schema(root, data, schema, path.name)
    if relpath.startswith("requirements/"):
        return _schema(root, data, "config/requirements.schema.json", relpath)
    if relpath == "config/project.json":
        from scripts import profile
        try:
            profile.load(root)
        except ValueError as exc:
            return str(exc).splitlines()[:15]
        return []
    schema = CONFIG_SCHEMAS.get(relpath)
    if schema and (root / schema).is_file():
        return _schema(root, data, schema, relpath)
    return []


def post_tool_use(payload: dict, root: Path = ROOT) -> dict | None:
    tool_input = payload.get("tool_input") or {}
    target = tool_input.get("file_path") or tool_input.get("notebook_path")
    if not target:
        return None
    path = Path(target)
    if not path.is_absolute():
        path = Path(payload.get("cwd") or root) / path
    errors = validate(path, root)
    if not errors:
        return None
    return {"decision": "block", "reason": "Validation failed for " + path.name + ":\n" + "\n".join(errors)}
