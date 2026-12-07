"""The project's exploration log (exploration P2, design 7.6): one row per charter session in ledger/exploration.jsonl.

The merge of a charter result (state._merge_charter) appends the row; no model writes it. A row holds what the session
explored (area, critical path, screens, entry points, accounts by alias, data variants, heuristics), how its hypotheses
ended, the candidate IDs of its findings (CH-<n>-<platform>-<k>), the build, the minutes and the run's trigger and
variant. The Planner reads the log only through `python3 qa.py explore coverage` (rule 52).
"""
from __future__ import annotations

import json
from pathlib import Path

from scripts.common import iso

LOG = "ledger/exploration.jsonl"
RESULTS = ("confirmed", "refuted", "not_checked")


def candidate_ids(charter_id: str, platform: str, findings: list[dict]) -> list[str]:
    return [f"{charter_id}-{platform}-{k}" for k in range(1, len(findings) + 1)]


def row(run: dict, batch: dict, session: dict, platform: str, charter: dict | None, build: str | None) -> dict:
    charter = charter or {}
    return {
        "date": iso(), "run": run["run_id"], "trigger": run.get("trigger") or "task",
        "variant": (run.get("explore") or {}).get("variant"), "platform": platform, "build": build,
        "batch": batch["id"], "charter": session["id"], "area": charter.get("area"),
        "critical_path": charter.get("critical_path"),
        "screens": list(session.get("screens") or []), "entry_points": list(session.get("entry_points") or []),
        "accounts": list(session.get("accounts") or []), "data_variants": list(session.get("data_variants") or []),
        "heuristics": list(session.get("heuristics") or charter.get("heuristics") or []),
        "hypotheses": {result: sum(1 for h in session["hypotheses"] if h["result"] == result) for result in RESULTS},
        "candidates": candidate_ids(session["id"], platform, session["findings"]),
        "minutes": session.get("minutes"), "cost_usd": None,
    }


def append(root: Path, entry: dict) -> None:
    path = Path(root) / LOG
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
