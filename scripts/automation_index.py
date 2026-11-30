"""automation/index.json: automation status per local case ID, read before every case (rule 30, brief section 7).

The index is built from the project's Maestro suite, never edited by hand. A flow declares which cases it covers in
header comments, so the Maestro syntax stays untouched:

    # qa-case: L-1a2b3c                       one line per covered case
    # qa-automation: full | partial           partial = the flow is the prefix, the agent continues
    # qa-continuation-step: 3                 partial: first case step the agent executes
    # qa-continuation: Settings shows the Notifications section   partial: state asserted at the end of the prefix
    # qa-platforms: android, ios              default: android

`runFlow` references become the prefix subflow list. `last_green_build` and `flaky` survive a rebuild.
"""
from __future__ import annotations

import contextlib
import hashlib
import re
import sqlite3
from pathlib import Path

from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic
from scripts.jsonschema_lite import validate

SUITE = "automation/maestro"
INDEX = "automation/index.json"
SCHEMA = "config/automation-index.schema.json"
HEADER = re.compile(r"^#\s*qa-(case|automation|continuation-step|continuation|platforms):\s*(.+?)\s*$")
RUN_FLOW = re.compile(r"runFlow:\s*(?:\n\s+file:\s*)?[\"']?([^\"'\n]+\.ya?ml)")
CASE_ID = re.compile(r"^L-[0-9a-f]{6,12}$")


def parse_flow(path: Path, suite_root: Path) -> list[tuple[str, dict]]:
    text = Path(path).read_text(encoding="utf-8")
    meta: dict = {"case": []}
    for line in text.splitlines():
        match = HEADER.match(line.strip())
        if match:
            key, value = match.groups()
            if key == "case":
                meta["case"].append(value)
            else:
                meta[key] = value
    if not meta["case"]:
        return []
    status = meta.get("automation", "full")
    if status not in {"full", "partial"}:
        raise HarnessError(f"{path}: qa-automation must be full or partial")
    rel = path.relative_to(suite_root.parent.parent).as_posix()
    prefix = []
    for ref in RUN_FLOW.findall(text):
        target = (path.parent / ref.strip()).resolve()
        try:
            prefix.append(target.relative_to(suite_root.parent.parent.resolve()).as_posix())
        except ValueError:
            prefix.append(ref.strip())
    entry = {"status": status, "platforms": [p.strip() for p in meta.get("platforms", "android").split(",") if p.strip()],
             "runner": "maestro", "path": rel, "prefix": prefix,
             "continuation_step": int(meta["continuation-step"]) if meta.get("continuation-step", "").isdigit() else None,
             "continuation_state": meta.get("continuation"), "last_green_build": None, "flaky": False,
             "sha256": hashlib.sha256(text.encode()).hexdigest()[:16]}
    if status == "partial" and (entry["continuation_step"] is None or not entry["continuation_state"]):
        raise HarnessError(f"{path}: a partial flow needs qa-continuation-step and qa-continuation (gate 21)")
    found = []
    for case in meta["case"]:
        if not CASE_ID.match(case):
            raise HarnessError(f"{path}: {case!r} is not a local case ID L-<hex>")
        found.append((case, dict(entry)))
    return found


def build(root: Path = ROOT) -> dict:
    root = Path(root)
    suite = root / SUITE
    previous = load(root, missing_ok=True)
    entries: dict = {}
    if suite.is_dir():
        for path in sorted(suite.rglob("*.y*ml")):
            if path.name in {"config.yaml", "config.yml"}:
                continue
            for case, entry in parse_flow(path, suite):
                if case in entries:
                    raise HarnessError(f"{case} is declared by two flows: {entries[case]['path']} and {entry['path']}")
                old = (previous.get("entries") or {}).get(case) or {}
                if old.get("sha256") == entry["sha256"]:
                    entry["last_green_build"] = old.get("last_green_build")
                entry["flaky"] = bool(old.get("flaky"))
                entries[case] = entry
    index = {"schema_version": 1, "generated_at": iso(), "suite_root": SUITE, "entries": entries}
    errors = validate(index, read_json(root / SCHEMA))
    if errors:
        raise HarnessError("automation index is invalid: " + "; ".join(errors[:5]))
    (root / INDEX).parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(root / INDEX, index, mode=0o644)
    return index


def load(root: Path = ROOT, missing_ok: bool = False) -> dict:
    path = Path(root) / INDEX
    if not path.is_file():
        if missing_ok:
            return {"entries": {}}
        raise HarnessError("automation/index.json is missing: python3 qa.py automation index")
    return read_json(path)


def lookup(root: Path, case_id: str) -> dict | None:
    return load(root, missing_ok=True).get("entries", {}).get(case_id)


def mark_green(root: Path, case_id: str, build: str) -> None:
    index = load(root, missing_ok=True)
    entry = index.get("entries", {}).get(case_id)
    if entry:
        entry["last_green_build"] = build
        write_json_atomic(Path(root) / INDEX, index, mode=0o644)


def plan_differences(root: Path, plan: dict) -> list[dict]:
    """Cases whose automation status in plan.json differs from the index (the plan needs the tester's re-acceptance)."""
    entries = load(root, missing_ok=True).get("entries", {})
    out = []
    for case in plan.get("cases", []):
        entry = entries.get(case["id"])
        indexed = entry["status"] if entry else "none"
        if indexed != case.get("automation", "none") or (entry and case.get("automation_ref") not in (None, entry["path"])):
            out.append({"id": case["id"], "plan": case.get("automation", "none"), "index": indexed,
                        "path": entry["path"] if entry else None,
                        "continuation_step": entry.get("continuation_step") if entry else None})
    return out


PLAN_FIXED = ("schema_version", "revision", "run_id", "issue", "status", "accepted_by", "accepted_at")


def propose_plan(root: Path, run_dir: Path) -> dict:
    """A plan proposal with the automation status of every case taken from the index (no model). Order: automation
    diff, the tester reopens the plan (qa.py state reopen-plan), this proposal, merge, accept-plan (gate 4)."""
    from scripts import state
    from scripts.common import write_json_atomic as write
    run_dir = Path(run_dir)
    plan = state.load(run_dir, "plan.json", root)
    entries = load(root, missing_ok=True).get("entries", {})
    cases, changed = [], []
    for source in plan["cases"]:
        case = dict(source)
        entry = entries.get(case["id"])
        wanted = {"automation": entry["status"] if entry else "none"}
        if entry:
            wanted["automation_ref"] = entry["path"]
            if entry["status"] == "partial":
                wanted["continuation_step"] = entry["continuation_step"]
        if any(case.get(k) != v for k, v in wanted.items()) or (not entry and case.get("automation_ref")):
            changed.append(case["id"])
        for key in ("automation_ref", "continuation_step"):
            if key not in wanted:
                case.pop(key, None)
        case.update(wanted)
        cases.append(case)
    payload = {k: v for k, v in plan.items() if k not in PLAN_FIXED}
    payload["cases"] = cases
    folder = run_dir / "proposals"
    number = 1 + max([int(p.stem.split("-")[-1]) for p in folder.glob("plan-*.json") if p.stem.split("-")[-1].isdigit()] or [0])
    target = folder / f"plan-{number}.json"
    write(target, {"schema_version": 1, "kind": "plan", "role": "superagent", "created_at": iso(), "base_revision": plan["revision"],
                   "summary": f"automation statuses from automation/index.json ({len(changed)} cases changed)", "payload": payload})
    return {"proposal": target.relative_to(run_dir).as_posix(), "changed": changed}


def sync_db(root: Path, db: Path) -> int:
    """Index project test cases (with automation status) into the testcases table, when the database exists."""
    from scripts import testcase_files
    if not Path(db).is_file():
        return 0
    count = testcase_files.index(root, db)
    entries = load(root, missing_ok=True).get("entries", {})
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        for case, entry in entries.items():
            conn.execute("UPDATE testcases SET automation_status = ? WHERE id = ?", (entry["status"], case))
    return count
