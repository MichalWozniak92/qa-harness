"""Fit a plan into the tester's time box and the scenario limit by cutting cases by risk (rule 56).

Execution order: critical-path cases first, then P0, then risk weight (high > medium > low), then P1, then P2,
then the shorter estimate, then the case ID. Cases are kept in that order while both limits hold; the first case
that does not fit and every case after it are cut, so a lower-risk case is never kept in place of a higher-risk
cut case. P0 and critical-path cases are never cut silently: when they alone exceed a limit, all of them stay,
the result says fits: false and order_rationale explains why. Every cut case keeps its remaining risk (area, AC,
weight) for the "Open risks" section.

Case fields: id, title, priority (P0/P1/P2), estimate_minutes, and optionally area (default: suite), ac
(default: basis), critical_path (bool) and risk_weight (high/medium/low; default from the priority: P0 high,
P1 medium, P2 low). Without limits nothing is cut and the result reports the total count and estimate.

Usage: python3 scripts/test_design/timebox.py --plan plan.json|cases.json [--time-box N] [--limit N]
"""
from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.common import HarnessError, read_json  # noqa: E402

PRIORITIES = ("P0", "P1", "P2")
WEIGHTS = ("high", "medium", "low")
DEFAULT_WEIGHT = {"P0": "high", "P1": "medium", "P2": "low"}
ORDER_TEXT = ("Order: critical path first, then P0, then risk weight (high > medium > low), then P1, then P2, "
              "then the shorter estimate, then the case ID.")


def _number(value) -> int | float:
    return int(value) if value == value.to_integral_value() else float(value)


def _positive(value, what: str, whole: bool = False):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0 or (whole and not isinstance(value, int)):
        raise HarnessError(f"{what} must be a positive {'whole ' if whole else ''}number")
    return value


def _prepare(cases: list, need_estimates: bool) -> list[dict]:
    if not isinstance(cases, list):
        raise HarnessError("cases must be a list")
    prepared, seen = [], set()
    for number, case in enumerate(cases, 1):
        if not isinstance(case, dict):
            raise HarnessError(f"Case {number} must be an object")
        case_id = case.get("id")
        if not isinstance(case_id, str) or not case_id:
            raise HarnessError(f"Case {number} needs an 'id'")
        if case_id in seen:
            raise HarnessError(f"Case {case_id} is listed twice")
        seen.add(case_id)
        if not isinstance(case.get("title"), str) or not case["title"]:
            raise HarnessError(f"Case {case_id} needs a 'title'")
        priority = case.get("priority")
        if priority not in PRIORITIES:
            raise HarnessError(f"Case {case_id}: priority must be one of {', '.join(PRIORITIES)}")
        weight = case.get("risk_weight") or DEFAULT_WEIGHT[priority]
        if weight not in WEIGHTS:
            raise HarnessError(f"Case {case_id}: risk_weight must be one of {', '.join(WEIGHTS)}")
        estimate = case.get("estimate_minutes")
        if estimate is None:
            if need_estimates:
                raise HarnessError(f"Case {case_id} has no estimate_minutes; a time box needs an estimate for every case")
        elif isinstance(estimate, bool) or not isinstance(estimate, (int, float)) or estimate < 0:
            raise HarnessError(f"Case {case_id}: estimate_minutes must be a number of minutes (0 or more)")
        prepared.append({"case": case, "id": case_id, "priority": priority, "weight": weight,
                         "critical": case.get("critical_path") is True,
                         "estimate": Decimal(repr(estimate)) if estimate is not None else Decimal(0),
                         "estimated": estimate is not None})
    return prepared


def _sort_key(item: dict):
    return (not item["critical"], item["priority"] != "P0", WEIGHTS.index(item["weight"]),
            PRIORITIES.index(item["priority"]), item["estimate"], item["id"])


def _protected(item: dict) -> bool:
    return item["critical"] or item["priority"] == "P0"


def _cut_entry(item: dict) -> dict:
    case = item["case"]
    area = case.get("area") or case.get("suite") or "unspecified area"
    ac = case.get("ac") or case.get("basis") or ""
    risk = f"Not tested: {case['title']}; remaining risk in {area}" + (f" ({ac})" if ac else "")
    return {"id": item["id"], "title": case["title"], "area": area, "ac": ac, "weight": item["weight"], "risk": risk}


def _describe(item: dict) -> str:
    reasons = (["critical path"] if item["critical"] else []) + [item["priority"], f"{item['weight']} risk"]
    estimate = f"{_number(item['estimate'])} min" if item["estimated"] else "no estimate"
    return f"{item['id']} ({', '.join(reasons)}, {estimate})"


def fit(cases: list[dict], time_box_minutes: int | float | None = None, scenario_limit: int | None = None) -> dict:
    """Keep cases in risk order within both limits; cut the rest with their remaining risk."""
    time_box = _positive(time_box_minutes, "time_box_minutes")
    limit = _positive(scenario_limit, "scenario_limit", whole=True)
    ordered = sorted(_prepare(cases, need_estimates=time_box is not None), key=_sort_key)
    protected = [item for item in ordered if _protected(item)]
    protected_minutes = sum((item["estimate"] for item in protected), Decimal(0))
    rationale = [ORDER_TEXT]
    if time_box is None and limit is None:
        rationale.append("No time box or scenario limit: nothing is cut.")
    else:
        limits = ([f"time box {time_box} min"] if time_box is not None else []) + \
                 ([f"scenario limit {limit} cases"] if limit is not None else [])
        rationale.append(f"Limits: {', '.join(limits)}.")
    over = []
    if time_box is not None and protected_minutes > Decimal(repr(time_box)):
        over.append(f"need {_number(protected_minutes)} min, over the time box of {time_box} min")
    if limit is not None and len(protected) > limit:
        over.append(f"are {len(protected)} cases, over the scenario limit of {limit}")
    if over:
        rationale.append(f"P0 and critical-path cases alone {' and '.join(over)}; they are never cut silently, so all "
                         "of them are kept and the plan does not fit. Ask the tester to extend the time box or the "
                         "limit, or to accept the risk of each P0 case explicitly.")
    kept, cut, minutes = list(protected), [], protected_minutes
    stop_reason = None
    for item in ordered:
        if _protected(item):
            continue
        if stop_reason is None:
            if limit is not None and len(kept) + 1 > limit:
                stop_reason = f"the scenario limit of {limit} cases is reached"
            elif time_box is not None and minutes + item["estimate"] > Decimal(repr(time_box)):
                stop_reason = (f"{item['id']} ({_number(item['estimate'])} min) would bring the total to "
                               f"{_number(minutes + item['estimate'])} min, over the time box of {time_box} min")
        if stop_reason is None:
            kept.append(item)
            minutes += item["estimate"]
        else:
            cut.append(item)
    cut_minutes = sum((item["estimate"] for item in cut), Decimal(0))
    if cut:
        rationale.append(f"Cut {len(cut)} case(s), {_number(cut_minutes)} min, from {cut[0]['id']} on: {stop_reason}. "
                         "Lower-risk cases are not kept in place of a higher-risk cut case.")
    kept_ids = {item["id"] for item in kept}
    rationale += [f"{position}. {_describe(item)}: {'kept' if item['id'] in kept_ids else 'cut'}"
                  for position, item in enumerate(ordered, 1)]
    return {"kept": [dict(item["case"]) for item in kept], "cut": [_cut_entry(item) for item in cut],
            "kept_minutes": _number(minutes), "cut_minutes": _number(cut_minutes), "fits": not over,
            "total_cases": len(ordered), "total_minutes": _number(minutes + cut_minutes),
            "time_box_minutes": time_box, "scenario_limit": limit,
            "unestimated": [item["id"] for item in ordered if not item["estimated"]],
            "order_rationale": rationale}


def _load(path: Path):
    if not Path(path).is_file():
        raise HarnessError(f"{path}: file not found")
    return read_json(path)


def fit_document(document, time_box_minutes=None, scenario_limit=None) -> dict:
    """Accept a plan.json (with "cases"; its time_box_minutes and scenario_limit are defaults) or a list of cases."""
    if isinstance(document, list):
        return fit(document, time_box_minutes, scenario_limit)
    if not isinstance(document, dict) or not isinstance(document.get("cases"), list):
        raise HarnessError("Expected a plan with a 'cases' list or a list of cases")
    time_box = time_box_minutes if time_box_minutes is not None else document.get("time_box_minutes")
    limit = scenario_limit if scenario_limit is not None else document.get("scenario_limit")
    return fit(document["cases"], time_box, limit)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--plan", required=True, type=Path, help="plan.json or a JSON list of cases")
    parser.add_argument("--time-box", type=int, help="Time box in minutes (default: the plan's time_box_minutes)")
    parser.add_argument("--limit", type=int, help="Scenario limit (default: the plan's scenario_limit)")
    args = parser.parse_args(argv)
    try:
        result = fit_document(_load(args.plan), args.time_box, args.limit)
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
