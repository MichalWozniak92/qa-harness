"""Run folders: qa.py start creates a private (0700) run folder with every state file and directory.

Layout follows brief section 7. Only qa.py state changes the state files afterwards (rule 61).
"""
from __future__ import annotations

import json
import os
import secrets
from pathlib import Path

from scripts import profile as profile_mod
from scripts.common import ROOT, HarnessError, dumps, iso, now_utc, read_json

RUN_DIRS = [
    "proposals", "requests", "source/attachments", "source/raw", "artifacts", "testcases", "automation",
    "orders", "results", "junit", "design/figma", "design/app", "design/compare", "screenshots",
    "recordings", "traces", "logs", "a11y", "payloads/real", "payloads/mocked", "payloads/contracts",
    "proxy/ios", "proxy/android", "tracker-handoff", "tracker-attachments", "defect-handoff", "private",
]
STATE_FILES = ["run.json", "plan.json", "run-results.json", "created-records.jsonl", "risk-acceptance.json"]
TASK_MODES = {"lite", "full", "retest", "regression", "automation"}
EXPLORE_DIR = "explore"  # ticketless explore runs live in <artifact_root>/explore/<run_id>/ (exploration P1)
FULL_BUDGET_FACTOR = 1.5  # decision 2026-11-29: run_budget is the lite budget; full adds a second Requirements look


def new_run_id() -> str:
    return now_utc().strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(2)


def artifact_root(root: Path, data: dict) -> Path:
    path = (Path(root) / data["artifact_root"]).resolve()
    if not path.is_relative_to(Path(root).resolve()):
        raise HarnessError("artifact_root must stay inside the harness folder")
    return path


def _steps(root: Path, kind: str, skipped: list[str] = (), note: str = "", now: str | None = None) -> list[dict]:
    template = read_json(Path(root) / "config/run-steps.json")["kinds"][kind]
    steps = []
    for step in template:
        if step["id"] in skipped:
            steps.append(dict(step, status="skipped", started_at=now, finished_at=now, outputs=[], note=note))
        else:
            steps.append(dict(step, status="pending", started_at=None, finished_at=None, outputs=[]))
    return steps


def harness_version(root: Path) -> str:
    path = Path(root) / "VERSION"
    return path.read_text(encoding="utf-8").strip() if path.is_file() else "unknown"


def active_runs(root: Path, data: dict) -> list[Path]:
    base = artifact_root(root, data)
    found = []
    for run_json in sorted(base.glob("*/*/run.json")) + sorted(base.glob("*/run.json")):
        try:
            if json.loads(run_json.read_text(encoding="utf-8")).get("status") in {"active", "paused"}:
                found.append(run_json.parent)
        except (OSError, json.JSONDecodeError):
            continue
    return found


def render_plan_view(plan: dict, issue: str | None) -> str:
    """Markdown view of plan.json for the tester. Generated, never edited by hand."""
    lines = [f"# Test plan: {issue or plan['run_id']}", "", "Generated from plan.json by qa.py; do not edit.", "",
             f"- Level: {plan['level']}", f"- Status: {plan['status']}",
             f"- Estimate: {plan.get('estimate_minutes') or 'not estimated'} min"
             + (f" (time box {plan['time_box_minutes']} min)" if plan.get("time_box_minutes") else "")
             + "; agent execution time on the devices (executors and their checks), not the tester's manual pace", ""]
    charters = plan.get("charters") or []
    if not plan["cases"]:
        lines += ["No scripted cases: the plan explores through its charters only.", ""] if charters else \
                 ["No cases yet: the Planner has not proposed a plan.", ""]
    else:
        lines += ["| ID | Title | Priority | Technique | Basis | Platforms | Automation | Executor | Status |",
                  "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
        for case in plan["cases"]:
            lines.append(f"| {case['id']} | {case['title']} | {case['priority']} | {case['technique']} | {case['basis']} | "
                         f"{', '.join(case['platforms'])} | {case['automation']} | {case['executor']} | {case.get('status') or '-'} |")
        lines.append("")
    if charters:  # a charter-only plan said "No cases yet" in the step 7 demo while its charter waited for acceptance
        lines += ["## Exploratory charters", ""]
        for charter in charters:
            lines += [f"### {charter['id']}: {charter['area']} ({charter['time_box_minutes']} min"
                      + (f", {charter['executor']}" if charter.get("executor") else "") + ")", "",
                      f"- Goal: {charter['goal']}"]
            lines += [f"- Data: {charter['data']}"] if charter.get("data") else []
            lines += [f"- Accounts: {', '.join(charter['accounts'])}"] if charter.get("accounts") else []
            lines += ["- Hypotheses:"] + [f"  {n}. {h['text']}" + (f" (source: {h['source']})" if h.get("source") else "")
                                          for n, h in enumerate(charter["hypotheses"], 1)]
            lines.append("")
    lines += ["## Open risks", ""]
    from scripts.verification import cut_case_risk  # one wording for the plan view and run-results.json (rule 21)
    cut = plan.get("cut_cases") or []
    lines += [f"- {cut_case_risk(c)}" for c in cut] or ["- None recorded."]
    return "\n".join(lines) + "\n"


def _write_new(path: Path, text: str) -> None:
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as handle:
        handle.write(text)


def create_run(root: Path = ROOT, issue: str | None = None, mode: str = "lite", environment: str | None = None,
               platforms: list[str] | None = None, parent_run_id: str | None = None, allow_parallel: bool = False,
               refresh: bool = False) -> Path:
    """`refresh` (discovery only, /qa-init --refresh): the steps a refresh never uses start as skipped, so the run
    closes once the refresh has marked its own steps done or skipped (decision 2026-12-03, 0.5.8)."""
    root = Path(root)
    data = profile_mod.load(root)
    config = read_json(root / "config/run-steps.json")
    kinds = config["modes"]
    if mode not in kinds:
        raise HarnessError(f"Unknown mode {mode!r}; choose one of {', '.join(kinds)}")
    kind = kinds[mode]
    if refresh and kind != "discovery":
        raise HarnessError("--refresh belongs to a discovery run (/qa-init --refresh)")
    if kind != "discovery":
        if not data["ai_policy"].get("confirmed"):
            raise HarnessError("The client's AI and data policy is not confirmed in the profile; finish /qa-init first (rule 25)")
        if kind == "explore":
            if issue is not None:
                raise HarnessError("An explore run has no issue key: start it with qa.py start --mode explore")
        elif issue is None:
            raise HarnessError(f"Mode {mode} needs an issue key")
        else:
            issue = profile_mod.issue_key(issue, data)
    if (mode in TASK_MODES or kind == "explore") and any(value is None for value in data["run_budget"].values()):
        raise HarnessError("run_budget (tokens, cost_usd, minutes) is not set in the profile (rule 44)")
    if mode == "retest" and not parent_run_id:
        raise HarnessError("A retest needs --parent <run_id> of the run that found the defect")
    environment = profile_mod.check_environment(environment, data)
    available = profile_mod.platforms(data)
    selected = list(dict.fromkeys(platforms or available))
    for name in selected:
        if name not in available:
            raise HarnessError(f"Platform {name} is not enabled by the profile modules; enabled: {', '.join(available) or 'none'}")
    if issue and not allow_parallel:
        for run in active_runs(root, data):
            if json.loads((run / "run.json").read_text(encoding="utf-8")).get("issue") == issue:
                raise HarnessError(f"{issue} already has an active run at {run}; resume it or stop it with qa.py state status")
    if kind == "explore" and not allow_parallel:
        for run in active_runs(root, data):
            other = json.loads((run / "run.json").read_text(encoding="utf-8"))
            if other.get("kind") == "explore" and other.get("trigger", "attended") == "attended":
                raise HarnessError(f"An attended explore run is already active at {run}; resume it, close it with "
                                   "qa.py state status, or pass --parallel")

    run_id = new_run_id()
    base = artifact_root(root, data)
    if kind == "discovery":
        run_dir = base / "discovery" / run_id
    elif kind == "explore":
        run_dir = base / EXPLORE_DIR / run_id
    elif mode == "retest":
        run_dir = base / f"task-{issue}" / f"retest_{parent_run_id}_{run_id}"
    else:
        run_dir = base / f"task-{issue}" / run_id
    old_umask = os.umask(0o077)
    try:
        run_dir.mkdir(parents=True, mode=0o700, exist_ok=False)
        for folder in RUN_DIRS:
            (run_dir / folder).mkdir(parents=True, mode=0o700, exist_ok=True)
        now = iso()
        limits = dict(data["run_budget"])
        if kind == "explore" and (data.get("explore") or {}).get("budget"):  # exploration P2: the attended explore budget
            limits = dict(data["explore"]["budget"])
        if mode == "full":
            limits = {"tokens": int(limits["tokens"] * FULL_BUDGET_FACTOR),
                      "cost_usd": round(float(limits["cost_usd"]) * FULL_BUDGET_FACTOR, 2),
                      "minutes": int(limits["minutes"] * FULL_BUDGET_FACTOR)}
        run = {
            "schema_version": 1, "revision": 1, "run_id": run_id, "kind": kind, "mode": mode, "issue": issue,
            "parent_run_id": parent_run_id, "harness_version": harness_version(root), "created_at": now, "updated_at": now,
            "status": "active", "environment": environment, "platforms": selected, "modules": data["modules"],
            "steps": _steps(root, kind, config.get("refresh_skipped", []) if refresh else (),
                            "not part of /qa-init --refresh", now), "consents": [],
            "budget": {"limits": dict(limits), "usage": {"tokens": 0, "cost_usd": 0.0, "minutes": 0.0, "measured_at": None},
                       "exceeded": []},
            "first_failure": None, "external_writes": [], "locks": [], "failed_fixes": 0, "sessions": [], "merges": [],
        }
        if kind == "explore":
            run["trigger"] = "attended"
        plan = {"schema_version": 1, "revision": 1, "run_id": run_id, "issue": issue,
                "level": "full" if mode == "full" else "lite", "status": "empty", "accepted_by": None, "accepted_at": None,
                "time_box_minutes": None, "estimate_minutes": None, "estimate_basis": "", "risks": [], "cases": [], "cut_cases": []}
        results = {"schema_version": 2, "revision": 1, "run_id": run_id, "issue": issue, "scope": "Not yet assessed",
                   "test_plan": f"task-{issue}-test-plan.md" if issue else None, "requirements": [], "context": [],
                   "timing": {"actual": "Not recorded", "estimated": "Not recorded"}, "limitations": [], "open_risks": [],
                   "scenarios": []}
        _write_new(run_dir / "run.json", dumps(run))
        _write_new(run_dir / "plan.json", dumps(plan))
        _write_new(run_dir / "run-results.json", dumps(results))
        _write_new(run_dir / "created-records.jsonl", "")
        _write_new(run_dir / "risk-acceptance.json", dumps({"schema_version": 1, "revision": 1, "acceptances": []}))
        _write_new(run_dir / "usage.json", dumps({"run_id": run_id, "measured_at": None, "roles": {}, "totals": {}}))
        if issue:
            _write_new(run_dir / f"task-{issue}-test-plan.md", render_plan_view(plan, issue))
    finally:
        os.umask(old_umask)
    from scripts import state  # validate what was written with the same code that guards later writes
    for name in ("run.json", "plan.json", "run-results.json", "risk-acceptance.json"):
        state.load(run_dir, name)
    return run_dir


def resolve_run(root: Path, ref: str) -> Path:
    """Accept a run folder path, a run ID or an issue key (latest run of that issue)."""
    candidate = Path(ref)
    if (candidate / "run.json").is_file():
        return candidate.resolve()
    data = profile_mod.load(root, require_project=False)
    base = artifact_root(root, data)
    matches = sorted(p.parent for p in base.glob("**/run.json") if p.parent.name == ref or p.parent.name.endswith("_" + ref))
    if not matches:
        matches = sorted((p.parent for p in base.glob(f"task-{ref}/*/run.json")),
                         key=lambda p: (p.name.split("_")[-1][:16], (p / "run.json").stat().st_ctime_ns))
    if not matches:
        raise HarnessError(f"No run found for {ref!r}")
    return matches[-1].resolve()
