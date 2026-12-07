"""Link a Jira defect the tester filed from a run to the run's result (brief section 10, "Linking a defect to the run").

The tester files defects by hand, so the harness learns the key afterwards. `link` stores it on the result row
(`run-results.json` through `qa.py state`), in the defect draft's attachment manifest (`jira_key`) and in the
`defect_links` table with the build and the evidence path, so the retest queue and later retests find the run where
the defect was found. `suggest` runs after a sync when the tester has not named the key: defects the tester reported,
created after the draft was written, whose title matches the draft (FTS5); the tester confirms one with one choice.
Nothing is written to Jira.

Usage: python3 qa.py defect link <run> --case L-x --platform <p> --key KEY-1 --by <name>
       python3 qa.py defect link <run> --finding F-n --key KEY-1 --by <name>   (an explore run's finding)
       python3 qa.py defect suggest <run>
"""
from __future__ import annotations

import contextlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from scripts import qa_db, state
from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic

TITLE = re.compile(r"^#\s+(.+)$", re.M)


def _manifest_update(run_dir: Path, case_id: str, key: str) -> int:
    changed = 0
    for path in Path(run_dir).glob("defect-handoff/**/attachment-manifest.json"):
        data = read_json(path)
        items = data if isinstance(data, list) else data.get("attachments", data.get("files", []))
        for item in items:
            if isinstance(item, dict) and item.get("scenario") == case_id:
                item["jira_key"] = key
                changed += 1
        write_json_atomic(path, data)
    return changed


def link(run_dir: Path, case_id: str, platform: str, key: str, by: str, root: Path = ROOT) -> dict:
    run_dir = Path(run_dir).resolve()
    scenario = state.link_defect(run_dir, case_id, platform, key, by, root)
    evidence = next(iter(scenario.get("evidence") or []), None)
    db = qa_db.db_path(root)
    rows = 0
    if db.is_file():
        with contextlib.closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("INSERT OR REPLACE INTO defect_links (jira_key, case_id, run_id, platform, build, linked_at, evidence_path) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?)", (key, case_id, read_json(run_dir / "run.json")["run_id"], platform,
                                                         scenario.get("build"), iso(), evidence))
            rows = 1
    return {"key": key, "case": case_id, "platform": platform, "manifest_entries": _manifest_update(run_dir, case_id, key),
            "defect_links_rows": rows}


def link_finding(run_dir: Path, finding_id: str, key: str, by: str, root: Path = ROOT) -> dict:
    """An explore run's finding (exploration P1): the key goes into findings/F-<n>.json and the defect_links table."""
    run_dir = Path(run_dir).resolve()
    path = run_dir / "findings" / f"{finding_id}.json"
    if not re.fullmatch(r"F-[1-9][0-9]*", finding_id or "") or not path.is_file():
        raise HarnessError(f"No finding {finding_id} in this run (qa.py explore list)")
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*-[1-9][0-9]*", key or ""):
        raise HarnessError(f"{key!r} is not a Jira key")
    finding = read_json(path)
    if not finding.get("platform"):
        raise HarnessError(f"{finding_id} has no platform yet: answer it first (qa.py explore answer <run> --finding "
                           f"{finding_id} --field platform --text <platform>)")
    linked_at = iso()
    db = qa_db.db_path(root)
    rows = 0
    if db.is_file():  # the table first: a failed insert leaves the finding unlinked rather than half linked
        with contextlib.closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("INSERT OR REPLACE INTO defect_links (jira_key, case_id, run_id, platform, build, linked_at, evidence_path) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?)", (key, finding_id, read_json(run_dir / "run.json")["run_id"],
                                                         finding["platform"], None, linked_at,
                                                         next(iter(finding.get("files") or []), None)))
            rows = 1
    finding.update(jira_key=key, linked_by=by, linked_at=linked_at)
    write_json_atomic(path, finding)
    return {"key": key, "finding": finding_id, "defect_links_rows": rows}


def drafts(run_dir: Path) -> list[dict]:
    found = []
    for path in sorted(Path(run_dir).glob("defect-handoff/**/*.md")):
        match = TITLE.search(path.read_text(encoding="utf-8"))
        if match:
            written = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
            found.append({"draft": path.relative_to(run_dir).as_posix(), "title": match.group(1).strip(),
                          "written_at": iso(written)})
    return found


def suggest(run_dir: Path, root: Path = ROOT, reporter: str | None = None, sync: bool = True) -> list[dict]:
    """Up to 3 candidate keys per defect draft (tester's defects created after the draft, matching title)."""
    from scripts import profile as profile_mod, retest_queue
    data = profile_mod.load(root)
    db = qa_db.db_path(root)
    if not db.is_file():
        raise HarnessError("No project database: python3 qa.py sync first")
    if sync:
        retest_queue.sync_if_stale(root, data, db)
    if reporter is None:
        reporter = retest_queue.tester_account(db, data)[0]
    out = []
    conn = qa_db.connect_readonly(db)
    try:
        for draft in drafts(run_dir):
            try:
                text = qa_db.fts_query(draft["title"])
            except HarnessError:
                continue
            rows = conn.execute(
                "SELECT i.key, i.title, i.created_at FROM issues_fts AS f JOIN jira_issues AS i ON i.key = f.key "
                "WHERE issues_fts MATCH ? AND i.reporter = ? AND i.created_at >= ? ORDER BY bm25(issues_fts) LIMIT 3",
                (text, reporter, draft["written_at"][:10])).fetchall()
            out.append(dict(draft, candidates=[{"key": r[0], "title": r[1], "created_at": r[2]} for r in rows]))
    finally:
        conn.close()
    return out


def render(found: list[dict]) -> str:
    lines = []
    for draft in found:
        lines.append(f"{draft['draft']}: {draft['title']}")
        lines += [f"  - {c['key']} ({c['created_at'][:10]}): {c['title']}" for c in draft["candidates"]] or ["  - no match yet"]
    return "\n".join(lines) or "No defect drafts in this run."


def to_json(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)
