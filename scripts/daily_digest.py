"""Facts for the daily summary, collected without a model (brief section 12, rule 42).

`window(today)` is the daily window: from the previous working day 00:00 local time (on Monday from Friday) to the
end of today. `collect()` reads the run folders under `artifact_root` and the project database:

- per run worked on in the window, and per active or paused run (its open steps are today's work): ticket key, mode,
  PASS/FAIL/BLOCKED/INCONCLUSIVE/NOT_RUN counts, the "Executed by" split, titles of defect drafts, the testomat.io
  change list and its acceptance, automation written, requirement reviews and analyses, design differences, blockers,
  open questions, open run steps, items waiting for a decision, consents granted;
- the retest queue (`retest_queue.py`, after an incremental sync of stale data) and the named query `daily_facts`.

The result is a small JSON (`config/daily-facts.schema.json`). Text fields carry plain labels: no run IDs, case IDs,
gate or rule numbers and no file names, so the summary written from them has no harness jargon.

Usage: python3 scripts/daily_digest.py [--date YYYY-MM-DD]
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter
from datetime import date, datetime, time, timedelta
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import profile as profile_mod, qa_db, retest_queue, run_folder
from scripts.common import ROOT, HarnessError, parse_iso, read_json
from scripts.jsonschema_lite import validate

SCHEMA = "config/daily-facts.schema.json"
KEY = re.compile(r"\b[A-Z][A-Z0-9_]*-[1-9][0-9]*\b")
RESULT_STATUSES = ("PASS", "FAIL", "BLOCKED", "INCONCLUSIVE", "NOT_RUN", "NOT_APPLICABLE")
OPEN_STEP = {"pending", "in_progress", "blocked"}
LIVE_RUN = {"active", "paused"}
MAX_TEXT = 200
MAX_LIST = 8
MAX_TICKETS = 30
JARGON = {
    "run ID": re.compile(r"(?:retest_)?(?<![0-9])\d{8}T\d{6}Z(?:-[a-z0-9]{4})?(?:_\d{8}T\d{6}Z(?:-[a-z0-9]{4})?)?"),
    "case ID": re.compile(r"(?<![\w-])L-[0-9a-f]{6,12}\b"),
    "gate or rule number": re.compile(r"\b(?:gates?|rules?)\s*#?\s*\d+(?:\s*(?:,|and|-|/)\s*\d+)*", re.I),
    "file name": re.compile(r"\b[\w.-]+\.(?:json|jsonl|md|py|sql|yaml|yml)\b"),
}
STEP_LABELS = {
    "scope": "scope agreement",
    "prepare": "preparation of requirements, devices and environment",
    "plan": "test plan and its acceptance",
    "execute": "test execution",
    "verify_report": "verification and report",
    "maintain": "test case maintenance",
    "close": "closure",
    "requirements_review": "requirements review",
    "registry": "requirements registry update",
    "static_analysis": "static analysis",
}
ANALYSES = {
    "requirements-review.md": "requirements review",
    "static-findings.md": "static analysis",
    "design-review.md": "design review",
}
SYSTEMS = {"jira": "Jira", "testomatio": "testomat.io", "postman": "Postman"}


# --- window and text helpers ------------------------------------------------------------------------

def _as_date(today: date | datetime | str | None) -> date:
    if today is None:
        return date.today()
    if isinstance(today, datetime):
        return today.date()
    if isinstance(today, date):
        return today
    try:
        return date.fromisoformat(str(today))
    except ValueError:
        raise HarnessError(f"The day must be YYYY-MM-DD, got {today!r}") from None


def window(today: date | datetime | str | None = None) -> tuple[datetime, datetime]:
    """(start, end) in local time: start of the previous working day (Monday and weekend: Friday), end of today."""
    day = _as_date(today)
    back = {0: 3, 6: 2}.get(day.weekday(), 1)
    start = datetime.combine(day - timedelta(days=back), time()).astimezone()
    end = datetime.combine(day + timedelta(days=1), time()).astimezone()
    return start, end


def jargon(text: str) -> list[str]:
    """Harness jargon found in a text meant for the summary."""
    return [name for name, pattern in JARGON.items() if pattern.search(text or "")]


def plain(text: str | None, limit: int = MAX_TEXT) -> str:
    """Remove run IDs, case IDs, gate and rule numbers and file names; collapse what is left."""
    value = " ".join(str(text or "").split())
    for pattern in JARGON.values():
        value = pattern.sub("", value)
    value = re.sub(r"\(\s*[,;:]?\s*\)|\[\s*\]", "", value)
    value = re.sub(r"\s+([,.;:)])", r"\1", " ".join(value.split())).strip(" ,;:-")
    return value[:limit].rstrip()


def _texts(values, limit: int = MAX_LIST) -> list[str]:
    out = []
    for value in values:
        cleaned = plain(value)
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return out[:limit]


def _moment(value) -> float | None:
    try:
        return parse_iso(str(value)).timestamp() if value else None
    except ValueError:
        return None


def _in(moment: float | None, start: float, end: float) -> bool:
    return moment is not None and start <= moment < end


def _mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def _read_json(path: Path):
    try:
        return read_json(path) if path.is_file() else None
    except (HarnessError, OSError):
        return None


def _entries(text: str) -> int:
    """Entries of a Markdown list document: level 2-3 headings, else list items, else table body rows."""
    headings = re.findall(r"^#{2,3}\s+\S", text, re.M)
    if headings:
        return len(headings)
    items = re.findall(r"^\s*(?:[-*]|\d+\.)\s+\S", text, re.M)
    if items:
        return len(items)
    rows = [line for line in text.splitlines() if line.strip().startswith("|") and not re.match(r"^\s*\|[\s:|-]+\|\s*$", line)]
    return max(len(rows) - 1, 0)


def _first_heading(path: Path) -> str | None:
    try:
        match = re.search(r"^#{1,6}\s+(.+)$", path.read_text(encoding="utf-8"), re.M)
    except (OSError, UnicodeDecodeError):
        return None
    return match.group(1).strip() if match else None


def _questions(path: Path) -> int:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return 0
    return sum(1 for line in text.splitlines() if line.strip().endswith("?"))


# --- one run -----------------------------------------------------------------------------------------

def _is_testomat_publish(action: str) -> bool:
    name = action.split(":", 1)[0].replace("_", "-")
    return name.startswith("testomat") and "publish" in name


def _consent_label(action: str) -> str:
    if _is_testomat_publish(action):
        return "testomat.io publication of the test case changes"
    return plain(action.split(":", 1)[0].replace("-", " ").replace("_", " "))


def _step_label(step: dict) -> str:
    return STEP_LABELS.get(step.get("id"), "") or plain(str(step.get("name", "")).split(":", 1)[0])


def _testomat_changes(run_dir: Path, run: dict, start: float, end: float) -> dict:
    path = run_dir / "testcase-changes.md"
    if not path.is_file():
        return {"state": "none", "items": 0}
    text = path.read_text(encoding="utf-8", errors="replace")
    items = _entries(text)
    consents = [c for c in run.get("consents", []) if _is_testomat_publish(str(c.get("action", "")))]
    if consents:
        granted = any(_in(_moment(c.get("granted_at")), start, end) for c in consents)
        return {"state": "accepted", "items": items} if granted else {"state": "none", "items": 0}
    if items == 0 or re.search(r"\bno changes\b", text, re.I):
        return {"state": "no_changes", "items": 0} if _in(_mtime(path), start, end) else {"state": "none", "items": 0}
    return {"state": "waiting_for_acceptance", "items": items}


def _executed_by(scenarios: list[dict]) -> dict:
    return dict(sorted(Counter(s["executed_by"] for s in scenarios if s.get("executed_by")).items()))


def _blockers(run: dict, scenarios: list[dict], live: bool) -> list[str]:
    found = []
    for scenario in scenarios:
        if scenario.get("status") == "BLOCKED":
            reason = plain(scenario.get("reason"), 120)
            found.append(f"{plain(scenario.get('title'), 70) or 'a case'} on {scenario.get('platform', 'a platform')} "
                         f"is blocked" + (f": {reason}" if reason else ""))
    if live:
        for step in run.get("steps", []):
            if step.get("status") == "blocked":
                note = plain(step.get("note"), 120)
                found.append(f"{_step_label(step)} is blocked" + (f": {note}" if note else ""))
    return _texts(found)


def _waiting(run_dir: Path, run: dict, changes: dict) -> list[str]:
    waiting = []
    plan = _read_json(run_dir / "plan.json") or {}
    if plan.get("status") == "proposed":
        waiting.append("test plan waiting for the tester's acceptance")
    if changes["state"] == "waiting_for_acceptance":
        waiting.append(f"{changes['items']} test case changes waiting for the tester's acceptance before testomat.io")
    for write in run.get("external_writes", []):
        if write.get("status") == "planned" and write.get("system") in SYSTEMS:
            waiting.append(f"{SYSTEMS[write['system']]} {plain(write.get('action'), 60) or 'update'} planned")
    for request in sorted((run_dir / "requests").glob("*.json")) if (run_dir / "requests").is_dir() else []:
        data = _read_json(request) or {}
        if data.get("status") == "open":
            waiting.append(f"pending {plain(data.get('role'), 40) or 'role'} work: {plain(data.get('reason'), 120)}")
    return _texts(waiting)


def ticket_facts(run_dir: Path, start: datetime, end: datetime) -> dict | None:
    """Facts of one task run, or None when the run has no ticket, was not worked on in the window and is not live."""
    run = _read_json(run_dir / "run.json")
    if not isinstance(run, dict) or not run.get("issue") or not KEY.fullmatch(str(run["issue"])):
        return None
    lo, hi = start.timestamp(), end.timestamp()
    created = _moment(run.get("created_at"))
    if created is not None and created >= hi:
        return None
    live = run.get("status") in LIVE_RUN
    results = _read_json(run_dir / "run-results.json") or {}
    scenarios = [s for s in results.get("scenarios", []) if isinstance(s, dict)]

    stamps = [_moment(run.get("updated_at")), created]
    stamps += [_moment(s.get(k)) for s in run.get("steps", []) for k in ("started_at", "finished_at")]
    stamps += [_moment(c.get("granted_at")) for c in run.get("consents", [])]
    files = [run_dir / "run-results.json", run_dir / "plan.json", run_dir / "testcase-changes.md",
             run_dir / "clarification-questions.md", *(run_dir / name for name in ANALYSES)]
    drafts = sorted((run_dir / "defect-handoff").glob("*.md")) if (run_dir / "defect-handoff").is_dir() else []
    automation = [p for p in (run_dir / "automation").rglob("*") if p.is_file() and not p.name.startswith(".")] \
        if (run_dir / "automation").is_dir() else []
    stamps += [_mtime(p) for p in files + drafts + automation if p.exists()]
    worked = any(_in(s, lo, hi) for s in stamps)
    if not worked and not live:
        return None

    counts = Counter(s.get("status") for s in scenarios)
    changes = _testomat_changes(run_dir, run, lo, hi)
    design = run_dir / "design-review.md"
    facts = {
        "key": run["issue"],
        "mode": run.get("mode"),
        "run_status": run.get("status"),
        "worked_in_window": worked,
        "results": {status: counts.get(status, 0) for status in RESULT_STATUSES},
        "executed_by": _executed_by(scenarios),
        "defect_drafts": _texts(_first_heading(p) for p in drafts if _in(_mtime(p), lo, hi)),
        "testomat_changes": changes,
        "automation_written": sum(1 for p in automation if _in(_mtime(p), lo, hi)),
        "analyses": _texts(label for name, label in ANALYSES.items() if _in(_mtime(run_dir / name), lo, hi)),
        "design_differences": _entries(design.read_text(encoding="utf-8", errors="replace"))
        if _in(_mtime(design), lo, hi) else 0,
        "blockers": _blockers(run, scenarios, live),
        "open_questions": _questions(run_dir / "clarification-questions.md")
        + sum(len(s.get("open_questions") or []) for s in scenarios),
        "open_steps": _texts(_step_label(s) for s in run.get("steps", []) if s.get("status") in OPEN_STEP) if live else [],
        "waiting": _waiting(run_dir, run, changes) if live else [],
        "consents_granted": _texts(_consent_label(str(c.get("action", ""))) for c in run.get("consents", [])
                                   if _in(_moment(c.get("granted_at")), lo, hi)),
    }
    verdict = (results.get("verdict") or {}).get("status") if isinstance(results.get("verdict"), dict) else None
    if verdict in RESULT_STATUSES:
        facts["verdict"] = verdict
    facts["_last"] = max([s for s in stamps if s is not None] or [0.0])
    return facts


def run_dirs(root: Path, data: dict) -> list[Path]:
    base = run_folder.artifact_root(root, data)
    return sorted(p.parent for p in base.glob("task-*/*/run.json"))


# --- database facts ----------------------------------------------------------------------------------

def _retest(root: Path, data: dict, path: Path, jira) -> dict:
    try:
        result = retest_queue.queue(root, jira, data=data, db=path, sync=False)
    except HarnessError as exc:
        return {"status": "unavailable", "message": plain(str(exc), 300) or "retest queue unavailable", "as_of": None, "items": []}
    text_allowed = (data.get("ai_policy") or {}).get("ticket_text") in {"allowed", "sanitized_only"}
    items = []
    for row in result["rows"]:
        item = {"key": row["key"], "status": row["status"], "priority": row.get("priority") or "None",
                "basis": row["basis"]["kind"]}
        title = plain(row.get("title"), 120) if text_allowed else ""
        if title:
            item["title"] = title
        items.append(item)
    out = {"status": result["status"], "as_of": result.get("as_of"), "items": items}
    if result["status"] == "no_statuses":
        out["message"] = "The project profile names no Jira statuses that mean ready for a retest"
    elif result.get("message"):
        out["message"] = plain(result["message"], 300)
    return out


def _database(root: Path, data: dict, path: Path, start: datetime, end: datetime) -> dict:
    if not path.is_file():
        return {"available": False, "message": "No project database yet (run the Jira sync)"}
    try:
        result = qa_db.stats(root, data, "daily_facts", params={"since": start.isoformat(), "until": end.isoformat()}, path=path)
    except HarnessError as exc:
        return {"available": False, "message": plain(str(exc), 300)}
    out = {"available": True, "as_of": result["as_of"], "stale": bool(result["stale"]), "rows": []}
    if result.get("rows") is None:
        out["message"] = plain(result["message"], 300)
    else:
        out["rows"] = [{"fact": r[0], "priority": str(r[1]), "issues": int(r[2])} for r in result["rows"]]
    return out


# --- collect -----------------------------------------------------------------------------------------

def check_facts(facts: dict, root: Path = ROOT) -> list[str]:
    """Schema errors plus jargon in any text field (timestamps and keys are not text for the summary)."""
    errors = validate(facts, read_json(Path(root) / SCHEMA))

    def walk(value, where):
        if isinstance(value, dict):
            for key, item in value.items():
                if key not in {"window", "as_of", "date"}:
                    walk(item, f"{where}.{key}")
        elif isinstance(value, list):
            for index, item in enumerate(value):
                walk(item, f"{where}[{index}]")
        elif isinstance(value, str):
            errors.extend(f"{where}: {kind} in {value!r}" for kind in jargon(value))
    walk(facts, "facts")
    return errors


def collect(root: Path = ROOT, today: date | datetime | str | None = None, *, data: dict | None = None, jira=None,
            db: Path | None = None) -> dict:
    """The facts JSON for the daily summary (no model; Jira only through the incremental sync and /myself)."""
    root = Path(root)
    data = data or profile_mod.load(root)
    day = _as_date(today)
    start, end = window(day)
    found = [f for f in (ticket_facts(d, start, end) for d in run_dirs(root, data)) if f is not None]
    found.sort(key=lambda t: (-t["_last"], t["key"]))
    tickets = [{k: v for k, v in t.items() if k != "_last"} for t in found[:MAX_TICKETS]]
    path = Path(db or qa_db.db_path(root))
    jira = retest_queue.LazyJira(data, jira)
    sync_note = retest_queue.sync_if_stale(root, data, path, jira)
    database = _database(root, data, path, start, end)
    if sync_note:
        database["sync"] = plain(sync_note, 300)
    facts = {
        "schema_version": 1,
        "date": day.isoformat(),
        "window": {"start": start.isoformat(), "end": end.isoformat()},
        "language": data.get("daily_language") or data.get("artifact_language") or "en",  # the tester's summary
        "tickets": tickets,
        "retest_queue": _retest(root, data, path, jira),
        "database": database,
    }
    if len(found) > MAX_TICKETS:
        facts["runs_not_listed"] = len(found) - MAX_TICKETS
    errors = check_facts(facts, root)
    if errors:
        raise HarnessError("Daily facts failed their check:\n  " + "\n  ".join(errors[:10]))
    return facts


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    import argparse
    parser = argparse.ArgumentParser(description="Facts for the daily summary as JSON (no model)")
    parser.add_argument("--date", help="Day of the summary, YYYY-MM-DD (default today)")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(collect(root, args.date), indent=2, ensure_ascii=False))
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
