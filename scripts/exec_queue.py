"""Execution queue (build step 3): batches per platform, executor orders, finalising interrupted batches, run status.

- `plan` builds the queue in run.json from the accepted plan: agent batches by the plan's batch numbers (at most
  `exec.max_cases_per_batch`, brief section 7), then one exec-manual batch per platform for the tester's cases, which
  starts after the last agent batch on that platform (brief section 8).
- `write_order` writes orders/exec-<platform>-b<n>.md and .json: only the facts of the batch, its limits and the
  carry_over of every earlier result of the executor on the platform; never the conversation (rule 54).
  validate_orders.py checks both (gate 21).
- `queue_cleanup` adds a cleanup-only batch (no cases) for a platform whose last cleanup did not finish; its order is
  built from the run's records: unrestored device settings, account switches and API restores still owed.
- `finalize` completes a result after an interrupted batch: cases without a result become NOT_RUN with a reason; a
  cleanup batch gets leftovers instead.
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
RESULT_KNOWLEDGE = 5  # app_knowledge.RESULT_LIMIT
FINISHED = {"done", "cancelled"}
CLEANUP_LIMITS = {"minutes": 15.0, "tool_calls": 60}
CHARTER_CALLS_PER_MINUTE = 4
MOBILE_CHARTER_CALLS_PER_MINUTE = 3  # slower calls on a phone than in the browser (exploration P2)
ACCOUNT_SWITCH_CALLS = 30  # one sign-in with a mailbox code, and the switch back in cleanup (step 4 demo: 70 calls ran out)
PERMISSIONS = ("- Only the reserved device of this order; agent-device and `python3 qa.py` commands; no other device, no Jira, "
               "testomat.io or Postman; no app reset or reinstall unless a Fresh install line below allows it; a sign-out "
               "only to switch the test account (rule 14, qa-exec-mobile step 2).")
# With the tester's consent device-fresh-install in run.json (rule 14, decision 2026-12-04); the qa-exec-mobile skill
# follows it since 0.5.10 (exclusions, the Android and agent-device references).
FRESH_INSTALL_PERMISSION = (
    "- Fresh install (the tester consented in this run): when a case's setup or preconditions ask for a fresh install, "
    "run `python3 qa.py device fresh-install <run> --platform <p>` right before that case, after the session setup, and "
    "never otherwise. It clears the app's data on Android; on the iPhone it deletes the app, restarts the phone and opens "
    "TestFlight, where you install the run's build (the TestFlight app only, never tap Open), then `--confirm`. A locked "
    "iPhone after the restart is BLOCKED for the tester, then `--resume`. Never reset the app to make a case pass.")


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
                repeat: list[str] | None = None, drop: list[str] | None = None, by: str = "superagent") -> list[dict]:
    """Batches for the cases without a result. Build step 4: the platforms run the same case IDs in shared groups
    (`group`): a group starts when every batch of the earlier groups is finished (brief section 8). A case with a
    `platform_sequence` runs on its platforms one after another, and two platforms never use the same test account in
    one group (rule 39), so such parts move to the next group. `repeat` ("L-x" or "L-x:android") queues cases that
    already have a result again (e.g. to add a state check); the earlier outcome stays in `previous`. Repeat requests
    are kept in run.json until a newer result of the case on the platform merges, so a rebuild without `--repeat`
    keeps them; `drop` ("L-x" or "L-x:ios") withdraws them."""
    run, plan = _plan_and_run(run_dir, root)
    data = profile_mod.load(root)
    size = (data.get("exec") or {}).get("max_cases_per_batch", 10)
    platforms = platforms or run["platforms"]
    planned = {(c["id"], p) for c in plan["cases"] for p in c["platforms"]}
    unknown = [item for item in (repeat or []) + (drop or []) if not any(c == item.partition(":")[0] for c, _ in planned)]
    if unknown:
        raise HarnessError(f"not in plan.json: {', '.join(unknown)}")
    again = _state().request_repeats(run_dir, _repeat_set(repeat, platforms) & planned, by,
                                     _repeat_set(drop, run["platforms"]) & planned, root)
    run = _state().load(run_dir, "run.json", root)
    done = {k: v for k, v in results_index(run_dir, root).items() if k not in again or v.get("final")}
    cleanups = [b for b in run.get("batches", []) if b.get("kind") in {"cleanup", "charter"} and b["status"] in {"pending", "ordered"}]
    # The queue rebuilds only front batches; API batches are written by write_api_order and are never rebuilt here
    # (dropping an ordered api-b<n> made the next API order reuse its number and overwrite it; decision 2026-12-03).
    # A rebuild for some platforms keeps the other platforms' waiting batches as they are (0.7.4: `exec plan --platform
    # android --repeat` dropped the pending iOS batches).
    others = [b for b in run.get("batches", []) if b["status"] in {"pending", "ordered"} and b["platform"] not in platforms
              and b["executor"] not in {"exec-api", "exec-auto"} and b.get("kind") not in {"cleanup", "charter"}]
    queue = [b for b in run.get("batches", []) if b["status"] not in {"pending", "ordered"}
             or b["executor"] in {"exec-api", "exec-auto"} or b in others]  # API and automation agent orders stay
    # Only a running batch holds its cases; cases of interrupted or finished batches without a result (returned[],
    # no result file) go back into the queue (brief section 8).
    taken = {(c, b["platform"]) for b in queue if b["status"] == "running" for c in b["cases"]}
    parts: dict[tuple, dict[str, list[dict]]] = {}
    tester: dict[str, list[dict]] = {}
    # Inside a batch the plan's execution_order wins (setups often chain one case's end state into the next case);
    # cases it does not list follow by ID (a run blocked a whole chain when the order came out alphabetical).
    position = {case_id: index for index, case_id in enumerate(plan.get("execution_order") or [])}
    # Cases with Proxyman rules (build step 8): a rule acts on the traffic of every phone, so they run in groups of one
    # platform after the other groups and nothing else runs beside them (brief section 8: a mock on the same network path
    # orders the batches). The executor switches the case's rule on and off inside the case (skill qa-mocks).
    from scripts import proxyman_rules
    mocked = proxyman_rules.mocked_cases(run_dir)
    mock_parts: dict[tuple, list[dict]] = {}
    for case in sorted(plan["cases"], key=lambda c: (c.get("batch") or 99, position.get(c["id"], len(position)), c["id"])):
        sequence = case.get("platform_sequence")
        for step, platform in enumerate(sequence or [p for p in platforms if p in case["platforms"]]):
            step = step if sequence else 0  # only a sequence puts a later platform into a later group
            if platform not in platforms or platform not in case["platforms"] or (case["id"], platform) in done \
                    or (case["id"], platform) in taken:
                continue
            if case["executor"] == "tester":
                tester.setdefault(platform, []).append(case)
                continue
            if case["id"] in mocked and platform != "web":
                mock_parts.setdefault((step, platforms.index(platform)), []).append(case)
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
    mock_groups = [{platforms[key[1]]: cases} for key, cases in sorted(mock_parts.items())]
    # New groups start after the groups that already started; a kept group of another platform runs beside them unless
    # the two would share a test account (rule 39), in which case the new group moves after it. A mock group never shares
    # its rank with a kept batch, and a new group never runs beside a kept mock batch.
    first_group = 1 + max([_group_rank(b.get("group")) for b in queue if b.get("group") and b not in others] or [0])
    kept_accounts: dict[int, set] = {}
    kept_ranks = {_group_rank(b["group"]) for b in others if b.get("group")}
    kept_mock_ranks = {_group_rank(b["group"]) for b in others if b.get("group") and b.get("mock")}
    by_id = {c["id"]: c for c in plan["cases"]}
    for batch in [b for b in others if b.get("group")]:
        kept_accounts.setdefault(_group_rank(batch["group"]), set()).update(
            account_of(run, by_id.get(c, {}), batch["platform"]) for c in batch["cases"])
    numbers = {p: max([b["number"] for b in queue + cleanups if b["platform"] == p] or [0]) for p in platforms}
    rank = first_group - 1
    for group, is_mock in [(g, False) for g in groups] + [(g, True) for g in mock_groups]:
        mine = {account_of(run, c, p) for p, cases in group.items() for c in cases} - {None}
        rank += 1
        while mine & (kept_accounts.get(rank, set()) - {None}) or rank in kept_mock_ranks or (is_mock and rank in kept_ranks):
            rank += 1
        for platform, cases in group.items():
            for chunk in (cases[i:i + size] for i in range(0, len(cases), size)):
                numbers[platform] += 1
                queue.append({"id": f"{platform}-b{numbers[platform]}", "platform": platform, "number": numbers[platform],
                              "executor": f"exec-{platform}", "group": f"g{rank}", "cases": [c["id"] for c in chunk],
                              "status": "pending", "order": None, "result": None, "started_at": None, "finished_at": None,
                              "attempts": 0, **({"mock": True} if is_mock else {})})
    if cleanups:  # a queued cleanup batch stays, after every group of cases (qa.py exec cleanup)
        last = max([_group_rank(b.get("group")) for b in queue if b.get("group")] or [0])
        queue += [dict(b, group=f"g{last + 1}") for b in cleanups]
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
        if batch["executor"] in {"exec-api", "exec-auto"}:
            continue  # started by the superagent (API subagent, automation agent pane), never by the queue
        if batch["status"] in {"pending", "ordered"} and (platform is None or batch["platform"] == platform):
            if batch["executor"] == "exec-manual" and any(
                    b["platform"] == batch["platform"] and b["executor"] != "exec-manual" and b["status"] not in FINISHED | {"interrupted", "failed"}
                    for b in run["batches"]):
                continue  # the tester's batch starts after the last agent batch on the platform (brief section 8)
            if batch["executor"] == "exec-manual" and any(
                    b.get("mock") and b["status"] not in FINISHED | {"interrupted", "failed"} for b in run["batches"]):
                continue  # nor beside a batch whose cases switch Proxyman rules on (they act on every phone, step 8)
            if batch.get("group") and any(
                    _group_rank(b.get("group")) < _group_rank(batch["group"]) and b["status"] not in FINISHED | {"interrupted", "failed"}
                    for b in run["batches"] if b.get("group")):
                continue  # shared groups: the next group starts together, after the whole previous one
            if batch.get("mock") and any(b["executor"] == "exec-manual" and b["status"] == "running" for b in run["batches"]):
                continue  # a mock batch waits for the tester's running batch (its rules would reach that phone too)
            return batch
    return None


def next_group(run: dict) -> list[dict]:
    """The batches the superagent orders together: every startable batch of the first open group."""
    first = next_batch(run)
    if first is None or not first.get("group"):
        return [first] if first else []
    return [b for b in run["batches"] if b.get("group") == first["group"] and b["status"] in {"pending", "ordered"}]


def queue_cleanup(run_dir: Path, platform: str, root: Path = ROOT, note: str | None = None) -> dict:
    """A cleanup-only batch (no cases) for a platform whose last agent batch did not finish its cleanup (decision
    2026-12-02): it runs after every existing group and its order lists what the run's records say is still open."""
    run_dir = Path(run_dir)
    run, _ = _plan_and_run(run_dir, root)
    if platform not in run["platforms"] or platform == "api":
        raise HarnessError(f"{platform} is not a device platform of this run")
    batches = run.get("batches", [])
    open_ = [b["id"] for b in batches if b["platform"] == platform and b["executor"] == f"exec-{platform}"
             and b["status"] in {"pending", "ordered", "running"}]
    if open_:
        raise HarnessError(f"{platform} still has open executor batches ({', '.join(open_)}); the last of them does the "
                           "cleanup. Queue a cleanup batch after they finish.")
    session = devices.load_session(run_dir, platform, root)
    if session.get("released_at"):
        raise HarnessError(f"The {platform} device was released at {session['released_at']}; a cleanup batch needs the "
                           "reserved device (python3 qa.py device reserve)")
    number = 1 + max([b["number"] for b in batches if b["platform"] == platform] or [0])
    group = 1 + max([_group_rank(b.get("group")) for b in batches if b.get("group")] or [0])
    batch = {"id": f"{platform}-b{number}", "platform": platform, "number": number, "executor": f"exec-{platform}",
             "kind": "cleanup", "group": f"g{group}", "cases": [], "status": "pending", "order": None, "result": None,
             "started_at": None, "finished_at": None, "attempts": 0}
    if note:
        batch["note"] = note
    _state().set_batches(run_dir, batches + [batch], root)
    return batch


def queue_charter(run_dir: Path, charter_id: str, platform: str = "web", root: Path = ROOT,
                  minutes: float | None = None) -> dict:
    """An exploratory session of a plan charter as its own batch after every group (build step 7): on web the exec-web
    pane explores with Playwright's tools and turns each finding into a run-only test as its evidence. `minutes` is the
    session's own time box (the tester's extension for a second session), else the charter's."""
    run_dir = Path(run_dir)
    run, plan = _plan_and_run(run_dir, root)
    if platform not in run["platforms"]:
        raise HarnessError(f"{platform} is not a platform of this run")
    if not any(c["id"] == charter_id for c in plan.get("charters") or []):
        raise HarnessError(f"{charter_id} is not a charter of the accepted plan")
    batches = run.get("batches", [])
    if any(b.get("charter") == charter_id and b["status"] in {"pending", "ordered", "running"} for b in batches):
        raise HarnessError(f"{charter_id} is already queued")
    number = 1 + max([b["number"] for b in batches if b["platform"] == platform] or [0])
    group = 1 + max([_group_rank(b.get("group")) for b in batches if b.get("group")] or [0])
    batch = {"id": f"{platform}-b{number}", "platform": platform, "number": number, "executor": f"exec-{platform}",
             "kind": "charter", "charter": charter_id, "group": f"g{group}", "cases": [], "status": "pending", "order": None,
             "result": None, "started_at": None, "finished_at": None, "attempts": 0}
    if minutes:
        if not 1 <= minutes <= 240:
            raise HarnessError("A charter session's time box is 1 to 240 minutes")
        batch["minutes"] = float(minutes)
    _state().set_batches(run_dir, batches + [batch], root)
    return batch


def charter_of(plan: dict, batch: dict) -> dict | None:
    """The plan charter of a charter batch, with the batch's own time box when the tester extended the session."""
    if batch.get("kind") != "charter":
        return None
    charter = next((c for c in plan.get("charters") or [] if c["id"] == batch.get("charter")), None)
    if charter is None:
        raise HarnessError(f"{batch.get('charter')} is not a charter of the accepted plan")
    return dict(charter, time_box_minutes=batch.get("minutes") or charter["time_box_minutes"])


def forbidden_actions(data: dict, charter: dict) -> list[str]:
    """The profile's forbidden actions minus those the tester allowed for this charter (exploration P2, design 7.3):
    the executor stops before each and records the hypothesis as not_checked; no hook enforces it (decision 2026-12-07)."""
    listed = list((data.get("explore") or {}).get("forbidden_actions") or [])
    allowed = list(charter.get("allowed_actions") or [])
    unknown = [a for a in allowed if a not in listed]
    if unknown:
        raise HarnessError(f"{charter['id']}: allowed_actions {', '.join(unknown)} are not forbidden actions of the "
                           "profile (explore.forbidden_actions); only a listed action can be allowed")
    return [a for a in listed if a not in allowed]


def any_pick(run_id: str, case: dict, platform: str) -> dict | None:
    """The option of an `any_of` case for this run and platform: random across runs, the same for every order of one
    run (tester, step 5: the same behaviour for every toggle is one case, a different toggle each time)."""
    group = case.get("any_of")
    if not group:
        return None
    import random
    option = random.Random(f"{run_id}:{case['id']}:{platform}").choice(group["options"])
    return {"name": group["name"], "option": option, "options": list(group["options"])}


def setup_targets(run_dir: Path, session: dict, platform: str, targets: set[str]) -> list[str]:
    """Targets of a batch (phone, simulator) that the run has not set up yet, from the device session's own records: the
    baseline boot of the target since the reservation, stay-awake on (Android phone) and the executor's proxy set (phone).
    Decided per target, not per platform: iOS batches on the simulator left the first iPhone batch without its setup in
    the step 4 demo; a fresh pane on a set-up target gets none."""
    from scripts import proxy_ctl
    needed = []
    for target in sorted(targets):
        boot = Path(run_dir) / "logs" / f"baseline-boot-{platform}{'-sim' if target == 'simulator' else ''}.json"
        booted = boot.is_file() and (read_json(boot).get("checked_at") or "") >= (session.get("reserved_at") or "")
        awake = target != "phone" or platform != "android" or any(
            s["key"] == "stay_on_while_plugged_in" and not s["restored"] for s in session.get("settings", []))
        proxy = session.get("proxy") or {}
        system = proxy.get("system_proxy")
        proxied = target != "phone" or ((not proxy_ctl.executor_confirms(platform, proxy.get("method", "none"))
                                         or proxy.get("status") == "set")
                                        and (system is None or platform != "ios" or system.get("status") == "set"))
        if not (booted and awake and proxied):
            needed.append(target)
    return needed


def device_account(run: dict, session: dict, platform: str) -> str | None:
    """The account the phone shows now: the last account switch not switched back, else the run's account."""
    switched = [s for s in devices.account_switches(session) if s.get("target", "phone") == "phone"]
    return switched[-1].get("after") if switched else (run.get("accounts") or {}).get(platform)


def owed_api_restores(run_dir: Path, run: dict, platform: str, root: Path = ROOT) -> list[dict]:
    """Accounts an API setup (or an API case) wrote to after their last passed restore (state-checks/ records). Each
    goes to the platform whose run account it is, else to the platform of its last write."""
    from scripts import api_run
    run_dir = Path(run_dir)
    written: dict[str, tuple[str, str | None]] = {}
    restored: dict[str, str] = {}
    folder = run_dir / "state-checks"
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            record = read_json(path)
        except (OSError, ValueError):
            continue
        alias, at = record.get("account"), record.get("checked_at") or ""
        if not alias:
            continue
        if record.get("kind") in {"setup", "api"} and record.get("writes"):
            if at >= written.get(alias, ("", None))[0]:
                written[alias] = (at, record.get("platform"))
        elif record.get("kind") == "restore" and record.get("status") == "PASS":
            restored[alias] = max(restored.get(alias, ""), at)
    homes = {alias: p for p, alias in (run.get("accounts") or {}).items()}
    owed = []
    for alias, (at, last_platform) in sorted(written.items()):
        if restored.get(alias, "") >= at or homes.get(alias, last_platform) != platform:
            continue
        test = api_run.test_path(run_dir, None, "restore", alias)
        owed.append({"account": alias, "test": test.relative_to(run_dir).as_posix(), "prepared": test.is_file()})
    return owed


def cleanup_items(run_dir: Path, run: dict, session: dict, platform: str, root: Path = ROOT) -> dict:
    """What a cleanup-only order restores, from the run's own records (never free text)."""
    def where(entry: dict) -> dict:
        return {"target": entry["target"]} if entry.get("target") else {}
    settings = [{"key": e["key"], "before": e.get("before"), "after": e.get("after"), **where(e)}
                for e in session.get("settings", [])
                if not e.get("restored") and e["key"] not in {"account", "stay_on_while_plugged_in"}]
    accounts = [{"before": e.get("before"), "after": e.get("after"), **where(e)} for e in devices.account_switches(session)]
    return {"settings": settings, "accounts": accounts, "api_restores": owed_api_restores(run_dir, run, platform, root)}


# --- orders --------------------------------------------------------------------------------------

def _limits(run: dict, data: dict, batch: dict, cases: list[dict], current_account: str | None = None,
            charter_box: float | None = None) -> dict:
    """Batch limits (rule 65). A cleanup-only batch has its own (`exec.cleanup_limits`); a charter session its time box
    (`exec charter --minutes`, else the charter's) with 20% over it and tool calls per minute of it
    (`exec.charter_tool_calls_per_minute`); an agent batch gets extra tool calls for every case account other than the
    one the device shows (`exec.account_switch_tool_calls`)."""
    agent_batches = max(1, sum(1 for b in run.get("batches", []) if b["executor"] != "exec-manual"))
    budget = run["budget"]["limits"]
    estimate = sum(c.get("estimate_minutes") or 0 for c in cases)
    settings = data.get("exec") or {}
    thresholds = {"context_threshold_pct": float(data.get("context_threshold_pct", 60)),
                  "context_threshold_tokens": int(data.get("context_threshold_tokens", 150000))}
    cost = round(max(0.5, (budget.get("cost_usd") or 0) / agent_batches), 2)
    if batch.get("kind") == "cleanup":
        limits = dict(CLEANUP_LIMITS, cost_usd=cost, **thresholds)
        limits.update(settings.get("cleanup_limits") or {})
        return limits
    if batch.get("kind") == "charter":
        # an exploratory session lives by its time box: the run budget's share (180 min) and 30 tool calls stopped
        # the step 7 demo's sessions after 7 minutes of work while their clock never fired
        box = float(batch.get("minutes") or charter_box or 30)
        per_minute = int(settings.get("mobile_charter_tool_calls_per_minute", MOBILE_CHARTER_CALLS_PER_MINUTE)) \
            if batch["platform"] in {"ios", "android"} else \
            int(settings.get("charter_tool_calls_per_minute", CHARTER_CALLS_PER_MINUTE))
        limits = {"minutes": round(box * 1.2, 1), "tool_calls": 30 + per_minute * int(round(box)), "cost_usd": cost,
                  **thresholds}
        for key, value in (data.get("batch_limits") or {}).items():
            limits[key] = value
        return limits
    limits = {
        "minutes": max(10.0, round((budget.get("minutes") or 60) / agent_batches, 1), round(estimate * 1.5, 1)),
        "tool_calls": 30 + 40 * len(cases),
        "cost_usd": cost,
        **thresholds,
    }
    if batch["executor"] != "exec-manual":
        switches = {c.get("account") for c in cases if c.get("account")} - {current_account}
        limits["tool_calls"] += len(switches) * int(settings.get("account_switch_tool_calls", ACCOUNT_SWITCH_CALLS))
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


def mock_effect(rule: dict) -> str:
    """What a Proxyman rule of the case does, in one line of the order (skill qa-mocks)."""
    kind, status = rule["kind"], rule.get("status_code")
    change = rule.get("change") or {}
    if kind == "map":
        return f"answers the exact request with {status} and `{rule.get('body_file')}`"
    if kind == "patch":
        value = f" to {json.dumps(change.get('value'), ensure_ascii=False)[:60]}" if change.get("op") == "set" else ""
        return f"changes `{change.get('pointer')}` of the real response ({change.get('op')}{value})"
    if kind == "status":
        return f"answers {status} without reaching the server"
    if kind == "once":
        return f"answers the first matching request with {status}; later ones pass (on again re-arms it)"
    if kind == "block":
        return "drops the connection (Proxyman status 999)"
    if kind == "delay":
        return f"holds the response {rule.get('delay_ms')} ms" + (f", then answers {status}" if status else "")
    return f"throttles every request to the host with the {rule.get('profile')} profile"


def case_mocks(run_dir: Path, case_id: str) -> list[dict]:
    from scripts import proxyman_rules
    return [{"rule": r["name"], "scenario": r["scenario"], "kind": r["kind"], "method": r.get("method"), "url": r["url"],
             "data_mode": proxyman_rules.data_mode(r), "effect": mock_effect(r)}
            for r in proxyman_rules.case_rules(run_dir, case_id)]


def write_order(run_dir: Path, batch_id: str, root: Path = ROOT, carry: list[str] | None = None, notes: list[str] | None = None,
                mcp_factory=None) -> dict:
    from scripts import proxy_ctl, proxyman_rules
    run_dir = Path(run_dir)
    run, plan = _plan_and_run(run_dir, root)
    data = profile_mod.load(root)
    batch = next((b for b in run.get("batches", []) if b["id"] == batch_id), None)
    if batch is None:
        raise HarnessError(f"Batch {batch_id} is not in the queue: python3 qa.py exec plan <run>")
    if batch["status"] in FINISHED | {"running"}:
        raise HarnessError(f"Batch {batch_id} is {batch['status']}")
    if batch["platform"] == "web" and batch["executor"] != "exec-manual":
        return write_web_order(run_dir, batch, run, plan, data, root, carry, notes)
    if proxyman_rules.case_rules(run_dir):  # rules of other cases are off before this batch (they act on every phone)
        quiet = proxyman_rules.quiesce(run_dir, set(batch["cases"]), "harness", root, mcp_factory)
        notes = list(notes or []) + [f"Proxyman: {p}; check the rule is off before a case without it" for p in quiet["problems"]]
    charter = charter_of(plan, batch)
    forbidden = forbidden_actions(data, charter) if charter else None
    cases_by_id = {c["id"]: c for c in plan["cases"]}
    session = devices.load_session(run_dir, batch["platform"], root)
    from scripts import automation_candidates
    # A flow the automation agent writes during this run waits for gate 17 and the tester's review: its case keeps the
    # plan's automation status and the agent executes it (build step 6, parallel automation).
    in_review = {c["id"] for c in automation_candidates.accepted(run_dir)}
    differences = {d["id"]: d for d in automation_index.plan_differences(root, plan) if d["id"] not in in_review}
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
        if entry and case_id in in_review and case.get("automation", "none") != entry["status"]:
            entry = None  # the plan's status stands until the new flow passed gate 17 and the tester's review
        if entry and entry.get("quarantine") and batch["executor"] != "exec-manual":
            agent_reason = ("the automation is in quarantine (rule 50: 3 flaky runs in its last 10); its result is not "
                            "evidence, so the agent runs the case")
            entry = None
        elif entry and batch["executor"] != "exec-manual" and batch["platform"] not in entry.get("platforms", []):
            agent_reason = f"the flow is not validated on {batch['platform']} (index platforms: {', '.join(entry['platforms'])})"
            entry = None
        elif entry and entry.get("clears_state") and batch["platform"] == "android" and batch["executor"] != "exec-manual" \
                and (session.get("device") or {}).get("kind", "physical") == "physical":
            agent_reason = ("the flow clears the app data (clearState), which runs on emulators and simulators only, never on "
                            "a shared phone; the agent runs the case")
            entry = None
        elif entry and batch["executor"] != "exec-manual" and proxyman_rules.case_rules(run_dir, case_id):
            agent_reason = ("the case needs its Proxyman rule on the phone's traffic, switched inside the case (skill "
                            "qa-mocks); a flow's own app start may reset the proxy, so the agent runs the case on the phone")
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
            "account": account_of(run, case, batch["platform"]), "api_setup": "setup" in api_work(case),
            "execution_notes": case.get("execution_notes"), "any_pick": any_pick(run["run_id"], case, batch["platform"]),
            "transient": bool(case.get("transient")), **({"design_frames": case["design_frames"]} if case.get("design_frames") else {}),
            **({"mocks": mocks} if (mocks := case_mocks(run_dir, case_id)) else {})})
    is_cleanup = batch.get("kind") == "cleanup"
    items = cleanup_items(run_dir, run, session, batch["platform"], root) if is_cleanup else None
    previous = previous_result(run, batch)
    if is_cleanup:  # the device state now: only the last result's carry_over, not the tips of every earlier batch
        last = Path(run_dir) / previous["result"] if previous else None
        carry_over = list(read_json(last).get("carry_over", [])) if last and last.is_file() else []
    else:
        carry_over = earlier_carry_over(run_dir, run, batch)
    carry_over += [item for item in (carry or []) if item not in carry_over]
    agent_batches = [b for b in run["batches"] if b["platform"] == batch["platform"] and b["executor"] != "exec-manual"]
    proxy = session["proxy"]
    accounts = sorted(set(charter.get("accounts") or [])) if charter else sorted({c["account"] for c in cases if c["account"]})
    if is_cleanup:
        accounts = sorted({a["before"] for a in items["accounts"] if a.get("before") and a["before"] != "unknown"}
                          | {r["account"] for r in items["api_restores"]})
        notes = ([batch["note"]] if batch.get("note") else []) + list(notes or [])
    notes = list(notes or []) + [f"From the tester ({n['by']}): {n['text']}" for n in run.get("tester_notes", [])
                                 if n.get("platform") in (None, batch["platform"])]
    targets = {c["target"] for c in cases} or {"phone"}
    needed = [] if batch["executor"] == "exec-manual" or is_cleanup else setup_targets(run_dir, session, batch["platform"], targets)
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
        "cases": cases, "limits": _limits(run, data, batch, cases, device_account(run, session, batch["platform"]),
                                         charter_box=(charter or {}).get("time_box_minutes")),
        "carry_over": carry_over,
        "session_setup": is_cleanup or bool(needed),
        "setup_targets": needed,
        # every charter session restores what it changed (exploration P2, design 7.3)
        "cleanup": is_cleanup or bool(charter) or (batch["executor"] != "exec-manual" and bool(agent_batches) and agent_batches[-1]["id"] == batch_id),
        "proxy": {"method": proxy_ctl.COMBINED if proxy.get("system_proxy") else proxy["method"], "target": proxy.get("target"),
                  "instructions": proxy_ctl.instructions(data, batch["platform"], proxy.get("target"), proxy["method"],
                                                         with_system=bool(proxy.get("system_proxy")))
                  if proxy_ctl.executor_confirms(batch["platform"], proxy["method"]) else None},
        "accounts": accounts, "notes": list(notes or []),
        "simulator": {"ref": sim["ref"], "name": sim["name"], "agent_device_session": sim["agent_device_session"],
                      "build": f"{sim['build'].get('version_name')} ({sim['build'].get('version_code')})"} if sim_ready else None,
        "previous_result": previous["result"] if previous else None,
        "run_path": _run_path(run_dir, root),
    }
    if is_cleanup:
        order.update(kind="cleanup", cleanup_items=items)
    else:
        if charter:
            order.update(kind="charter", charter=charter, forbidden_actions=forbidden)
        if _state().has_consent(run, "device-fresh-install"):
            order["fresh_install"] = True
    from scripts import app_knowledge
    areas = [charter["area"]] if charter else \
        app_knowledge.areas_for_suites(sorted({cases_by_id[c["id"]].get("suite", "") for c in cases}), root)
    knowledge = app_knowledge.entries_for(root, areas, batch["platform"], app_knowledge.ORDER_LIMIT)
    if knowledge:  # what earlier batches and the tester taught about the app (decision 2026-12-03)
        order["app_knowledge"] = knowledge
    from scripts import account_mask
    known = account_mask.load(root)  # identifiers never reach an order (decision 2026-12-02)
    order = account_mask.mask_json(order, known)[0]
    stem = f"orders/{Path(order['result_path']).stem}"
    write_json_atomic(run_dir / f"{stem}.json", order)
    write_text_atomic(run_dir / f"{stem}.md", account_mask.mask_secrets(render_order(order), known)[0])
    from scripts import validate_orders
    problems = validate_orders.check(run_dir, run_dir / f"{stem}.md", root)
    if problems:
        raise HarnessError("Order failed validation (gate 21):\n  " + "\n  ".join(problems))
    _state().update_batch(run_dir, batch_id, {"status": "ordered", "order": f"{stem}.md", "result": order["result_path"],
                                              "limits": order["limits"]}, root)
    return order


# --- web batches (build step 7) ---------------------------------------------------------------------

WEB_PERMISSIONS = ("- Only the run's browser: the playwright-test MCP tools and `python3 qa.py web test`; no device, no Jira, "
                   "no testomat.io, no other host than the environment's (browser-session-web.json; never production, "
                   "rule 8).\n- Write only in the run folder: the tests in `automation/playwright/tests/` of the run and "
                   "your result file. The light healer may change locators, matchers, waits and input data, never an "
                   "expected value (rule 63); `test.fixme`, `test.skip` and `.only` are never accepted.")


def web_mode(case: dict, entry: dict | None, requirements: dict) -> tuple[str, str | None]:
    """How the exec-web pane executes a case (brief section 9): `suite` runs the case's Playwright test from the project;
    `generate` (a stable feature: accepted requirements) writes the test from the case into the run, a candidate for
    automation/playwright/ through the change list; `explore` (requirements not accepted) writes a run-only test as the
    evidence of the MCP execution, never promoted until the rule of three proposes it."""
    test = automation_index.web_test(entry)
    if test and entry["status"] == "full" and not entry.get("quarantine"):
        return "suite", test["path"]
    basis = json.dumps(case.get("basis"))
    named = [r for rid, r in requirements.items() if rid in basis]
    stable = not case.get("assumption") and all(r.get("status") == "accepted" for r in named)
    return ("generate" if stable else "explore"), None


def write_web_order(run_dir: Path, batch: dict, run: dict, plan: dict, data: dict, root: Path,
                    carry: list[str] | None = None, notes: list[str] | None = None) -> dict:
    from scripts import requirements_registry, web
    session = web.load_session(run_dir)
    known = requirements_registry.all_requirements(root)
    cases_by_id = {c["id"]: c for c in plan["cases"]}
    cases = []
    for case_id in batch["cases"]:
        case = cases_by_id[case_id]
        entry = automation_index.lookup(root, case_id)
        mode, test = web_mode(case, entry, known)
        cases.append({
            "id": case_id, "title": case["title"], "priority": case["priority"], "automation": case["automation"],
            "automation_ref": test, "prefix": [], "continuation_step": None, "continuation_state": None,
            "agent_reason": None, "run_as": "tester" if case["executor"] == "tester" else "playwright",
            "executor": case["executor"], "setup": case.get("setup"), "preconditions": case.get("preconditions"),
            "data": case.get("data"), "steps": case["steps"], "expected": case["expected"],
            "assertion_scope": case["assertion_scope"], "state_check": case.get("state_check"), "basis": case["basis"],
            "critical": _critical(case, data), "steps_hash": execution_ledger.steps_hash(case),
            "estimate_minutes": case.get("estimate_minutes"), "account": None, "api_setup": "setup" in api_work(case),
            "execution_notes": case.get("execution_notes"), "any_pick": any_pick(run["run_id"], case, "web"),
            "transient": False, "web_mode": mode})
    carry_over = earlier_carry_over(run_dir, run, batch)
    carry_over += [item for item in (carry or []) if item not in carry_over]
    notes = list(notes or []) + [f"From the tester ({n['by']}): {n['text']}" for n in run.get("tester_notes", [])
                                 if n.get("platform") in (None, "web")]
    web_batches = [b for b in run["batches"] if b["platform"] == "web" and b["executor"] == "exec-web"]
    first = web_batches and web_batches[0]["id"] == batch["id"]
    charter = next((c for c in plan.get("charters") or [] if c["id"] == batch.get("charter")), None)
    spec = web.spec(run_dir, batch["id"], root) if not charter else web.charter_setup(run_dir, root)
    order = {
        "schema_version": 1, "run_id": run["run_id"], "batch_id": batch["id"], "batch": batch["number"],
        "executor": batch["executor"], "platform": "web", "device_session": web.SESSION, "result_path": result_name(batch),
        "agent_device_session": None, "app_id": session["base_url"],
        "build": (session.get("build") or {}).get("version_name") or "deployed version unknown",
        "cases": cases, "limits": _limits(run, data, batch, cases, charter_box=(charter or {}).get("time_box_minutes")),
        "carry_over": carry_over,
        "session_setup": bool(first), "setup_targets": ["browser"] if first else [],
        "cleanup": bool(web_batches) and web_batches[-1]["id"] == batch["id"], "proxy": None, "accounts": [],
        "notes": notes, "simulator": None, "previous_result": (previous_result(run, batch) or {}).get("result"),
        "run_path": _run_path(run_dir, root),
        "browser": {"environment": session["environment"], "base_url": session["base_url"],
                    "name": session["browser"]["name"], "version": session["browser"].get("version"),
                    "viewport": session["viewport"], "stored_session": session["storage_state"]["present"],
                    "spec": spec["spec"], "seed": spec["seed"]}}
    if charter:  # a second session the tester extended has its own time box (exec charter --minutes)
        order.update(kind="charter", charter=dict(charter, time_box_minutes=batch.get("minutes") or charter["time_box_minutes"]))
    from scripts import app_knowledge
    areas = app_knowledge.areas_for_suites(sorted({cases_by_id[c["id"]].get("suite", "") for c in cases}), root)
    knowledge = app_knowledge.entries_for(root, areas, "web", app_knowledge.ORDER_LIMIT)
    if knowledge:
        order["app_knowledge"] = knowledge
    from scripts import account_mask
    known_accounts = account_mask.load(root)
    order = account_mask.mask_json(order, known_accounts)[0]
    stem = f"orders/{Path(order['result_path']).stem}"
    write_json_atomic(run_dir / f"{stem}.json", order)
    write_text_atomic(run_dir / f"{stem}.md", account_mask.mask_secrets(render_web_order(order), known_accounts)[0])
    from scripts import validate_orders
    problems = validate_orders.check(run_dir, run_dir / f"{stem}.md", root)
    if problems:
        raise HarnessError("Order failed validation (gate 21):\n  " + "\n  ".join(problems))
    _state().update_batch(run_dir, batch["id"], {"status": "ordered", "order": f"{stem}.md", "result": order["result_path"],
                                                 "limits": order["limits"]}, root)
    return order


def render_web_order(order: dict) -> str:
    run = order.get("run_path") or "<run>"
    browser = order["browser"]
    lines = [f"# Order {order['batch_id']} ({order['executor']})", "",
             "Your procedure: read `.claude/skills/qa-exec-web/SKILL.md` first, then execute this batch. The JSON twin of "
             "this file has the same facts for scripts.", "",
             "## Device", "",
             f"- Run folder: `{run}` (write `<run>` in commands as this path; files below are relative to it).",
             f"- Browser: {browser['name']} {browser.get('version') or ''}, viewport {browser['viewport']}, through the "
             "playwright-test MCP server (headless); session file `browser-session-web.json`.",
             f"- Environment: {browser['environment']}, {browser['base_url']} (deployed version: {order['build']}).",
             f"- Stored sign-in: {'yes (the wrapper passes it; never read .local/)' if browser['stored_session'] else 'none'}.",
             f"- Spec of this batch (cases in the planner's format): `{browser['spec']}`; seed `{browser['seed']}`.",
             *(["- App knowledge (facts the tester accepted; the case steps and the expected result still come first):"]
               + [f"  - {k['id']} [{k['area']}, {k['kind']}]: {k['text']}" for k in order["app_knowledge"]]
               if order.get("app_knowledge") else []),
             "", "## Batch", ""]
    lines += [f"- Note from the superagent: {note}" for note in order.get("notes") or []] + ([""] if order.get("notes") else [])
    charter = order.get("charter")
    if charter:
        lines += [f"### {charter['id']}: exploratory session (skill section Charter)", "",
                  f"- Goal: {charter['goal']}", f"- Area: {charter['area']}", f"- Time box: {charter['time_box_minutes']} minutes",
                  *([f"- Data: {charter['data']}"] if charter.get("data") else []),
                  "- Hypotheses (decide each: confirmed, refuted or not_checked, with evidence):",
                  *[f"  {n}. {h['text']} (source: {h['source']})" for n, h in enumerate(charter["hypotheses"], 1)], ""]
    modes = {"suite": "run the project's test", "generate": "generate the test from the case (stable feature)",
             "explore": "explore with the MCP tools, then write a run-only test as evidence (requirements not accepted)"}
    for case in order["cases"]:
        lines += [f"### {case['id']}: {case['title']}", "",
                  f"- Priority {case['priority']}{' (critical path)' if case['critical'] else ''}; mode **{case['web_mode']}**: "
                  f"{modes[case['web_mode']]}" + (f"; test `{case['automation_ref']}`" if case.get("automation_ref") else ""),
                  f"- Basis: {case['basis']}; assertion scope: {case['assertion_scope']}"
                  + (f"; state check: {case['state_check']}" if case.get("state_check") else "")]
        if case["assertion_scope"] == "ui+state":
            lines.append(f"- State check (rule 59): right after the UI step run `python3 qa.py api check {run} --case {case['id']} "
                         "--platform web --ui-step-at <the case's start time>` and add its JUnit and record to the evidence.")
        for label, key in (("Setup", "setup"), ("Preconditions", "preconditions"), ("Data", "data"),
                           ("Execution notes", "execution_notes")):
            if case.get(key):
                lines.append(f"- {label}: {case[key]}")
        if case.get("any_pick"):
            pick = case["any_pick"]
            lines.append(f"- Any {pick['name']}: use **{pick['option']}** in this run; name it in `observed`.")
        lines += ["- Steps:"] + [f"  {n}. {step}" for n, step in enumerate(case["steps"], 1)]
        lines += [f"- Expected: {case['expected']}", ""]
    lines += ["## Carry over", ""] + ([f"- {item}" for item in order["carry_over"]] or ["- None."]) + [""]
    lines += ["## Outputs", "",
              f"- Result: `{order['result_path']}` (config/exec-result.schema.json), written after every case and at the end; "
              "`executed_by: playwright` for a case whose evidence is the wrapper's run, `device.browser` set.",
              f"- Tests: `automation/playwright/tests/<name>.spec.ts` in the run, first line `// qa-case: <id>`; evidence from "
              f"`python3 qa.py web test {run} --case <id>` (JUnit, screenshots, accessibility snapshot, trace, collector "
              "summary under `artifacts/<case>/web/`).",
              f"- `assertion_proposals[]` and `knowledge[]` in the result as the skill says (at most {RESULT_KNOWLEDGE} facts).",
              *([f"- `kind: charter`, empty `cases`, and `charters[]` with {charter['id']}: every hypothesis with its result, "
                 "note and evidence; every finding with title, observed, the source of the expectation, severity, its "
                 f"reproducing test (`// qa-charter: {charter['id']}`) and the evidence of `python3 qa.py web test {run} "
                 f"--charter {charter['id']} --test <file name>`."] if charter else []), ""]
    lines += ["## Permissions", "", WEB_PERMISSIONS, ""]
    limits = order["limits"]
    lines += ["## Limits", "",
              f"- {limits['minutes']} minutes, {limits['tool_calls']} tool calls, USD {limits['cost_usd']}, context "
              f"{limits['context_threshold_pct']:.0f}% or {limits['context_threshold_tokens']} tokens (rule 65).", ""]
    setup = (["- Gate 3 for web: the superagent ran `python3 qa.py web smoke`; open the base URL once with "
              "`browser_navigate` and confirm the page answers before the first case."] if order["session_setup"]
             else ["- Not this batch: the browser session is set up."])
    lines += ["## Session setup", ""] + setup + [""]
    cleanup = (["- Close the MCP browser (`browser_close`) after the last case; no other state to restore (the browser "
                "context is fresh per test)."] if order["cleanup"] else ["- Not this batch."])
    lines += ["## Cleanup", ""] + cleanup + [""]
    return "\n".join(lines)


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
             *([f"- Test accounts: {', '.join(order['accounts'])} (identifier: python3 qa.py device account; a stored "
                "password: python3 qa.py device type-secret into the focused field; "
                + ("the sign-ins are under Cleanup)." if order.get("kind") == "cleanup"
                   else "another account signed in: switch it before the first case, skill step 2).")]
               if order.get("accounts") else []),
             *(["- App knowledge (facts the tester accepted, from earlier batches and tasks; the case steps and the "
                "expected result still come first):"]
               + [f"  - {k['id']} [{k['area']}, {k['kind']}]: {k['text']}" for k in order["app_knowledge"]]
               if order.get("app_knowledge") else []),
             "", "## Batch", ""]
    if order.get("kind") == "cleanup":
        lines += ["- No cases: a cleanup-only batch. Bring the device back to its state before the run with the steps under "
                  "Cleanup, in their order (qa-exec-mobile step 5).", ""]
    lines += [f"- Note from the superagent: {note}" for note in order.get("notes") or []] + ([""] if order.get("notes") else [])
    charter = order.get("charter") if order.get("kind") == "charter" else None
    if charter:  # exploration P2, design 7.3
        lines += [f"### {charter['id']}: exploratory session (skill section Charter)", "",
                  f"- Goal: {charter['goal']}", f"- Area: {charter['area']}",
                  f"- Time box: {charter['time_box_minutes']} minutes; write the result before it ends, with `minutes` "
                  "from your start time.",
                  *([f"- Data: {charter['data']}"] if charter.get("data") else []),
                  *([f"- Heuristics: {', '.join(charter['heuristics'])}"] if charter.get("heuristics") else []),
                  *([f"- Critical path: {charter['critical_path']}"] if charter.get("critical_path") else []),
                  "- Hypotheses (decide each: confirmed or refuted only with evidence, else not_checked with why):",
                  *[f"  {n}. {h['text']} (source: {h['source']})" for n, h in enumerate(charter["hypotheses"], 1)], "",
                  "### Forbidden actions", "",
                  "- Stop before each of these and record the hypothesis that needed it as `not_checked` with why; never "
                  "do one to finish a hypothesis:", *[f"  - {action}" for action in order.get("forbidden_actions") or []], ""]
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
        for label, key in (("Setup", "setup"), ("Preconditions", "preconditions"), ("Data", "data"),
                           ("Execution notes", "execution_notes")):
            if case.get(key):
                lines.append(f"- {label}: {case[key]}")
        if case.get("mocks"):
            lines.append("- Proxyman rules of this case (skill qa-mocks, section Executor): switch each on with `python3 qa.py "
                         f"proxy rule on {run} --scenario <scenario> --by {order['executor']}` right before the step that "
                         "loads the response, make the app fetch it again, switch it off when the case ends, then write the "
                         f"proof with `python3 qa.py proxy rule proof {run} --scenario <scenario> --case {case['id']} --platform "
                         f"{order['platform']} --start <start> --end <end>` and add it to the evidence:")
            lines += [f"  - `{m['scenario']}` ({m['kind']}, {m['data_mode']}): {m['method']} {m['url']}; {m['effect']}"
                      for m in case["mocks"]]
        if case.get("design_frames"):
            lines.append(f"- Design frames (rule 41): {', '.join(case['design_frames'])}: reach each state, then `python3 qa.py "
                         f"device shot {run} --platform {order['platform']} --case {case['id']} --label design --design "
                         "<frame>`; report INCONCLUSIVE/design_review_pending (the design review decides).")
        if case.get("transient") and case["run_as"] != "maestro":
            lines.append(f"- Brief message (shown about two seconds): start `python3 qa.py device record {run} --platform "
                         f"{order['platform']} --case {case['id']} start` before the triggering step, stop it right after, then "
                         f"`python3 qa.py image frames {run} --case {case['id']} --platform {order['platform']} --recording "
                         "<the recording>`; add the recording and the frames-ocr.json it prints to the evidence (gate 27).")
        if case.get("any_pick"):
            pick = case["any_pick"]
            lines.append(f"- Any {pick['name']}: use **{pick['option']}** in this run (picked at random from "
                         f"{', '.join(pick['options'])}); name it in `observed`.")
        if case.get("api_setup") and order["executor"] == "exec-manual":
            proxy = order.get("proxy") or {}
            lines.append("- API setup: press `a` in the exec-manual pane before step 1 (it runs `python3 qa.py api setup` for "
                         "this case). It borrows the session token from the app's traffic: first turn the proxy on ("
                         + (proxy.get("instructions") or f"{proxy.get('method')}, set by the superagent")
                         + ") and open a screen that calls the API. BLOCKED: do that and press `a` again; or set the start "
                         "state in the app and note it with `o`.")
        lines += ["- Steps:"] + [f"  {n}. {step}" for n, step in enumerate(case["steps"], 1)]
        lines += [f"- Expected: {case['expected']}", ""]
    lines += ["## Carry over", ""] + ([f"- {item}" for item in order["carry_over"]] or ["- None."]) + [""]
    if order.get("kind") == "cleanup":
        lines += ["## Outputs", "",
                  f"- Result: `{order['result_path']}` (config/exec-result.schema.json) with `kind: cleanup`, empty `cases` and "
                  "`returned`, and a `cleanup` block: `restored[]` and `leftovers[]`, each with key, before, now and why "
                  "(account aliases only), written after every item and at the end.",
                  "- No evidence files; what you saw goes into `now`.", ""]
    elif charter:
        lines += ["## Outputs", "",
                  f"- Result: `{order['result_path']}` (config/exec-result.schema.json) with `kind: charter`, empty `cases`, "
                  f"and `charters[]` with {charter['id']} only: every hypothesis with its result, note and evidence, and the "
                  "session's `minutes`, `screens`, `entry_points`, `accounts` (aliases), `data_variants` and `heuristics`.",
                  "- Every finding: title, observed, the source of the expectation (`expected_source`), a severity proposal, "
                  "the exact `steps` you took and `attempts` (replay the steps once: \"2 of 2\" or \"1 of 2\"), and its "
                  "evidence. A finding is a candidate: the tester reproduces it before any defect draft (rule 22).",
                  f"- Evidence: `python3 qa.py device shot <run> --platform {order['platform']} --charter {charter['id']} "
                  f"--label <state>` (and `device tree` the same way), `python3 qa.py device record <run> --platform "
                  f"{order['platform']} --charter {charter['id']} start|stop` around a finding's replay; files are named "
                  f"`{charter['id']}-<run_id>-<platform>-<label>`.",
                  f"- `knowledge[]` in the result: at most {RESULT_KNOWLEDGE} facts the next executor would need (how to "
                  "reach a screen, which data works, a quirk of this build or device), never identifiers, codes or an "
                  "expected result. The tester accepts them at closure.", ""]
    else:
        lines += ["## Outputs", "",
                  f"- Result: `{order['result_path']}` (config/exec-result.schema.json), written after every case and at the end.",
                  f"- `knowledge[]` in the result: at most {RESULT_KNOWLEDGE} facts you had to find out that the next executor "
                  "would need (how to reach a screen, how an account signs in, which data works, a quirk of this build or "
                  "device), each with the case and a kind; never identifiers, codes or the expected result. The tester "
                  "accepts them at closure.",
                  "- Evidence: `screenshots/`, `a11y/`, `recordings/` named `<case>-<run_id>-<platform>-<label>` (the "
                  "`python3 qa.py device` commands name them); artifacts through `python3 qa.py collect` into "
                  "`artifacts/<case>/<platform>/`.", ""]
    lines += ["## Permissions", "", PERMISSIONS] + ([FRESH_INSTALL_PERMISSION.replace("<run>", run)]
                                                     if order.get("fresh_install") else []) + [""]
    limits = order["limits"]
    lines += ["## Limits", "",
              f"- {limits['minutes']} minutes, {limits['tool_calls']} tool calls, USD {limits['cost_usd']}, context "
              f"{limits['context_threshold_pct']:.0f}% or {limits['context_threshold_tokens']} tokens (rule 65).", ""]
    proxy = order.get("proxy") or {}
    if order.get("kind") == "cleanup":
        lines += ["## Session setup", ""] + _cleanup_setup(order) + [""]
        lines += ["## Cleanup", ""] + _cleanup_steps(order) + [""]
        return "\n".join(lines).replace("<run> --platform", f"{run} --platform").replace("<run> --account", f"{run} --account")
    targets = order.get("setup_targets", ["phone"]) if order["session_setup"] else []
    setup = ["- Not this batch: every target of this batch is set up in this run."] if not targets else []
    if "phone" in targets:
        setup += ["- Keep the screen awake: `python3 qa.py device stay-awake <run> --platform " + order["platform"] + " --on`.",
                  f"- Proxy ({proxy.get('method')}): " + (proxy.get("instructions") or "set by the superagent before the batch; "
                                                           "check it with python3 qa.py device network <run>."),
                  "- Baseline boot (gate 3) on the phone: `python3 qa.py device boot-check <run> --platform " + order["platform"]
                  + "`, then confirm the start or login screen in the accessibility tree."]
    if "simulator" in targets:
        setup += ["- Baseline boot (gate 3) on the simulator: `python3 qa.py device sim-boot-check <run>`, then open its "
                  "agent-device session and confirm the start or login screen."]
    lines += ["## Session setup", ""] + setup + [""]
    cleanup = ["- Not this batch: leave the app open on a neutral screen."] if not order["cleanup"] else [
        "- Restore every setting you changed (account preferences, debug menu, proxy) and confirm it "
        "(python3 qa.py device note ... --restored, python3 qa.py device proxy-confirm ... --restored).",
        "- `python3 qa.py device stay-awake <run> --platform " + order["platform"] + " --off`; close the agent-device session."]
    lines += ["## Cleanup", ""] + cleanup + [""]
    return "\n".join(lines).replace("<run> --platform", f"{run} --platform")


def _target_flag(entry: dict) -> tuple[str, str]:
    return (" on the simulator", " --target simulator") if entry.get("target") == "simulator" else ("", "")


def _cleanup_setup(order: dict) -> list[str]:
    platform, items = order["platform"], order["cleanup_items"]
    lines = ["- Keep the screen awake: `python3 qa.py device stay-awake <run> --platform " + platform + " --on`.",
             f"- Open the agent-device session `{order['agent_device_session']}` on the reserved device as in skill step 2 "
             f"(`agent-device open {order['app_id']} ... --session {order['agent_device_session']} --foreground`); no boot check."]
    if order.get("simulator") and any(e.get("target") == "simulator" for e in items["settings"] + items["accounts"]):
        lines.append(f"- Also the simulator session `{order['simulator']['agent_device_session']}`.")
    proxy = order.get("proxy") or {}
    if items["api_restores"]:
        lines.append(f"- Proxy ({proxy.get('method')}) for the API restore only: " + (
            proxy.get("instructions") or "set by the superagent; check it with python3 qa.py device network <run>."))
    return lines


def _cleanup_steps(order: dict) -> list[str]:
    from scripts import proxy_ctl
    platform, items = order["platform"], order["cleanup_items"]
    steps = []
    for entry in items["settings"]:
        where, flag = _target_flag(entry)
        if entry["key"].startswith("condition:"):
            steps.append(f"`{entry['key']}`{where}: `python3 qa.py device condition <run> --platform {platform} "
                         f"{entry['key'].split(':', 1)[1]} --restore{flag}` (before the run: {entry.get('before')}).")
        else:
            steps.append(f"`{entry['key']}`{where}: set it back to `{entry.get('before')}` (now `{entry.get('after')}`), then "
                         f"`python3 qa.py device note <run> --platform {platform} --key {entry['key']} --restored{flag}`.")
    for entry in items["accounts"]:
        where, flag = _target_flag(entry)
        if not entry.get("before") or entry["before"] == "unknown":
            steps.append(f"Account{where}: switched to {entry.get('after')} from an account outside the run's registry; "
                         "leave it and list `account` in `leftovers` (the tester signs the old account in).")
        else:
            steps.append(f"Account{where}: switched from {entry['before']} to {entry.get('after')} and not switched back. Sign "
                         f"{entry['before']} in as in qa-exec-mobile step 2 (`python3 qa.py device account <run> --platform "
                         f"{platform} --alias \"{entry['before']}\"`, one attempt; a stored password with `python3 qa.py "
                         f"device type-secret <run> --platform {platform} --alias \"{entry['before']}\"` into the focused "
                         "password field; for a one-time code request a new code first and use only a "
                         "mailbox message received after the request, typed with a delay between keys: references/auth.md "
                         f"step 3), check the account in the app, then `python3 qa.py device note <run> "
                         f"--platform {platform} --key account --restored{flag}`.")
    for entry in items["api_restores"]:
        text = (f"API restore of {entry['account']} (its state before the run's first write): with {entry['account']} "
                "signed in, turn the proxy on (Session setup), open a screen of the app that calls the API so a fresh session "
                f"token is captured, then `python3 qa.py api restore <run> --account \"{entry['account']}\" --platform "
                f"{platform}` (always with `--platform`: the gateway needs the platform's headers). PASS: reopen the screen "
                "and write the values you see in `restored`; BLOCKED or FAIL: `leftovers` with the printed reason.")
        if not entry["prepared"]:
            text += f" The restore test `{entry['test']}` is not prepared: list it in `leftovers` without running it."
        steps.append(text)
    proxy = order.get("proxy") or {}
    if proxy.get("instructions"):
        steps.append(f"Proxy off as its instructions say, then `python3 qa.py device proxy-confirm <run> --platform {platform} "
                     "--restored` (only when you turned it on in this batch or it is still on).")
    if proxy.get("method") == proxy_ctl.COMBINED and platform == "ios":
        steps.append("The iPhone's Wi-Fi proxy back to its value before the run, then `python3 qa.py device proxy-confirm "
                     "<run> --platform ios --channel system --restored`.")
    steps += [f"`python3 qa.py device stay-awake <run> --platform {platform} --off`.",
              "`agent-device close --session <name>` for every session you opened."]
    lines = [f"{n}. {step}" for n, step in enumerate(steps, 1)]
    if not (items["settings"] or items["accounts"] or items["api_restores"]):
        lines.insert(0, "- The run's records show nothing else to restore: check that the app shows the run account of the "
                        "platform and finish.")
    return lines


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


def parse_payload_request(text: str, run: dict) -> dict:
    """`<scenario>|<METHOD> <path with the query>|<the change>` from `exec api-order --payload` (build step 8): the API
    executor GETs the real response and writes payloads/mocked/<scenario>.json with one subtree changed."""
    from scripts import api_run, mock_payloads
    parts = [p.strip() for p in (text or "").split("|")]
    if len(parts) != 3 or not all(parts):
        raise HarnessError("--payload is \"<scenario>|<METHOD> <path>|<the change>\", e.g. \"items-empty|GET "
                           "/v1/items?lang=en|/data set to []\"")
    scenario = mock_payloads.scenario_ok(parts[0])
    method, _, path = parts[1].partition(" ")
    if method.upper() not in {"GET", "POST", "PUT", "PATCH", "DELETE"} or not path.startswith("/"):
        raise HarnessError(f"--payload {parts[1]!r}: the request is \"<METHOD> /path?query\"")
    platform = next((p for p in run["platforms"] if p not in {"api", "web"}), None)
    return {"scenario": scenario, "method": method.upper(), "path": path, "change": parts[2], "platform": platform,
            "test": f"automation/api/test_{api_run.slug(scenario)}_payload.py", "file": f"payloads/mocked/{scenario}.json"}


def write_api_order(run_dir: Path, root: Path = ROOT, case_ids: list[str] | None = None,
                    payloads: list[str] | None = None) -> dict:
    """orders/exec-api-b<n>.md and .json for the background API executor: the tests to write before the front batches
    (state checks, API setup, account restore), the pure API cases and the mocked payloads the superagent asks for
    (build step 8). Only facts of the batch (rule 54)."""
    from scripts import api_run
    run_dir = Path(run_dir)
    run, plan = _plan_and_run(run_dir, root)
    data = profile_mod.load(root)
    if not profile_mod.module_enabled(data, "api"):
        raise HarnessError("The api module is off: state checks stay UI only (rule 59) until it is enabled")
    environment = run.get("environment") or data.get("default_environment")
    api = data.get("api") or {}
    wanted = set(case_ids or [])
    unknown = sorted(wanted - {c["id"] for c in plan["cases"]})
    if unknown:
        raise HarnessError(f"not in plan.json: {', '.join(unknown)}")
    cases, accounts = [], set()
    for case in plan["cases"]:
        kinds = api_work(case)
        # A named case without API work is the Verifier's request for an independent end-state check (gate 8)
        end_state = not kinds and case["id"] in wanted
        if end_state:
            kinds = ["state"]
        if not kinds or (wanted and case["id"] not in wanted):
            continue
        front = [p for p in run["platforms"] if p in case["platforms"] and p != "api"]
        per_platform = {p: account_of(run, case, p) for p in front}
        accounts |= {a for a in per_platform.values() if a}
        cases.append({"id": case["id"], "title": case["title"], "kinds": kinds, "platforms": front, "accounts": per_platform,
                      "setup": case.get("setup"), "state_check": case.get("state_check"), "expected": case["expected"],
                      "basis": case["basis"], "steps": case["steps"], "end_state": end_state,
                      "tests": {k: api_run.test_path(run_dir, case["id"], k).relative_to(run_dir).as_posix() for k in kinds}})
    requested = [parse_payload_request(item, run) for item in payloads or []]
    if not cases and not requested:
        raise HarnessError("No case of the plan needs the API executor (no ui+state, API setup or api platform) and no "
                           "--payload was asked for")
    written = [int(m.group(1)) for p in (run_dir / "orders").glob("exec-api-b*.json")
               if (m := re.fullmatch(r"exec-api-b(\d+)\.json", p.name))]
    number = 1 + max([b["number"] for b in run.get("batches", []) if b["executor"] == "exec-api"] + written + [0])
    batch_id = f"api-b{number}"
    result_path = f"results/exec-api-b{number}.json"
    order = {"schema_version": 1, "run_id": run["run_id"], "batch_id": batch_id, "batch": number, "executor": "exec-api",
             "platform": "api", "environment": environment, "base_url": (api.get("base_urls") or {}).get(environment),
             "static_headers": sorted((api.get("headers") or {}).keys()),
             "platform_headers": {p: sorted(h.keys()) for p, h in (api.get("platform_headers") or {}).items()},
             "openapi": api.get("openapi"), "writes": api_run.consented_writes(run), "cases": cases,
             "restore": {a: api_run.test_path(run_dir, None, "restore", a).relative_to(run_dir).as_posix() for a in sorted(accounts)},
             "result_path": result_path, "run_path": _run_path(run_dir, root), "payloads": requested,
             "limits": {"minutes": 30, "tool_calls": 40 + 25 * len(cases) + 15 * len(requested), "cost_usd": 3.0,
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
        if case.get("end_state"):
            lines.append("- Independent end-state check (gate 8), requested by the Verifier: the case ran with UI evidence "
                         "only. Write a GET-only state test that reads the server state its expected result implies on the "
                         "same account, run it once per platform with `python3 qa.py api check <run> --case "
                         f"{case['id']} --platform <platform>` and report the record path in the result.")
        if "setup" in case["kinds"]:
            lines.append(f"- Setup: {case['setup']}")
        lines += [f"- Expected (UI): {case['expected']}",
                  "- Tests: " + ", ".join(f"{k} `{p}`" for k, p in case["tests"].items()), ""]
    for item in order.get("payloads") or []:
        write = (f"- Write `{item['test']}`: GET the real response with the `api` fixture and pass it to the `mock_payload` "
                 f"fixture with one JSON pointer and the new value (`mock_payload(\"{item['scenario']}\", base=..., "
                 "pointer=..., value=...)`); the type of the value stays, a contract change needs `shape_change` with why.")
        run_it = (f"- Run it with `python3 qa.py api run {run} {item['test']} --kind payload --case {item['scenario']} "
                  f"--platform {item['platform']}`; it writes `{item['file']}` and its meta file. Report it in `prepared[]` "
                  f"(kind payload, scenario {item['scenario']}, payload `{item['file']}`).")
        lines += [f"### Mocked payload {item['scenario']} (skill qa-mocks)", "",
                  f"- Real response: {item['method']} {item['path']}; change: {item['change']}.", write, run_it, ""]
    lines += ["## Accounts", ""] + ([f"- {alias}: restore test `{path}` (the account's state before the run's first write)"
                                    for alias, path in order["restore"].items()] or ["- None."]) + [""]
    lines += ["## Outputs", "", f"- Result: `{order['result_path']}` (config/exec-result.schema.json, `prepared[]` for every test).",
              "- Tests in `automation/api/` of the run folder; sanitized bodies in `payloads/real/`, mocked payloads in `payloads/mocked/` (written by the fixture); no file outside the run folder.", ""]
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
    if batch["status"] in FINISHED:
        raise HarnessError(f"Batch {batch_id} is {batch['status']} (its result is merged); nothing to finalize")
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
    if order.get("kind") == "cleanup":
        return _finalize_cleanup(run_dir, run, order, result, reason, path, root)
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


def _finalize_cleanup(run_dir: Path, run: dict, order: dict, result: dict, reason: str, path: Path, root: Path) -> dict:
    """An interrupted cleanup-only batch: whatever the records still show as open becomes a leftover for the tester."""
    session = devices.load_session(run_dir, order["platform"], root)
    items = cleanup_items(run_dir, run, session, order["platform"], root)
    result.update(kind="cleanup", cases=[], returned=[])
    block = result.setdefault("cleanup", {"restored": [], "leftovers": []})
    seen = {(i["key"], i.get("target", "phone")) for i in block["restored"] + block["leftovers"]}
    open_ = [dict({"key": e["key"], "before": e.get("before"), "now": e.get("after")}, **({"target": e["target"]} if e.get("target") else {}))
             for e in items["settings"]]
    open_ += [dict({"key": "account", "before": e.get("before"), "now": e.get("after")}, **({"target": e["target"]} if e.get("target") else {}))
              for e in items["accounts"]]
    open_ += [{"key": f"api_restore:{e['account']}", "before": None, "now": None} for e in items["api_restores"]]
    if session["proxy"].get("status") in {"set", "restore_pending"}:
        open_.append({"key": "proxy", "before": session["proxy"].get("before"), "now": session["proxy"].get("after")})
    system = session["proxy"].get("system_proxy") or {}
    if system.get("status") in {"set", "restore_pending"}:
        open_.append({"key": "system_proxy", "before": system.get("before"), "now": system.get("after")})
    for item in open_:
        if (item["key"], item.get("target", "phone")) not in seen:
            block["leftovers"].append(dict(item, why=reason))
    errors = validate(result, read_json(Path(root) / "config/exec-result.schema.json"))
    if errors:
        raise HarnessError("finalised cleanup result is invalid: " + "; ".join(errors[:5]))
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
                         "batches": [f"{b['id']} {b['executor']}{' cleanup' if b.get('kind') == 'cleanup' else ''} {b['status']}"
                                     for b in batches]}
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
    if batch is None or not batch.get("order") or batch.get("kind") == "cleanup":
        return []  # a cleanup-only batch has no cases
    order = read_json(run_dir / batch["order"].replace(".md", ".json"))
    critical = {c["id"]: c for c in order["cases"] if c["critical"]}
    index = results_index(run_dir, root)
    return [f"{case_id} ({critical[case_id]['priority']}): {index[(case_id, batch['platform'])].get('observed') or 'FAIL'}"
            for case_id in critical if index.get((case_id, batch["platform"]), {}).get("status") == "FAIL"]


def minutes_between(start: str, end: str) -> float:
    return max(0.0, (parse_iso(end) - parse_iso(start)).total_seconds() / 60)


def order_json(run_dir: Path, order_md: str) -> dict:
    return json.loads((Path(run_dir) / order_md.replace(".md", ".json")).read_text(encoding="utf-8"))
