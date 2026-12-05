"""validate_orders.py: executor orders hold only the template sections and follow "automation first" (gate 21).

Checks the Markdown order and its JSON twin:
- the JSON matches config/exec-order.schema.json; the Markdown has exactly the template sections (rule 54: facts of
  the batch only, no conversation and no summary of it);
- every case is in the accepted plan for the order's platform;
- a `full` case runs as `maestro` unless the order names a reason for the agent; a `partial` case has its prefix
  path, the continuation step and the continuation state (gate 21);
- limits are present (rule 65) and the result path is inside results/;
- a cleanup-only order (no cases) has its session setup and cleanup; Permissions never forbid the account switch.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

if __package__ in (None, ""):  # the post-write hook runs this file directly
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.common import ROOT, read_json
from scripts.jsonschema_lite import validate

MAX_ORDER_CHARS = 40_000


def check(run_dir: Path, order_md: Path, root: Path = ROOT) -> list[str]:
    from scripts import exec_queue, state
    run_dir, order_md = Path(run_dir), Path(order_md)
    problems = []
    twin = order_md.with_suffix(".json")
    if not order_md.is_file() or not twin.is_file():
        return [f"order {order_md.name} needs both the Markdown file and its JSON twin"]
    order = read_json(twin)
    if order.get("executor") == "exec-api":
        return _check_api(run_dir, order, order_md, root)
    problems += [f"json: {e}" for e in validate(order, read_json(Path(root) / "config/exec-order.schema.json"))[:10]]
    if problems:
        return problems
    text = order_md.read_text(encoding="utf-8")
    if len(text) > MAX_ORDER_CHARS:
        problems.append(f"order is {len(text)} characters; split the batch (limit {MAX_ORDER_CHARS})")
    sections = re.findall(r"^## (.+)$", text, re.M)
    if sections != exec_queue.ORDER_SECTIONS:
        problems.append(f"sections must be exactly {exec_queue.ORDER_SECTIONS}, found {sections} (rule 54)")
    if not order["result_path"].startswith("results/") or "/" in order["result_path"][len("results/"):]:
        problems.append("result_path must be a file directly in results/")
    plan = state.load(run_dir, "plan.json", root)
    if plan["status"] != "accepted":
        problems.append("the plan is not accepted (gate 4)")
    planned = {c["id"]: c for c in plan["cases"]}
    for case in order["cases"]:
        source = planned.get(case["id"])
        if source is None:
            problems.append(f"{case['id']} is not in plan.json")
            continue
        if order["platform"] not in source["platforms"]:
            problems.append(f"{case['id']} is not planned for {order['platform']}")
        if order["platform"] == "web" and case["run_as"] not in {"playwright", "tester"}:
            problems.append(f"{case['id']}: a web case runs through Playwright (build step 7)")
        if case["automation"] == "full" and case["run_as"] not in {"maestro", "playwright", "tester"} and not case.get("agent_reason"):
            problems.append(f"{case['id']} has full automation but runs as {case['run_as']} without a reason (gate 21)")
        if case["automation"] == "partial" and case["run_as"] != "tester" and not (case["run_as"] == "agent" and case.get("agent_reason")):
            if not case.get("automation_ref") or not case.get("continuation_step") or not case.get("continuation_state"):
                problems.append(f"{case['id']} is partial without prefix path, continuation step and state (gate 21)")
            elif case["run_as"] not in {"prefix+agent"} and not case.get("agent_reason"):
                problems.append(f"{case['id']} is partial but runs as {case['run_as']} without a reason (gate 21)")
        if case["executor"] == "tester" and order["executor"] != "exec-manual":
            problems.append(f"{case['id']} is the tester's case in an agent order (brief section 8)")
        if case["executor"] == "agent" and order["executor"] == "exec-manual":
            problems.append(f"{case['id']} is an agent case in the tester's batch")
    for key in ("minutes", "tool_calls", "context_threshold_pct", "context_threshold_tokens"):
        if not order["limits"].get(key):
            problems.append(f"limit {key} is missing (rule 65)")
    if order.get("kind") == "charter":
        known = {c["id"] for c in plan.get("charters") or []}
        if not order.get("charter") or order["charter"].get("id") not in known or order["cases"]:
            problems.append("a charter order names one charter of the accepted plan and no cases (qa.py exec charter)")
    if order.get("kind") == "cleanup" and not (order["cleanup"] and order["session_setup"]):
        problems.append("a cleanup-only order has its session setup and cleanup (qa.py exec cleanup)")
    if "logout" in text.split("## Permissions", 1)[-1].split("## Limits", 1)[0]:
        problems.append("the Permissions section allows a sign-out only to switch the test account (rule 14)")
    return problems


def _check_api(run_dir: Path, order: dict, order_md: Path, root: Path) -> list[str]:
    """API executor orders (build step 4): template sections, planned cases, tests inside the run folder, limits."""
    from scripts import exec_queue, state
    problems = []
    sections = re.findall(r"^## (.+)$", order_md.read_text(encoding="utf-8"), re.M)
    if sections != exec_queue.API_ORDER_SECTIONS:
        problems.append(f"sections must be exactly {exec_queue.API_ORDER_SECTIONS}, found {sections} (rule 54)")
    planned = {c["id"] for c in state.load(run_dir, "plan.json", root)["cases"]}
    for case in order.get("cases", []):
        if case.get("id") not in planned:
            problems.append(f"{case.get('id')} is not in plan.json")
        for path in (case.get("tests") or {}).values():
            if not str(path).startswith("automation/api/test_"):
                problems.append(f"{case.get('id')}: test {path} must be automation/api/test_*.py in the run folder")
    if not str(order.get("result_path", "")).startswith("results/exec-api-b"):
        problems.append("result_path must be results/exec-api-b<n>.json")
    for key in ("minutes", "tool_calls", "context_threshold_pct", "context_threshold_tokens"):
        if not (order.get("limits") or {}).get(key):
            problems.append(f"limit {key} is missing (rule 65)")
    return problems


def main(argv: list[str] | None = None) -> int:
    """`validate_orders.py <run>/orders/exec-<...>.md`: the post-write hook's entry (gate 21)."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: validate_orders.py <run>/orders/exec-<name>.md", file=sys.stderr)
        return 2
    order = Path(args[0]).resolve()
    problems = check(order.parent.parent, order, ROOT)
    print("\n".join(problems) or "order OK (gate 21)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
