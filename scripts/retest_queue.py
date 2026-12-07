"""Retest queue (brief section 10): the tester's defects in a ready-for-QA status, each with a proposed retest basis.

After an incremental Jira sync when the data is older than `db_max_staleness_hours` (the `qa.py stats` path), the
tester's Jira account ID is read once with `GET /rest/api/3/myself` (decision 2026-12-02: no profile field) and cached
in `sync_state` (source `jira-myself:<site>`, the account ID in `cursor`; `as_of` reads only `jira:<KEY>` rows). The
named query `retest_queue` selects issues reported by that account in the profile's `retest_statuses`. Each row gets
a retest basis: the run, case, platform and evidence path from `defect_links` when the defect is linked to a run,
otherwise the enrichment summary and steps, or a description excerpt when the issue is not enriched. At most
`stats_max_rows` rows, with the data date and scope. Jira is only read; nothing in Jira changes.

Usage: python3 scripts/retest_queue.py [--json] [--no-sync]
"""
from __future__ import annotations

import argparse
import contextlib
import json
import sqlite3
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import jira_api, jira_sync, profile as profile_mod, qa_db
from scripts.common import ROOT, HarnessError

MYSELF_SOURCE = "jira-myself"
MYSELF_PATH = "/rest/api/3/myself"
EXCERPT_CHARS = 300
MAX_LINKS = 5
NO_STATUSES = ("The profile has no retest_statuses, so there is no retest queue: add the Jira statuses that mean "
               "'ready for QA' with /qa-init --change")


class LazyJira:
    """Creates the Jira client on first use, so fresh data with a cached account needs no keychain read."""

    def __init__(self, data: dict, client=None):
        self.data, self.client = data, client

    def __call__(self):
        if self.client is None:
            self.client = jira_api.from_profile(self.data)
        return self.client


def _lazy(data: dict, jira) -> LazyJira:
    return jira if isinstance(jira, LazyJira) else LazyJira(data, jira)


def sync_if_stale(root: Path, data: dict, path: Path, jira=None) -> str | None:
    """Incremental Jira sync before a query on stale data, as `qa.py stats` does it (brief section 7); no model."""
    if not (data.get("tracker") or {}).get("project_key") or not Path(path).is_file():
        return None
    with contextlib.closing(sqlite3.connect(path)) as conn:
        if not qa_db.is_stale(qa_db.as_of(conn), data):
            return None
    try:
        report = jira_sync.sync(root, data, client=_lazy(data, jira)(), db=path)
        return f"synced first: {report['inserted']} new, {report['updated']} updated"
    except HarnessError as exc:
        return f"incremental sync failed, data may be stale: {exc}"


def myself_source(data: dict) -> str:
    return f"{MYSELF_SOURCE}:{(data.get('tracker') or {}).get('site') or 'default'}"


def tester_account(path: Path, data: dict, jira=None) -> tuple[str, str]:
    """The tester's Jira account ID: from the cache in sync_state, else one GET /myself, then cached."""
    source = myself_source(data)
    with contextlib.closing(sqlite3.connect(path)) as conn:
        row = conn.execute("SELECT cursor FROM sync_state WHERE source = ?", (source,)).fetchone()
    if row and row[0]:
        return row[0], "cache"
    answer = _lazy(data, jira)().call("GET", MYSELF_PATH) or {}
    account = answer.get("accountId") if isinstance(answer, dict) else None
    if not account:
        raise HarnessError("Jira /myself returned no accountId; check the keychain entry of the project's Jira token")
    qa_db.record_sync(Path(path), source, 0, cursor=account)
    return account, "jira"


def _basis(conn: sqlite3.Connection, key: str) -> dict:
    links = conn.execute("SELECT run_id, case_id, platform, build, evidence_path, linked_at FROM defect_links "
                         "WHERE jira_key = ? ORDER BY linked_at DESC LIMIT ?", (key, MAX_LINKS)).fetchall()
    runs = [{"run": r[0], "case": r[1], "platform": r[2], "build": r[3], "evidence": r[4], "linked_at": r[5]} for r in links]
    cases = [r for r in runs if not r["case"].startswith("F-")]
    if cases:
        first = cases[0]
        return {"kind": "linked_run", "links": runs,
                "proposal": f"retest {first['case']} on {first['platform']} with the plan and evidence of run {first['run']}"}
    if runs:  # only an explore run's finding: no plan case to rerun, its steps and evidence are the basis
        first = runs[0]
        return {"kind": "finding", "links": runs,
                "proposal": f"retest on {first['platform']} from the steps and evidence of explore run {first['run']} "
                            f"(findings/{first['case']}.json; not a plan case)"}
    enriched = conn.execute("SELECT summary, repro_steps, area FROM enrichment WHERE key = ?", (key,)).fetchone()
    description = conn.execute("SELECT description_md FROM jira_issues WHERE key = ?", (key,)).fetchone()
    excerpt = " ".join(((description or [None])[0] or "").split())[:EXCERPT_CHARS]
    if enriched:
        steps = json.loads(enriched[1] or "[]")
        return {"kind": "enrichment", "summary": enriched[0], "steps": steps, "area": enriched[2], "description_excerpt": excerpt,
                "proposal": "retest from the enrichment steps" if steps else "retest from the enrichment summary and the description"}
    return {"kind": "description", "summary": None, "steps": [], "area": None, "description_excerpt": excerpt,
            "proposal": "retest from the description (not enriched yet)" if excerpt else "no steps or description: ask the tester"}


def with_basis(path: Path, rows: list[dict]) -> list[dict]:
    conn = qa_db.connect_readonly(Path(path))
    try:
        return [dict(row, basis=_basis(conn, row["key"])) for row in rows]
    finally:
        conn.close()


def queue(root: Path = ROOT, jira=None, *, data: dict | None = None, db: Path | None = None, sync: bool = True) -> dict:
    """The retest queue with a basis per issue; at most stats_max_rows rows, with as_of and scope."""
    root = Path(root)
    data = data or profile_mod.load(root)
    statuses = list(data.get("retest_statuses") or [])
    scope = {"project": (data.get("tracker") or {}).get("project_key") or None,
             "window_months": data.get("jira_sync_window_months"), "statuses": statuses}
    if not statuses:
        return {"query": "retest_queue", "status": "no_statuses", "as_of": None, "stale": None, "scope": scope,
                "row_count": 0, "rows": [], "message": NO_STATUSES}
    path = Path(db or qa_db.db_path(root))
    if not path.is_file():
        raise HarnessError("The project database does not exist yet; run python3 qa.py sync first")
    jira = _lazy(data, jira)
    note = sync_if_stale(root, data, path, jira) if sync else None
    account, account_source = tester_account(path, data, jira)
    result = qa_db.stats(root, data, "retest_queue", params={"reporter": account, "statuses": json.dumps(statuses)}, path=path)
    out = {"query": "retest_queue", "status": "ok", "as_of": result["as_of"], "stale": result["stale"],
           "scope": dict(result["scope"], statuses=statuses, reporter="the tester (Jira /myself, cached)"),
           "row_count": result["row_count"], "rows": [], "account_source": account_source}
    if result.get("rows") is None:
        out.update(status="too_many", message=f"{result['row_count']} issues wait for a retest, more than stats_max_rows; "
                   "narrow retest_statuses or retest the oldest first")
    else:
        out["rows"] = with_basis(path, [dict(zip(result["columns"], row)) for row in result["rows"]])
    if note:
        out["sync"] = note
    if result.get("note"):
        out["note"] = result["note"]
    return out


def render(result: dict) -> str:
    head = (f"retest_queue: {result['row_count']} issues; data as of {result.get('as_of') or 'never synced'}"
            f"{' (STALE)' if result.get('stale') else ''}; statuses {', '.join(result['scope']['statuses']) or 'none'}")
    lines = [head]
    if result.get("sync"):
        lines.append(result["sync"])
    if result.get("message"):
        lines.append(result["message"])
    for row in result["rows"]:
        basis = row["basis"]
        lines.append(f"- {row['key']} [{row['status']}, {row.get('priority') or 'None'}] {row['title']}: {basis['proposal']}")
        for link in basis.get("links", [])[1:]:
            lines.append(f"  also {link['case']} on {link['platform']} (run {link['run']})")
        if basis["kind"] == "linked_run" and basis["links"][0].get("evidence"):
            lines.append(f"  evidence: {basis['links'][0]['evidence']}")
        for number, step in enumerate(basis.get("steps") or [], 1):
            lines.append(f"  {number}. {step}")
    return "\n".join(lines)


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description="Retest queue: the tester's defects ready for QA (read only in Jira)")
    parser.add_argument("--json", action="store_true", help="Print the result as JSON")
    parser.add_argument("--no-sync", action="store_true", help="Skip the incremental sync of stale data")
    args = parser.parse_args(argv)
    try:
        result = queue(root, sync=not args.no_sync)
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result) if args.json else render(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
