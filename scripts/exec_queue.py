"""Execution queue (build step 3): batches per platform, executor orders, finalising interrupted batches, run status.

- `plan` builds the queue in run.json from the accepted plan: agent batches by the plan's batch numbers (at most
  `exec.max_cases_per_batch`, brief section 7), then one exec-manual batch per platform for the tester's cases, which
  starts after the last agent batch on that platform (brief section 8).
- `write_order` writes orders/exec-<platform>-b<n>.md and .json: only the facts of the batch, its limits and the
  carry_over of every earlier result of the executor on the platform; never the conversation (rule 54).
  validate_orders.py checks both (gate 21).
- `finalize` completes a result after an interrupted batch: cases without a result become NOT_RUN with a reason.
- `status` is `qa.py status`: a table per platform from run.json and the result files, no model (brief section 8).
Only qa.py state functions write run.json (rule 61).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from scripts import automation_index, devices, execution_ledger, profile as profile_mod
from scripts.common import ROOT, HarnessError, iso, parse_iso, read_json, write_json_atomic, write_text_atomic
from scripts.jsonschema_lite import validate

ORDER_SECTIONS = ["Device", "Batch", "Carry over", "Outputs", "Permissions", "Limits", "Session setup", "Cleanup"]
FINISHED = {"done", "cancelled"}


def _state():
    from scripts import state
    return state


def _plan_and_run(run_dir: Path, root: Path) -> tuple[dict, dict]:
    st = _state()
    run = st.load(run_dir, "run.json", root)
    plan = st.load(run_dir, "plan.json", root)
    if plan["status"] != "accepted":
        raise HarnessError("Execution needs an accepted plan (gate 4)")
    return run, plan


def results_index(run_dir: Path, root: Path = ROOT) -> dict:
    results = _state().load(run_dir, "run-results.json", root)
    return {(s["id"], s["platform"]): s for s in results["scenarios"]}


# --- queue ---------------------------------------------------------------------------------------

def account_of(run: dict, case: dict, platform: str) -> str | None:
    """The test account of a case on a platform: the case's own account (one account across devices) or the run's
    account of the platform (`qa.py state account`)."""
    return case.get("account") or (run.get("accounts") or {}).get(platform)


def _repeat_set(repeat: list[str] | None, platforms: list[str]) -> set[tuple[str, str]]:
    pairs = set()
    for item in repeat or []:
        case_id, _, platform = item.partition(":")
        pairs |= {(case_id, platform)} if platform else {(case_id, p) for p in platforms}
    return pairs


def build_queue(run_dir: Path, root: Path = ROOT, platforms: list[str] | None = None,
                repeat: list[str] | None = None) -> list[dict]:
    """Batches for the cases without a result. Build step 4: the platforms run the same case IDs in shared groups
    (`group`): a group starts when every batch of the earlier groups is finished (brief section 8). A case with a
    `platform_sequence` runs on its platforms one after another, and two platforms never use the same test account in
    one group (rule 39), so such parts move to the next group. `repeat` ("L-x" or "L-x:android") queues cases that
    already have a result again (e.g. to add a state check); the earlier outcome stays in `previous`."""
    run, plan = _plan_and_run(run_dir, root)
    data = profile_mod.load(root)
    size = (data.get("exec") or {}).get("max_cases_per_batch", 10)
    platforms = platforms or run["platforms"]
    again = _repeat_set(repeat, platforms)
    done = {k: v for k, v in results_index(run_dir, root).items() if k not in again or v.get("final")}
    queue = [b for b in run.get("batches", []) if b["status"] not in {"pending", "ordered"}]
    # Only a running batch holds its cases; cases of interrupted or finished batches without a result (returned[],
    # no result file) go back into the queue (brief section 8).
    taken = {(c, b["platform"]) for b in queue if b["status"] == "running" for c in b["cases"]}
    parts: dict[tuple, dict[str, list[dict]]] = {}
    tester: dict[str, list[dict]] = {}
    for case in sorted(plan["cases"], key=lambda c: (c.get("batch") or 99, c["id"])):
        sequence = case.get("platform_sequence")
        for step, platform in enumerate(sequence or [p for p in platforms if p in case["platforms"]]):
            step = step if sequence else 0  # only a sequence puts a later platform into a later group
            if platform not in platforms or platform not in case["platforms"] or (case["id"], platform) in done \
                    or (case["id"], platform) in taken:
                continue
            if case["executor"] == "tester":
                tester.setdefault(platform, []).append(case)
                continue
            parts.setdefault((case.get("batch") or 99, step), {}).setdefault(platform, []).append(case)
    groups: list[dict[str, list[dict]]] = []
    for key in sorted(parts):
        pending = {p: list(cases) for p, cases in parts[key].items()}
        while pending:  # accounts: a platform whose account another platform of the group uses waits for the next group
            group, used = {}, {}
            for platform in [p for p in platforms if p in pending]:
                mine = {account_of(run, c, platform) for c in pending[platform]} - {None}
                if mine & set(used):
                    continue
                group[platform] = pending.pop(platform)
                used.update({a: platform for a in mine})
            groups.append(group)
    first_group = 1 + max([int(str(b.get("group", "g0"))[1:]) for b in queue if b.get("group")] or [0])
    numbers = {p: max([b["number"] for b in queue if b["platform"] == p] or [0]) for p in platforms}
    for offset, group in enumerate(groups):
        for platform, cases in group.items():
            for chunk in (cases[i:i + size] for i in range(0, len(cases), size)):
                numbers[platform] += 1
                queue.append({"id": f"{platform}-b{numbers[platform]}", "platform": platform, "number": numbers[platform],
                              "executor": f"exec-{platform}", "group": f"g{first_group + offset}", "cases": [c["id"] for c in chunk],
                              "status": "pending", "order": None, "result": None, "started_at": None, "finished_at": None,
                              "attempts": 0})
    for platform, cases in tester.items():
        numbers[platform] += 1
        queue.append({"id": f"{platform}-b{numbers[platform]}", "platform": platform, "number": numbers[platform],
                      "executor": "exec-manual", "cases": [c["id"] for c in cases][:size], "status": "pending", "order": None,
                      "result": None, "started_at": None, "finished_at": None, "attempts": 0})
    _state().set_batches(run_dir, queue, root)
    return queue


def _group_rank(name: str | None) -> int:
    return int(str(name)[1:]) if name else 0


def next_batch(run: dict, platform: str | None = None) -> dict | None:
    for batch in run.get("batches", []):
        if batch["status"] in {"pending", "ordered"} and (platform is None or batch["platform"] == platform):
            if batch["executor"] == "exec-manual" and any(
                    b["platform"] == batch["platform"] and b["executor"] != "exec-manual" and b["status"] not in FINISHED | {"interrupted", "failed"}
                    for b in run["batches"]):
                continue  # the tester's batch starts after the last agent batch on the platform (brief section 8)
            if batch.get("group") and any(
                    _group_rank(b.get("group")) < _group_rank(batch["group"]) and b["status"] not in FINISHED | {"interrupted", "failed"}
                    for b in run["batches"] if b.get("group")):
                continue  # shared groups: the next group starts together, after the whole previous one
            return batch
    return None


def next_group(run: dict) -> list[dict]:
    """The batches the superagent orders together: every startable batch of the first open group."""
    first = next_batch(run)
    if first is None or not first.get("group"):
        return [first] if first else []
    return [b for b in run["batches"] if b.get("group") == first["group"] and b["status"] in {"pending", "ordered"}]


# --- orders --------------------------------------------------------------------------------------

def _limits(run: dict, data: dict, batch: dict, cases: list[dict]) -> dict:
    agent_batches = max(1, sum(1 for b in run.get("batches", []) if b["executor"] != "exec-manual"))
    budget = run["budget"]["limits"]
    estimate = sum(c.get("estimate_minutes") or 0 for c in cases)
    limits = {
        "minutes": max(10.0, round((budget.get("minutes") or 60) / agent_batches, 1), round(estimate * 1.5, 1)),
        "tool_calls": 30 + 40 * len(cases),
        "cost_usd": round(max(0.5, (budget.get("cost_usd") or 0) / agent_batches), 2),
        "context_threshold_pct": float(data.get("context_threshold_pct", 60)),
        "context_threshold_tokens": int(data.get("context_threshold_tokens", 150000)),
    }
    for key, value in (data.get("batch_limits") or {}).items():
        limits[key] = value
    return limits


def _critical(case: dict, data: dict) -> bool:
    areas = {a.lower() for p in data.get("critical_paths", []) for a in p.get("areas", [])}
    return case["priority"] == "P0" or (case.get("suite") or "").lower() in areas


def _run_as(case: dict, entry: dict | None) -> str:
    if case["executor"] == "tester":
        return "tester"
    if entry and entry["status"] == "full":
        return "maestro"
    if entry and entry["status"] == "partial":
        return "prefix+agent"
    return "agent"


def result_name(batch: dict) -> str:
    return f"results/{'exec-manual-' + batch['platform'] if batch['executor'] == 'exec-manual' else batch['executor']}-b{batch['number']}.json"


def previous_result(run: dict, batch: dict) -> dict | None:
    earlier = [b for b in run.get("batches", []) if b["platform"] == batch["platform"] and b["executor"] == batch["executor"]
               and b["number"] < batch["number"] and b.get("result")]
    return earlier[-1] if earlier else None


def earlier_carry_over(run_dir: Path, run: dict, batch: dict) -> list[str]:
    """carry_over of every earlier batch of the platform and executor, oldest first, each item once: a tip from an early
    batch reaches every later order (first demo: a batch 6 tip was gone by batch 9 when only the previous result counted)."""
    earlier = sorted((b for b in run.get("batches", []) if b["platform"] == batch["platform"]
                      and b["executor"] == batch["executor"] and b["number"] < batch["number"] and b.get("result")),
                     key=lambda b: b["number"])
    items: list[str] = []
    for previous in earlier:
        path = Path(run_dir) / previous["result"]
        if path.is_file():
            items += [item for item in read_json(path).get("carry_over", []) if item not in items]
    return items


def write_order(run_dir: Path, batch_id: str, root: Path = ROOT, carry: list[str] | None = None, notes: list[str] | None = None) -> dict:
    from scripts import proxy_ctl
    run_dir = Path(run_dir)
    run, plan = _plan_and_run(run_dir, root)
    data = profile_mod.load(root)
    batch = next((b for b in run.get("batches", []) if b["id"] == batch_id), None)
    if batch is None:
        raise HarnessError(f"Batch {batch_id} is not in the queue: python3 qa.py exec plan <run>")
    if batch["status"] in FINISHED | {"running"}:
        raise HarnessError(f"Batch {batch_id} is {batch['status']}")
    cases_by_id = {c["id"]: c for c in plan["cases"]}
    session = devices.load_session(run_dir, batch["platform"], root)
    differences = {d["id"]: d for d in automation_index.plan_differences(root, plan)}
    sim = session.get("simulator") or {}
    sim_ready = bool(sim.get("build") and sim.get("build_source"))  # the harness build of the commit under test (rule 12)
    cases = []
    for case_id in batch["cases"]:
        case = cases_by_id[case_id]
        if case_id in differences and batch["executor"] != "exec-manual":
            diff = differences[case_id]
            raise HarnessError(f"{case_id}: plan says automation {diff['plan']}, the index says {diff['index']}; the tester "
                               "re-accepts the plan first (python3 qa.py state reopen-plan, gate 4)")
        entry = automation_index.lookup(root, case_id)
        target, agent_reason = "phone", None
        if entry and batch["executor"] != "exec-manual" and batch["platform"] not in entry.get("platforms", []):
            agent_reason = f"the flow is not validated on {batch['platform']} (index platforms: {', '.join(entry['platforms'])})"
            entry = None
        elif entry and batch["platform"] == "ios" and batch["executor"] != "exec-manual":
            if sim_ready:
                target = "simulator"  # Maestro runs on the simulator only; the iOS executor finishes partial cases there
            else:
                agent_reason = ("Maestro does not drive a physical iPhone and the simulator has no harness build of the commit "
                                "under test (rules 12, brief section 8); the agent runs the case on the iPhone")
                entry = None
        cases.append({
            "id": case_id, "title": case["title"], "priority": case["priority"], "automation": case["automation"],
            "automation_ref": entry["path"] if entry else case.get("automation_ref"), "prefix": entry["prefix"] if entry else [],
            "continuation_step": (entry or {}).get("continuation_step") or case.get("continuation_step"),
            "continuation_state": (entry or {}).get("continuation_state"), "agent_reason": agent_reason,
            "run_as": _run_as(case, entry), "executor": case["executor"], "setup": case.get("setup"),
            "preconditions": case.get("preconditions"), "data": case.get("data"), "steps": case["steps"],
            "expected": case["expected"], "assertion_scope": case["assertion_scope"], "state_check": case.get("state_check"),
            "basis": case["basis"], "critical": _critical(case, data), "steps_hash": execution_ledger.steps_hash(case),
            "estimate_minutes": case.get("estimate_minutes"), "target": target,
            "account": account_of(run, case, batch["platform"])})
    previous = previous_result(run, batch)
    carry_over = earlier_carry_over(run_dir, run, batch)
    carry_over += [item for item in (carry or []) if item not in carry_over]
    same = [b for b in run["batches"] if b["platform"] == batch["platform"] and b["executor"] == batch["executor"]]
    agent_batches = [b for b in run["batches"] if b["platform"] == batch["platform"] and b["executor"] != "exec-manual"]
    proxy = session["proxy"]
    accounts = sorted({c["account"] for c in cases if c["account"]})
    if batch["executor"] != "exec-manual":
        for alias in accounts:  # one account, one executor at a time (rule 39); released when the result merges
            _state().lock_resource(run_dir, f"account:{alias}", "account", batch["executor"], root)
    order = {
        "schema_version": 1, "run_id": run["run_id"], "batch_id": batch_id, "batch": batch["number"],
        "executor": batch["executor"], "platform": batch["platform"],
        "device_session": f"device-session-{batch['platform']}.json", "result_path": result_name(batch),
        "agent_device_session": devices.agent_device_session(run["run_id"], batch["platform"]) if batch["executor"] != "exec-manual" else None,
        "app_id": session["build"]["app_id"],
        "build": f"{session['build'].get('version_name')} ({session['build'].get('version_code')})",
        "cases": cases, "limits": _limits(run, data, batch, cases), "carry_over": carry_over,
        "session_setup": batch["executor"] != "exec-manual" and not any(
            b["status"] == "done" for b in same if b["number"] < batch["number"]),
        "cleanup": batch["executor"] != "exec-manual" and bool(agent_batches) and agent_batches[-1]["id"] == batch_id,
        "proxy": {"method": proxy["method"], "target": proxy.get("target"),
                  "instructions": proxy_ctl.instructions(data, batch["platform"], proxy.get("target"), proxy["method"])
                  if proxy_ctl.executor_confirms(batch["platform"], proxy["method"]) else None},
        "accounts": accounts, "notes": list(notes or []),
        "simulator": {"ref": sim["ref"], "name": sim["name"], "agent_device_session": sim["agent_device_session"],
                      "build": f"{sim['build'].get('version_name')} ({sim['build'].get('version_code')})"} if sim_ready else None,
        "previous_result": previous["result"] if previous else None,
        "run_path": _run_path(run_dir, root),
    }
    stem = f"orders/{Path(order['result_path']).stem}"
    write_json_atomic(run_dir / f"{stem}.json", order)
    write_text_atomic(run_dir / f"{stem}.md", render_order(order))
    from scripts import validate_orders
    problems = validate_orders.check(run_dir, run_dir / f"{stem}.md", root)
    if problems:
        raise HarnessError("Order failed validation (gate 21):\n  " + "\n  ".join(problems))
    _state().update_batch(run_dir, batch_id, {"status": "ordered", "order": f"{stem}.md", "result": order["result_path"],
                                              "limits": order["limits"]}, root)
    return order


def _run_path(run_dir: Path, root: Path) -> str:
    run_dir, root = Path(run_dir).resolve(), Path(root).resolve()
    return run_dir.relative_to(root).as_posix() if run_dir.is_relative_to(root) else str(run_dir)


def render_order(order: dict) -> str:
    run = order.get("run_path") or "<run>"
    lines = [f"# Order {order['batch_id']} ({order['executor']})", "",
             "Your procedure: read `.claude/skills/qa-exec-mobile/SKILL.md` first (and its references when the topic comes up), "
             "then execute this batch. The JSON twin of this file has the same facts for scripts.", "",
             "## Device", "",
             f"- Run folder: `{run}` (write `<run>` in commands as this path; files below are relative to it).",
             f"- Platform: {order['platform']}; device session: `{order['device_session']}` (device, build, proxy, settings).",
             f"- Application: `{order['app_id']}`, build {order['build']}.",
             f"- agent-device session: `{order['agent_device_session']}`" if order["agent_device_session"] else "- Device evidence: python3 qa.py manual (tester).",
             *([f"- Simulator: {order['simulator']['name']} with the harness build {order['simulator']['build']}; agent-device "
                f"session `{order['simulator']['agent_device_session']}`; evidence and conditions with `--target simulator`."]
               if order.get("simulator") else []),
             *([f"- Test accounts: {', '.join(order['accounts'])} (identifier: python3 qa.py device account; another account signed in: switch it before the first case, skill step 2)."]
               if order.get("accounts") else []),
             "", "## Batch", ""]
    lines += [f"- Note from the superagent: {note}" for note in order.get("notes") or []] + ([""] if order.get("notes") else [])
    for case in order["cases"]:
        lines += [f"### {case['id']}: {case['title']}", "",
                  f"- Priority {case['priority']}{' (critical path)' if case['critical'] else ''}; run as **{case['run_as']}**"
                  + (" on the **simulator**" if case.get("target") == "simulator" else "")
                  + (f" (agent because {case['agent_reason']})" if case.get("agent_reason") else "")
                  + (f"; account {case['account']}" if case.get("account") else "")
                  + (f"; flow `{case['automation_ref']}`" if case["automation_ref"] else "")
                  + (f"; continue from step {case['continuation_step']} when the screen shows: {case['continuation_state']}"
                     if case["run_as"] == "prefix+agent" else ""),
                  f"- Basis: {case['basis']}; assertion scope: {case['assertion_scope']}"
                  + (f"; state check: {case['state_check']}" if case.get("state_check") else "")]
        if case["assertion_scope"] == "ui+state":
            lines.append(f"- State check (rule 59): right after the UI step run `python3 qa.py api check {run} --case {case['id']} "
                         f"--platform {order['platform']} --ui-step-at <the case's start time>` and add its JUnit and record to "
                         "the evidence; a failed check is the case's FAIL, a BLOCKED check leaves the PASS covering the UI only.")
        for label, key in (("Setup", "setup"), ("Preconditions", "preconditions"), ("Data", "data")):
            if case.get(key):
                lines.append(f"- {label}: {case[key]}")
        lines += ["- Steps:"] + [f"  {n}. {step}" for n, step in enumerate(case["steps"], 1)]
        lines += [f"- Expected: {case['expected']}", ""]
    lines += ["## Carry over", ""] + ([f"- {item}" for item in order["carry_over"]] or ["- None."]) + [""]
    lines += ["## Outputs", "",
              f"- Result: `{order['result_path']}` (config/exec-result.schema.json), written after every case and at the end.",
              "- Evidence: `screenshots/`, `a11y/`, `recordings/` named `<case>-<run_id>-<label>`; artifacts through "
              "`python3 qa.py collect`.", ""]
    lines += ["## Permissions", "",
              "- Only the reserved device of this order; agent-device and `python3 qa.py` commands; no other device, no Jira, "
              "testomat.io or Postman, no app reset, logout or reinstall (rule 14).", ""]
    limits = order["limits"]
    lines += ["## Limits", "",
              f"- {limits['minutes']} minutes, {limits['tool_calls']} tool calls, USD {limits['cost_usd']}, context "
              f"{limits['context_threshold_pct']:.0f}% or {limits['context_threshold_tokens']} tokens (rule 65).", ""]
    proxy = order.get("proxy") or {}
    setup = ["- Not this batch."] if not order["session_setup"] else [
        "- Keep the screen awake: `python3 qa.py device stay-awake <run> --platform " + order["platform"] + " --on`.",
        f"- Proxy ({proxy.get('method')}): " + (proxy.get("instructions") or "set by the superagent before the batch; check it with "
                                                 "python3 qa.py device network <run>."),
        "- Baseline boot (gate 3): `python3 qa.py device boot-check <run> --platform " + order["platform"] + "`, then confirm "
        "the start or login screen in the accessibility tree."]
    lines += ["## Session setup", ""] + setup + [""]
    cleanup = ["- Not this batch: leave the app open on a neutral screen."] if not order["cleanup"] else [
        "- Restore every setting you changed (account preferences, debug menu, proxy) and confirm it "
        "(python3 qa.py device note ... --restored, python3 qa.py device proxy-confirm ... --restored).",
        "- `python3 qa.py device stay-awake <run> --platform " + order["platform"] + " --off`; close the agent-device session."]
    lines += ["## Cleanup", ""] + cleanup + [""]
    return "\n".join(lines).replace("<run> --platform", f"{run} --platform")


# --- API executor orders (build step 4) ---------------------------------------------------------------

API_ORDER_SECTIONS = ["Environment", "Batch", "Accounts", "Outputs", "Permissions", "Limits"]
API_SETUP = re.compile(r"\bAPI\b")


def api_work(case: dict) -> list[str]:
    """What the API executor prepares for a case: the state check (rule 59), API setup (rule 49), a pure API case."""
    kinds = []
    if case["assertion_scope"] == "ui+state":
        kinds.append("state")
    if API_SETUP.search(case.get("setup") or ""):
        kinds.append("setup")
    if "api" in case["platforms"]:
        kinds.append("api")
    return kinds


def write_api_order(run_dir: Path, root: Path = ROOT, case_ids: list[str] | None = None) -> dict:
    """orders/exec-api-b<n>.md and .json for the background API executor: the tests to write before the front batches
    (state checks, API setup, account restore) and the pure API cases. Only facts of the batch (rule 54)."""
    from scripts import api_run
    run_dir = Path(run_dir)
    run, plan = _plan_and_run(run_dir, root)
    data = profile_mod.load(root)
    if not profile_mod.module_enabled(data, "api"):
        raise HarnessError("The api module is off: state checks stay UI only (rule 59) until it is enabled")
    environment = run.get("environment") or data.get("default_environment")
    api = data.get("api") or {}
    wanted = set(case_ids or [])
    cases, accounts = [], set()
    for case in plan["cases"]:
        kinds = api_work(case)
        if not kinds or (wanted and case["id"] not in wanted):
            continue
        front = [p for p in run["platforms"] if p in case["platforms"] and p != "api"]
        per_platform = {p: account_of(run, case, p) for p in front}
        accounts |= {a for a in per_platform.values() if a}
        cases.append({"id": case["id"], "title": case["title"], "kinds": kinds, "platforms": front, "accounts": per_platform,
                      "setup": case.get("setup"), "state_check": case.get("state_check"), "expected": case["expected"],
                      "basis": case["basis"], "steps": case["steps"],
                      "tests": {k: api_run.test_path(run_dir, case["id"], k).relative_to(run_dir).as_posix() for k in kinds}})
    if not cases:
        raise HarnessError("No case of the plan needs the API executor (no ui+state, API setup or api platform)")
    number = 1 + sum(1 for b in run.get("batches", []) if b["executor"] == "exec-api")
    batch_id = f"api-b{number}"
    result_path = f"results/exec-api-b{number}.json"
    order = {"schema_version": 1, "run_id": run["run_id"], "batch_id": batch_id, "batch": number, "executor": "exec-api",
             "platform": "api", "environment": environment, "base_url": (api.get("base_urls") or {}).get(environment),
             "static_headers": sorted((api.get("headers") or {}).keys()),
             "platform_headers": {p: sorted(h.keys()) for p, h in (api.get("platform_headers") or {}).items()},
             "openapi": api.get("openapi"), "writes": api_run.consented_writes(run), "cases": cases,
             "restore": {a: api_run.test_path(run_dir, None, "restore", a).relative_to(run_dir).as_posix() for a in sorted(accounts)},
             "result_path": result_path, "run_path": _run_path(run_dir, root),
             "limits": {"minutes": 30, "tool_calls": 40 + 25 * len(cases), "cost_usd": 3.0,
                        "context_threshold_pct": float(data.get("context_threshold_pct", 60)),
                        "context_threshold_tokens": int(data.get("context_threshold_tokens", 150000))}}
    stem = f"orders/exec-api-b{number}"
    write_json_atomic(run_dir / f"{stem}.json", order)
    write_text_atomic(run_dir / f"{stem}.md", render_api_order(order))
    from scripts import validate_orders
    problems = validate_orders.check(run_dir, run_dir / f"{stem}.md", root)
    if problems:
        raise HarnessError("API order failed validation:\n  " + "\n  ".join(problems))
    batches = list(run.get("batches", [])) + [{"id": batch_id, "platform": "api", "number": number, "executor": "exec-api",
                                               "cases": [c["id"] for c in cases], "status": "ordered", "order": f"{stem}.md",
                                               "result": result_path, "started_at": None, "finished_at": None, "attempts": 0}]
    _state().set_batches(run_dir, batches, root)
    return order


def render_api_order(order: dict) -> str:
    run = order.get("run_path") or "<run>"
    lines = [f"# Order {order['batch_id']} (exec-api)", "",
             "Your procedure: read `.claude/skills/qa-exec-api/SKILL.md` first, then prepare this batch. The JSON twin has "
             "the same facts for scripts.", "", "## Environment", "",
             f"- Run folder: `{run}`; environment {order['environment']}; base URL {order['base_url']} (from the profile).",
             f"- Static headers sent by the wrapper: {', '.join(order['static_headers']) or 'none'}; per platform: "
             + ("; ".join(f"{p}: {', '.join(h)}" for p, h in order["platform_headers"].items()) or "none") + ".",
             f"- OpenAPI: `{order['openapi']}`." if order.get("openapi") else "- OpenAPI: none in the profile; use the Postman "
             "collection in `postman/` and the captured traffic for request shapes.",
             "- The session token is borrowed from the app's traffic by `python3 qa.py api ...`; tests never read it.", "",
             "## Batch", ""]
    for case in order["cases"]:
        lines += [f"### {case['id']}: {case['title']}", "",
                  f"- Prepare: {', '.join(case['kinds'])}; platforms {', '.join(case['platforms'])}; accounts "
                  + ", ".join(f"{p}: {a or 'run account'}" for p, a in case["accounts"].items()),
                  f"- Basis: {case['basis']}"]
        if case.get("state_check"):
            lines.append(f"- State check: {case['state_check']}")
        if "setup" in case["kinds"]:
            lines.append(f"- Setup: {case['setup']}")
        lines += [f"- Expected (UI): {case['expected']}",
                  "- Tests: " + ", ".join(f"{k} `{p}`" for k, p in case["tests"].items()), ""]
    lines += ["## Accounts", ""] + ([f"- {alias}: restore test `{path}` (the account's state before the run's first write)"
                                    for alias, path in order["restore"].items()] or ["- None."]) + [""]
    lines += ["## Outputs", "", f"- Result: `{order['result_path']}` (config/exec-result.schema.json, `prepared[]` for every test).",
              "- Tests in `automation/api/` of the run folder; sanitized bodies in `payloads/real/`; no file outside the run folder.", ""]
    writes = ", ".join(order["writes"]) or "none: GET only"
    lines += ["## Permissions", "", f"- Write methods the tester consented to in this run: {writes}. Everything else is GET only "
              "(rule 8: never production). No device, no Jira, testomat.io or Postman, no keychain.", ""]
    limits = order["limits"]
    lines += ["## Limits", "", f"- {limits['minutes']} minutes, {limits['tool_calls']} tool calls, USD {limits['cost_usd']}, context "
              f"{limits['context_threshold_pct']:.0f}% or {limits['context_threshold_tokens']} tokens (rule 65).", ""]
    return "\n".join(lines)


# --- interrupted batches ---------------------------------------------------------------------------

def finalize(run_dir: Path, batch_id: str, subtype: str, reason: str, root: Path = ROOT) -> dict:
    """Complete the result of an interrupted batch: every case without a result becomes NOT_RUN (rule 65)."""
    run_dir = Path(run_dir)
    run = _state().load(run_dir, "run.json", root)
    batch = next((b for b in run.get("batches", []) if b["id"] == batch_id), None)
    if batch is None or not batch.get("order"):
        raise HarnessError(f"Batch {batch_id} has no order")
    order = read_json(run_dir / batch["order"].replace(".md", ".json"))
    path = run_dir / order["result_path"]
    if path.is_file():
        result = read_json(path)
    else:
        session = devices.load_session(run_dir, order["platform"], root)
        result = {"schema_version": 1, "run_id": run["run_id"], "batch": order["batch"], "executor": order["executor"],
                  "platform": order["platform"], "device": {"name": session["device"]["model"], "os_version": session["device"]["os_version"],
                                                           "build": order["build"]},
                  "cases": [], "returned": [], "carry_over": [], "usage": {}}
    covered = {c["id"] for c in result["cases"]} | {r["id"] for r in result["returned"]}
    now = iso()
    for case in order["cases"]:
        if case["id"] not in covered:
            result["cases"].append({"id": case["id"], "status": "NOT_RUN", "subtype": subtype, "reason": reason,
                                    "executed_by": "tester" if case["executor"] == "tester" else "agent",
                                    "attempts": [{"start": now, "end": now, "status": "NOT_RUN"}], "evidence": []})
    errors = validate(result, read_json(Path(root) / "config/exec-result.schema.json"))
    if errors:
        raise HarnessError("finalised result is invalid: " + "; ".join(errors[:5]))
    write_json_atomic(path, result)
    return result


# --- status (qa.py status) and gate 18 -----------------------------------------------------------

def status(run_dir: Path, root: Path = ROOT) -> dict:
    st = _state()
    run = st.load(run_dir, "run.json", root)
    plan = st.load(run_dir, "plan.json", root)
    results = st.load(run_dir, "run-results.json", root)
    per = {}
    for platform in run["platforms"]:
        planned = [c for c in plan["cases"] if platform in c["platforms"]]
        scen = {s["id"]: s for s in results["scenarios"] if s["platform"] == platform}
        counts = {k: 0 for k in ("PASS", "FAIL", "BLOCKED", "INCONCLUSIVE", "NOT_RUN", "NOT_APPLICABLE")}
        blocked = []
        minutes = 0.0
        for s in scen.values():
            counts[s["status"]] += 1
            if s["status"] == "BLOCKED":
                blocked.append(f"{s['id']}: {s.get('reason', '')}")
            timing = s.get("timing") or {}
            minutes += float(timing.get("minutes") or 0)
        batches = [b for b in run.get("batches", []) if b["platform"] == platform]
        per[platform] = {"planned": len(planned), "remaining": len([c for c in planned if c["id"] not in scen]), "counts": counts,
                         "blocked": blocked, "estimate_minutes": round(sum(c.get("estimate_minutes") or 0 for c in planned
                                                                           if c["id"] not in scen or scen[c["id"]]["status"] != "NOT_RUN"), 1),
                         "actual_minutes": round(minutes, 1),
                         "batches": [f"{b['id']} {b['executor']} {b['status']}" for b in batches]}
    return {"run_id": run["run_id"], "issue": run["issue"], "status": run["status"], "platforms": per}


def render_status(report: dict) -> str:
    lines = [f"Run {report['run_id']} ({report['issue']}, {report['status']})",
             "| Platform | Planned | PASS | FAIL | BLOCKED | INCONCL. | NOT_RUN | N/A | Remaining | Time (actual/estimate min) |",
             "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for name, p in report["platforms"].items():
        c = p["counts"]
        lines.append(f"| {name} | {p['planned']} | {c['PASS']} | {c['FAIL']} | {c['BLOCKED']} | {c['INCONCLUSIVE']} | {c['NOT_RUN']} | "
                     f"{c['NOT_APPLICABLE']} | {p['remaining']} | {p['actual_minutes']}/{p['estimate_minutes']} |")
    for name, p in report["platforms"].items():
        if p["blocked"]:
            lines.append(f"Blocked on {name}: " + "; ".join(p["blocked"]))
        if p["batches"]:
            lines.append(f"Batches on {name}: " + ", ".join(p["batches"]))
    return "\n".join(lines)


def quick_stop(run_dir: Path, batch_id: str, root: Path = ROOT) -> list[str]:
    """Gate 18: a FAIL on a critical path (or any P0) in the merged batch stops further batches until the tester decides."""
    run_dir = Path(run_dir)
    run = _state().load(run_dir, "run.json", root)
    batch = next((b for b in run.get("batches", []) if b["id"] == batch_id), None)
    if batch is None or not batch.get("order"):
        return []
    order = read_json(run_dir / batch["order"].replace(".md", ".json"))
    critical = {c["id"]: c for c in order["cases"] if c["critical"]}
    index = results_index(run_dir, root)
    return [f"{case_id} ({critical[case_id]['priority']}): {index[(case_id, batch['platform'])].get('observed') or 'FAIL'}"
            for case_id in critical if index.get((case_id, batch["platform"]), {}).get("status") == "FAIL"]


def minutes_between(start: str, end: str) -> float:
    return max(0.0, (parse_iso(end) - parse_iso(start)).total_seconds() / 60)


def order_json(run_dir: Path, order_md: str) -> dict:
    return json.loads((Path(run_dir) / order_md.replace(".md", ".json")).read_text(encoding="utf-8"))
