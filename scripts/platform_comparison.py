"""platform_comparison.py: `platform-comparison.tsv` of a run with several platforms (brief section 11, "Platform pairs").

One row per case with the same ID on every platform: status, who executed it, how many evidence files and what was
observed, per platform. `difference` is `none` when the outcomes agree; otherwise it waits as `pending` until the
superagent classifies it after reading both results: `product` (the products behave or read differently; reported in
every platform's comment in the same words) or `setup` (file, entry point, data, account, network path or clip start
differ; record again where practical, else a short note). A rewrite keeps classifications whose outcomes did not change.
"""
from __future__ import annotations

import csv
import io
from pathlib import Path

from scripts.common import ROOT, HarnessError, write_text_atomic

NAME = "platform-comparison.tsv"
DIFFERENCES = ("none", "pending", "product", "setup")


def _cell(scenario: dict | None) -> str:
    if scenario is None:
        return "no result"
    parts = [scenario["status"] + (f"/{scenario['subtype']}" if scenario.get("subtype") else ""),
             scenario.get("executed_by", ""), f"{len(scenario.get('evidence') or [])} evidence"]
    if scenario.get("checked_scope"):
        parts.append(f"checked {scenario['checked_scope']}")
    if scenario.get("observed") or scenario.get("reason"):
        parts.append((scenario.get("observed") or scenario.get("reason") or "")[:160].replace("\t", " ").replace("\n", " "))
    return "; ".join(p for p in parts if p)


def _read(path: Path) -> dict[str, dict]:
    if not path.is_file():
        return {}
    return {row["case"]: row for row in csv.DictReader(io.StringIO(path.read_text(encoding="utf-8")), delimiter="\t")}


def rows(run_dir: Path, root: Path = ROOT) -> tuple[list[str], list[dict]]:
    from scripts import state
    run = state.load(run_dir, "run.json", root)
    plan = state.load(run_dir, "plan.json", root)
    results = state.load(run_dir, "run-results.json", root)
    platforms = [p for p in run["platforms"] if p != "api"]
    if len(platforms) < 2:
        raise HarnessError("platform-comparison.tsv needs a run with at least two platforms")
    index = {(s["id"], s["platform"]): s for s in results["scenarios"]}
    old = _read(Path(run_dir) / NAME)
    out = []
    for case in plan["cases"]:
        mine = [p for p in platforms if p in case["platforms"]]
        if len(mine) < 2:
            continue
        cells = {p: _cell(index.get((case["id"], p))) for p in mine}
        statuses = {(index.get((case["id"], p)) or {}).get("status") for p in mine}
        same = len(statuses) == 1 and None not in statuses
        row = {"case": case["id"], "title": case["title"], **{p: cells.get(p, "not planned") for p in platforms},
               "difference": "none" if same else "pending", "note": ""}
        previous = old.get(case["id"])
        if previous and all(previous.get(p) == row[p] for p in platforms) and previous.get("difference") in {"product", "setup"}:
            row.update(difference=previous["difference"], note=previous.get("note", ""))
        out.append(row)
    return ["case", "title", *platforms, "difference", "note"], out


def write(run_dir: Path, root: Path = ROOT) -> tuple[Path, list[dict]]:
    header, data = rows(Path(run_dir), root)
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=header, delimiter="\t", lineterminator="\n")
    writer.writeheader()
    writer.writerows(data)
    path = Path(run_dir) / NAME
    write_text_atomic(path, buffer.getvalue())
    for row in data:
        row["difference"] = "differs" if row["difference"] in {"pending", "product", "setup"} else "none"
    return path, data


def classify(run_dir: Path, case_id: str, difference: str, note: str) -> dict:
    """The superagent's classification of a differing row: product or setup, with a note (brief section 11)."""
    if difference not in {"product", "setup"}:
        raise HarnessError("difference is product or setup")
    path = Path(run_dir) / NAME
    table = _read(path)
    if case_id not in table:
        raise HarnessError(f"{case_id} has no row in {NAME}: python3 qa.py exec compare <run> first")
    if table[case_id]["difference"] == "none":
        raise HarnessError(f"{case_id}: the platforms agree; nothing to classify")
    table[case_id].update(difference=difference, note=note.replace("\t", " ").replace("\n", " "))
    header = list(next(iter(table.values())).keys())
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=header, delimiter="\t", lineterminator="\n")
    writer.writeheader()
    writer.writerows(table.values())
    write_text_atomic(path, buffer.getvalue())
    return table[case_id]
