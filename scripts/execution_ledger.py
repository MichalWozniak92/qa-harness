"""ledger/executions.jsonl: one row per execution of a case (brief section 7, rule 31).

Rows are appended only through `qa.py state` (rule 61). Since build step 5 a row is written when the case gets its final
status after the Verifier (`verified: true`, with the sha256 prefixes of its evidence, so `validate_evidence.py` finds a
copy of earlier evidence); rows written by builds 0.3-0.4 at the executor merge have `verified: false` and never count for
the rule of three. `candidates` counts verified PASS rows on distinct builds with the same steps hash; the same build on
two platforms and retests of one build count once. Stability and exclusions (section 9) are checked when candidates are
proposed (build step 6).
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
from pathlib import Path

from scripts.common import ROOT, HarnessError, read_json, write_text_atomic
from scripts.jsonschema_lite import validate

LEDGER = "ledger/executions.jsonl"
SCHEMA = "config/execution-ledger.schema.json"
RULE_OF_THREE = 3


def steps_hash(case: dict) -> str:
    """Hash of the executed steps: the same hash means the same steps (rule 31)."""
    text = json.dumps({"steps": case.get("steps", []), "setup": case.get("setup") or ""}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def read(root: Path = ROOT) -> list[dict]:
    path = Path(root) / LEDGER
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def append(root: Path, rows: list[dict]) -> int:
    """Append rows (called by qa.py state only). A row already present for case, run, platform, batch and verified flag is
    kept, so the verified row of an execution sits next to the unverified row an older build wrote."""
    if not rows:
        return 0
    schema = read_json(Path(root) / SCHEMA)
    for row in rows:
        errors = validate(row, schema)
        if errors:
            raise HarnessError("ledger row is invalid: " + "; ".join(errors[:5]))
    existing = read(root)
    key = lambda r: (r["case_id"], r["run_id"], r["platform"], r.get("batch"), r["verified"])
    keys = {key(r) for r in existing}
    new = [r for r in rows if key(r) not in keys]
    path = Path(root) / LEDGER
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    write_text_atomic(path, text + "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in new), mode=0o644)
    return len(new)


def counted_passes(rows: list[dict], case_id: str) -> dict:
    """Verified PASS rows of a case grouped by steps hash; each build counts once."""
    groups: dict[str, set[str]] = {}
    for row in rows:
        if row["case_id"] == case_id and row["status"] == "PASS" and row["verified"]:
            groups.setdefault(row["steps_hash"], set()).add(row["build"])
    return {h: sorted(builds) for h, builds in groups.items()}


def candidates(root: Path = ROOT) -> list[dict]:
    rows = read(root)
    out = []
    for case_id in sorted({r["case_id"] for r in rows}):
        for digest, builds in counted_passes(rows, case_id).items():
            if len(builds) >= RULE_OF_THREE:
                out.append({"case_id": case_id, "steps_hash": digest, "builds": builds, "reason": "rule of three"})
    return out


def summary(root: Path = ROOT) -> dict:
    rows = read(root)
    return {"rows": len(rows), "unverified": sum(1 for r in rows if not r["verified"]),
            "verified_pass": sum(1 for r in rows if r["verified"] and r["status"] == "PASS"),
            "candidates": candidates(root)}


def sync_db(root: Path, db: Path) -> int:
    """Index the ledger in the executions table (the JSONL stays the source of truth)."""
    if not Path(db).is_file():
        return 0
    rows = read(root)
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        for r in rows:
            conn.execute("INSERT OR REPLACE INTO executions (case_id, executed_at, build, platform, executed_by, status, run_id, "
                         "steps_hash, verified) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (r["case_id"], r["executed_at"], r["build"], r["platform"], r["executed_by"], r["status"], r["run_id"],
                          r["steps_hash"], int(r["verified"])))
    return len(rows)
