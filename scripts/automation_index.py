"""automation/index.json: automation status per local case ID, read before every case (rule 30, brief section 7).

The index is built from the project's Maestro suite, never edited by hand. A flow declares which cases it covers in
header comments, so the Maestro syntax stays untouched:

    # qa-case: L-1a2b3c                       one line per covered case
    # qa-automation: full | partial           partial = the flow is the prefix, the agent continues
    # qa-continuation-step: 3                 partial: first case step the agent executes
    # qa-continuation: Settings shows the Notifications section   partial: state asserted at the end of the prefix
    # qa-platforms: android, ios              default: android
    # qa-mutation: status 500 GET https://api.example.com/v1/orders*    the mutation probe's rule (gate 17)
    # qa-mutation: status 200 GET https://api.example.com/v1/orders* body=payloads/mocked/empty-orders.json
    # qa-mutation-none: the asserted labels are static texts of the app bundle    no rule can break it (reason)
    # qa-fixed-defect: ABC-123 fix=1a2b3c4d                                       automation of a fixed defect (rule 57)

Playwright tests (`automation/playwright/tests/**/*.spec.ts`, build step 7) declare their case the same way in
`//` comments (`// qa-case:`, `// qa-mutation: url=<glob> status=<n> body=<json>`, `// qa-mutation-none:`, `// qa-tags:
regression, suite-rc`); they run on web only. A case with a Maestro flow and a Playwright test keeps the flow as the
entry and the test under `web`, with web added to the platforms; a case with only a test has runner playwright.

The Maestro `tags:` of the flow become `tags` and `suites` (suite-pr, suite-nightly, suite-rc; `regression` implies
nightly and rc, brief section 9). `runFlow` references become the prefix subflow list. `last_green_build`, `flaky`,
`flaky_rate` and the quarantine survive a rebuild; the quarantine is computed from the ledger's runner rows (rule 50).
`clears_state` is true when the flow or a subflow it runs clears the app data (`launchApp` with `clearState: true`, or
`clearState`): such a flow runs on simulators and emulators only, never on a shared phone, where the agent executes the
case instead (the phone keeps its signed-in account and settings).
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
PLAYWRIGHT = "automation/playwright/tests"
TS_HEADER = re.compile(r"^//\s*qa-(case|mutation-none|mutation|tags):\s*(.+?)\s*$")
INDEX = "automation/index.json"
SCHEMA = "config/automation-index.schema.json"
HEADER = re.compile(r"^#\s*qa-(case|automation|continuation-step|continuation|platforms|mutation-none|mutation|fixed-defect):"
                    r"\s*(.+?)\s*$")
MUTATION_KINDS = {"status", "block", "once"}
SUITE_TAGS = {"suite-pr": "pr", "suite-nightly": "nightly", "suite-rc": "rc"}
RUN_FLOW = re.compile(r"runFlow:\s*(?:\n\s+file:\s*)?[\"']?([^\"'\n]+\.ya?ml)")
CASE_ID = re.compile(r"^L-[0-9a-f]{6,12}$")
CLEARS_STATE = re.compile(r"clearState:\s*true\b|^\s*-\s*clearState\b", re.M)


def parse_tags(text: str) -> list[str]:
    """Maestro `tags:` in the flow's config section (before the first `---`), as a block list or an inline list."""
    head = text.split("\n---", 1)[0] if "\n---" in text else ""
    inline = re.search(r"^tags:\s*\[(.*?)\]\s*$", head, re.M)
    if inline:
        return [t.strip().strip("'\"") for t in inline.group(1).split(",") if t.strip()]
    block = re.search(r"^tags:\s*\n((?:[ \t]+-[^\n]*\n?)+)", head, re.M)
    return [line.strip()[1:].strip().strip("'\"") for line in block.group(1).splitlines() if line.strip()] if block else []


def suites_of(tags: list[str]) -> list[str]:
    found = {SUITE_TAGS[t] for t in tags if t in SUITE_TAGS}
    if "regression" in tags:
        found |= {"nightly", "rc"}
    return sorted(found)


def parse_mutation(value: str | None, none_reason: str | None) -> dict | None:
    """`status 500 GET <url> [body=<file>]`, `block [METHOD] <url>`, `once 503 [METHOD] <url>`; or none with a reason."""
    if none_reason:
        return {"kind": "none", "reason": none_reason}
    if not value:
        return None
    tokens = value.split()
    kind = tokens.pop(0).lower() if tokens else ""
    if kind not in MUTATION_KINDS:
        raise HarnessError(f"qa-mutation kind must be one of {', '.join(sorted(MUTATION_KINDS))}: {value!r}")
    spec: dict = {"kind": kind, "method": "ANY", "status": None, "body": None, "url": None}
    for token in tokens:
        if token.isdigit():
            spec["status"] = int(token)
        elif token.startswith("body="):
            spec["body"] = token[5:]
        elif re.fullmatch(r"[A-Z]+", token):
            spec["method"] = token
        else:
            spec["url"] = token
    if not spec["url"] or (kind in {"status", "once"} and not spec["status"]):
        raise HarnessError(f"qa-mutation needs a URL with a host and, for {kind}, a status: {value!r}")
    return spec


def parse_fixed_defect(value: str | None) -> dict | None:
    if not value:
        return None
    match = re.fullmatch(r"([A-Z][A-Z0-9_]*-[1-9][0-9]*)(?:\s+fix=([0-9a-f]{7,40}))?", value.strip())
    if not match:
        raise HarnessError(f"qa-fixed-defect is '<JIRA-KEY> [fix=<commit>]': {value!r}")
    return {"key": match.group(1), "fix_commit": match.group(2)}


def clears_state(path: Path, seen: set | None = None) -> bool:
    """The flow or a subflow it runs (recursively) clears the app data."""
    path, seen = Path(path).resolve(), seen if seen is not None else set()
    if path in seen or not path.is_file():
        return False
    seen.add(path)
    text = path.read_text(encoding="utf-8")
    return bool(CLEARS_STATE.search(text)) or any(clears_state(path.parent / ref.strip(), seen) for ref in RUN_FLOW.findall(text))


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
    tags = parse_tags(text)
    entry.update(tags=tags, suites=suites_of(tags) if status == "full" else [],
                 mutation=parse_mutation(meta.get("mutation"), meta.get("mutation-none")),
                 fixed_defect=parse_fixed_defect(meta.get("fixed-defect")), clears_state=clears_state(path))
    if status == "partial" and (entry["continuation_step"] is None or not entry["continuation_state"]):
        raise HarnessError(f"{path}: a partial flow needs qa-continuation-step and qa-continuation (gate 21)")
    found = []
    for case in meta["case"]:
        if not CASE_ID.match(case):
            raise HarnessError(f"{path}: {case!r} is not a local case ID L-<hex>")
        found.append((case, dict(entry)))
    return found


def parse_test(path: Path, root: Path) -> list[tuple[str, dict]]:
    """A Playwright test's `//` header lines: its cases, tags, mutation (build step 7)."""
    text = Path(path).read_text(encoding="utf-8")
    meta: dict = {"case": []}
    for line in text.splitlines()[:40]:
        match = TS_HEADER.match(line.strip())
        if match:
            key, value = match.groups()
            meta["case"].append(value) if key == "case" else meta.__setitem__(key, value)
    tags = sorted({t.strip() for t in meta.get("tags", "").split(",") if t.strip()} | set(re.findall(r"@(suite-[a-z]+|regression)\b", text)))
    mutation = None
    if meta.get("mutation"):
        fields = dict(re.findall(r"(\w+)=(\{.*\}|\[.*\]|\S+)", meta["mutation"]))
        mutation = {"kind": "route", "url": fields.get("url"), "status": int(fields.get("status", 200))}
    elif meta.get("mutation-none"):
        mutation = {"kind": "none", "reason": meta["mutation-none"]}
    entry = {"path": Path(path).relative_to(root).as_posix(), "sha256": hashlib.sha256(text.encode()).hexdigest()[:16],
             "tags": tags, "suites": suites_of(tags), "mutation": mutation}
    found = []
    for case in meta["case"]:
        if not CASE_ID.match(case):
            raise HarnessError(f"{path}: {case!r} is not a local case ID L-<hex>")
        found.append((case, dict(entry)))
    return found


def playwright_entries(root: Path) -> list[tuple[str, dict]]:
    folder = Path(root) / PLAYWRIGHT
    found = []
    for path in sorted(folder.rglob("*.spec.ts")) if folder.is_dir() else []:
        if path.name != "seed.spec.ts":
            found += parse_test(path, Path(root))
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
                for key in ("flaky", "quarantine"):
                    entry[key] = bool(old.get(key))
                entry["quarantined_at"] = old.get("quarantined_at")
                entry["flaky_rate"] = old.get("flaky_rate")
                entries[case] = entry
    for case, web in playwright_entries(root):
        old = ((previous.get("entries") or {}).get(case) or {})
        old_web = old.get("web") or (old if old.get("runner") == "playwright" else {})
        web["last_green_build"] = old_web.get("last_green_build") if old_web.get("sha256") == web["sha256"] else None
        if case in entries and entries[case].get("web"):
            raise HarnessError(f"{case} is declared by two Playwright tests: {entries[case]['web']['path']} and {web['path']}")
        if case in entries and entries[case]["runner"] == "maestro":
            if "web" in entries[case]["platforms"]:
                raise HarnessError(f"{case}: the flow {entries[case]['path']} names web; Playwright runs web ({web['path']})")
            entries[case]["web"] = web
            entries[case]["platforms"] = entries[case]["platforms"] + ["web"]
            continue
        if case in entries:
            raise HarnessError(f"{case} is declared by two Playwright tests: {entries[case]['path']} and {web['path']}")
        entries[case] = {"status": "full", "platforms": ["web"], "runner": "playwright", "path": web["path"], "prefix": [],
                         "continuation_step": None, "continuation_state": None, "last_green_build": web["last_green_build"],
                         "flaky": bool(old.get("flaky")), "sha256": web["sha256"], "tags": web["tags"], "suites": web["suites"],
                         "mutation": web["mutation"], "fixed_defect": None, "clears_state": False,
                         "quarantine": bool(old.get("quarantine")), "quarantined_at": old.get("quarantined_at"),
                         "flaky_rate": old.get("flaky_rate")}
    index = {"schema_version": 1, "generated_at": iso(), "suite_root": SUITE, "entries": entries}
    from scripts import execution_ledger
    execution_ledger.apply_quarantine(index, execution_ledger.read(root), profile_quarantine(root))
    errors = validate(index, read_json(root / SCHEMA))
    if errors:
        raise HarnessError("automation index is invalid: " + "; ".join(errors[:5]))
    (root / INDEX).parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(root / INDEX, index, mode=0o644)
    return index


def profile_quarantine(root: Path) -> dict:
    from scripts import profile as profile_mod
    try:
        data = profile_mod.load(root)
    except (HarnessError, OSError, ValueError):
        return {}
    return ((data.get("automation") or {}).get("quarantine")) or {}


def refresh_quarantine(root: Path = ROOT) -> list[dict]:
    """Recompute flaky rate and quarantine of every entry from the ledger (after runner rows were appended); returns the
    entries whose quarantine changed."""
    path = Path(root) / INDEX
    if not path.is_file():
        return []
    from scripts import execution_ledger
    index = load(root)
    before = {case: bool(e.get("quarantine")) for case, e in index["entries"].items()}
    execution_ledger.apply_quarantine(index, execution_ledger.read(root), profile_quarantine(root))
    write_json_atomic(path, index, mode=0o644)
    return [{"case_id": case, "quarantine": bool(e.get("quarantine")), "flaky_rate": e.get("flaky_rate")}
            for case, e in index["entries"].items() if bool(e.get("quarantine")) != before.get(case)]


def load(root: Path = ROOT, missing_ok: bool = False) -> dict:
    path = Path(root) / INDEX
    if not path.is_file():
        if missing_ok:
            return {"entries": {}}
        raise HarnessError("automation/index.json is missing: python3 qa.py automation index")
    return read_json(path)


def lookup(root: Path, case_id: str) -> dict | None:
    return load(root, missing_ok=True).get("entries", {}).get(case_id)


def web_test(entry: dict | None) -> dict | None:
    """The Playwright test of an index entry: the entry itself (runner playwright) or its `web` part (build step 7)."""
    if not entry:
        return None
    if entry.get("runner") == "playwright":
        return {k: entry.get(k) for k in ("path", "sha256", "tags", "suites", "mutation", "last_green_build")}
    return entry.get("web")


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
