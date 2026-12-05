"""ledger/executions.jsonl: one row per execution of a case (brief section 7, rules 31 and 50).

Two kinds of rows:

- Verified rows: written through `qa.py state` when the case gets its final status after the Verifier (`verified: true`,
  with the sha256 prefixes of its evidence, so `validate_evidence.py` finds a copy of earlier evidence); rows written by
  builds 0.3-0.4 at the executor merge have `verified: false` and never count for the rule of three.
- Runner rows (build step 6): every automation run of a flow (a task's Maestro run merged by `qa.py state`, a suite run
  of `qa.py suite`, the automation agent's validation and probe runs) with `status_source: runner`, `verified: false`
  and `flaky` (PASS only after the immediate re-run, brief section 9). They feed the flaky rate and the quarantine and
  never count for the rule of three.

`candidates` counts verified PASS rows on distinct builds with the same steps hash; the same build on two platforms and
retests of one build count once. Stability and exclusions are checked by `automation_candidates.py`.

Quarantine (rule 50): the flaky rate is the share of flaky runner rows among the last 10 runs of a case's automation;
with 3 flaky runs in that window the automation goes to quarantine (it still runs in suites, its result is not evidence
and the agent executes the case); 3 consecutive green runs (PASS without a re-run) bring it back.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
from collections import Counter
from pathlib import Path

from scripts.common import ROOT, HarnessError, iso, read_json, write_text_atomic
from scripts.jsonschema_lite import validate

LEDGER = "ledger/executions.jsonl"
SCHEMA = "config/execution-ledger.schema.json"
RULE_OF_THREE = 3
QUARANTINE_DEFAULTS = {"window": 10, "flaky_to_quarantine": 3, "green_to_release": 3}


def steps_hash(case: dict) -> str:
    """Hash of the executed steps: the same hash means the same steps (rule 31)."""
    text = json.dumps({"steps": case.get("steps", []), "setup": case.get("setup") or ""}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def read(root: Path = ROOT) -> list[dict]:
    path = Path(root) / LEDGER
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def is_runner(row: dict) -> bool:
    return row.get("status_source") == "runner"


def _key(row: dict) -> tuple:
    if is_runner(row):
        return ("runner", row["case_id"], row["run_id"], row["platform"], row.get("junit") or row["executed_at"])
    return (row["case_id"], row["run_id"], row["platform"], row.get("batch"), row["verified"])


def append(root: Path, rows: list[dict]) -> int:
    """Append rows (qa.py only). A row already present (verified: case, run, platform, batch and verified flag; runner:
    case, run, platform and JUnit report) is kept, so the verified row of an execution sits next to the unverified row an
    older build wrote and a merge that runs twice adds nothing."""
    if not rows:
        return 0
    schema = read_json(Path(root) / SCHEMA)
    for row in rows:
        errors = validate(row, schema)
        if errors:
            raise HarnessError("ledger row is invalid: " + "; ".join(errors[:5]))
    existing = read(root)
    keys = {_key(r) for r in existing}
    new = []
    for row in rows:
        if _key(row) not in keys:
            keys.add(_key(row))
            new.append(row)
    path = Path(root) / LEDGER
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    write_text_atomic(path, text + "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in new), mode=0o644)
    return len(new)


def runner_row(case_id: str, platform: str, run_id: str, build: str, status: str, flaky: bool, suite: str, target: str,
               flow: str, flow_sha: str | None, junit: str | None, seconds: float | None = None,
               executed_at: str | None = None, executed_by: str = "maestro") -> dict:
    row = {"case_id": case_id, "executed_at": executed_at or iso(), "build": build or "unknown", "platform": platform,
           "executed_by": executed_by, "status": status, "run_id": run_id, "steps_hash": flow_sha or "0" * 16,
           "verified": False, "status_source": "runner", "flaky": bool(flaky), "suite": suite, "target": target,
           "flow": flow}
    if flow_sha:
        row["flow_sha"] = flow_sha
    if junit:
        row["junit"] = junit
    if seconds is not None:
        row["seconds"] = round(float(seconds), 1)
    return row


def counted_passes(rows: list[dict], case_id: str) -> dict:
    """Verified PASS rows of a case grouped by steps hash; each build counts once."""
    groups: dict[str, set[str]] = {}
    for row in rows:
        if row["case_id"] == case_id and row["status"] == "PASS" and row["verified"] and not is_runner(row):
            groups.setdefault(row["steps_hash"], set()).add(row["build"])
    return {h: sorted(builds) for h, builds in groups.items()}


def candidates(root: Path = ROOT, rows: list[dict] | None = None) -> list[dict]:
    rows = read(root) if rows is None else rows
    out = []
    for case_id in sorted({r["case_id"] for r in rows}):
        for digest, builds in counted_passes(rows, case_id).items():
            if len(builds) >= RULE_OF_THREE:
                out.append({"case_id": case_id, "steps_hash": digest, "builds": builds, "reason": "rule of three"})
    return out


def runner_history(rows: list[dict], case_id: str) -> list[dict]:
    return sorted((r for r in rows if r["case_id"] == case_id and is_runner(r)), key=lambda r: r["executed_at"])


def quarantine_state(history: list[dict], settings: dict | None = None) -> dict:
    """Walk the runner rows of one case in time order. 3 flaky in the last 10 enter quarantine; 3 consecutive green
    runs after entering release it. A FAIL that failed twice is a failure, not flakiness."""
    cfg = dict(QUARANTINE_DEFAULTS, **(settings or {}))
    window: list[dict] = []
    quarantined, since, streak = False, None, 0
    for row in history:
        window = (window + [row])[-cfg["window"]:]
        green = row["status"] == "PASS" and not row.get("flaky")
        if quarantined:
            streak = streak + 1 if green else 0
            if streak >= cfg["green_to_release"]:
                quarantined, since, streak = False, None, 0
                window = []  # a fresh start: the flaky runs before the fix do not count again
        elif sum(1 for r in window if r.get("flaky")) >= cfg["flaky_to_quarantine"]:
            quarantined, since, streak = True, row["executed_at"], 0
    flaky = sum(1 for r in window if r.get("flaky"))
    return {"quarantine": quarantined, "since": since, "green_streak": streak, "flaky_in_window": flaky,
            "runs_in_window": len(window), "flaky_rate": round(flaky / len(window), 2) if window else None}


def apply_quarantine(index: dict, rows: list[dict], settings: dict | None = None) -> dict:
    """Set flaky, flaky_rate and quarantine on every index entry from its runner rows."""
    for case_id, entry in (index.get("entries") or {}).items():
        history = runner_history(rows, case_id)
        if not history:
            continue
        state = quarantine_state(history, settings)
        entry["flaky"] = state["flaky_in_window"] > 0
        entry["flaky_rate"] = state["flaky_rate"]
        entry["quarantine"] = state["quarantine"]
        entry["quarantined_at"] = state["since"]
    return index


def case_stats(rows: list[dict], case_id: str, settings: dict | None = None) -> dict:
    mine = [r for r in rows if r["case_id"] == case_id]
    verified = [r for r in mine if r["verified"] and not is_runner(r)]
    runner = runner_history(rows, case_id)
    last = max(verified, key=lambda r: r["executed_at"]) if verified else None
    return {"case_id": case_id, "executions": len(verified), "statuses": dict(Counter(r["status"] for r in verified)),
            "executed_by": dict(Counter(r["executed_by"] for r in verified)),
            "platforms": sorted({r["platform"] for r in verified}),
            "pass_builds": {h: len(b) for h, b in counted_passes(rows, case_id).items()},
            "last": {"status": last["status"], "build": last["build"], "platform": last["platform"], "at": last["executed_at"]}
            if last else None,
            "automation_runs": len(runner), "automation": quarantine_state(runner, settings) if runner else None}


def stats(root: Path = ROOT, case_id: str | None = None, settings: dict | None = None) -> dict:
    """Ledger statistics without a model: totals, executed-by share, flaky and quarantined automation, candidates by
    the rule of three, and per-case rows (one case with --case, else the 50 most executed)."""
    rows = read(root)
    verified = [r for r in rows if r["verified"] and not is_runner(r)]
    runner = [r for r in rows if is_runner(r)]
    cases = sorted({r["case_id"] for r in rows})
    per_case = [case_stats(rows, c, settings) for c in ([case_id] if case_id else cases)]
    automated = [s for s in per_case if s["automation"]]
    out = {"rows": len(rows), "verified": len(verified), "unverified": sum(1 for r in rows if not r["verified"] and not is_runner(r)),
           "runner_rows": len(runner), "cases": len(cases), "builds": sorted({r["build"] for r in verified}),
           "executed_by": dict(Counter(r["executed_by"] for r in verified)),
           "verified_pass": sum(1 for r in verified if r["status"] == "PASS"),
           "flaky": [{"case_id": s["case_id"], "flaky_rate": s["automation"]["flaky_rate"]} for s in automated
                     if s["automation"]["flaky_in_window"]],
           "quarantine": [{"case_id": s["case_id"], "since": s["automation"]["since"]} for s in automated
                          if s["automation"]["quarantine"]],
           "candidates": candidates(root, rows)}
    if case_id:
        out["case"] = per_case[0]
    else:
        out["top_cases"] = sorted(per_case, key=lambda s: (-s["executions"], s["case_id"]))[:50]
    return out


def summary(root: Path = ROOT) -> dict:
    rows = read(root)
    return {"rows": len(rows), "unverified": sum(1 for r in rows if not r["verified"] and not is_runner(r)),
            "verified_pass": sum(1 for r in rows if r["verified"] and r["status"] == "PASS" and not is_runner(r)),
            "runner_rows": sum(1 for r in rows if is_runner(r)), "candidates": candidates(root, rows)}


def sync_db(root: Path, db: Path) -> int:
    """Index the ledger in the database (the JSONL stays the source of truth): executions and automation_runs."""
    if not Path(db).is_file():
        return 0
    rows = read(root)
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        has_runs = conn.execute("SELECT name FROM sqlite_master WHERE name = 'automation_runs'").fetchone() is not None
        if has_runs:
            conn.execute("DELETE FROM automation_runs")
        for r in rows:
            if is_runner(r):
                if has_runs:
                    conn.execute("INSERT INTO automation_runs (case_id, executed_at, build, platform, status, flaky, suite, "
                                 "target, flow, run_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                 (r["case_id"], r["executed_at"], r["build"], r["platform"], r["status"], int(bool(r.get("flaky"))),
                                  r.get("suite"), r.get("target"), r.get("flow"), r["run_id"]))
                continue
            conn.execute("INSERT OR REPLACE INTO executions (case_id, executed_at, build, platform, executed_by, status, run_id, "
                         "steps_hash, verified) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (r["case_id"], r["executed_at"], r["build"], r["platform"], r["executed_by"], r["status"], r["run_id"],
                          r["steps_hash"], int(r["verified"])))
    return len(rows)
