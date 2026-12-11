"""qa.py state: the only writer of run state files (rule 61).

Roles write proposals (proposals/), executor results (results/) and requests (requests/) in the run
folder. The superagent calls qa.py state, which validates them against the schemas, merges them into
run.json, plan.json, run-results.json, created-records.jsonl and risk-acceptance.json, bumps the
revision and records the merge. A per-run file lock serialises concurrent calls (for example qa.py stop
from a second terminal).
"""
from __future__ import annotations

import contextlib
import fcntl
import json
from pathlib import Path

from scripts.common import ROOT, HarnessError, dumps, iso, parse_iso, read_json, write_json_atomic, write_text_atomic
from scripts.jsonschema_lite import validate

SCHEMAS = {
    "run.json": "config/run.schema.json",
    "plan.json": "config/plan.schema.json",
    "run-results.json": "config/run-results.schema.json",
    "risk-acceptance.json": "config/risk-acceptance.schema.json",
}
RECORD_SCHEMA = "config/created-records.schema.json"
STEP_STATUSES = {"pending", "in_progress", "done", "skipped", "failed", "blocked"}
RUN_STATUSES = {"active", "paused", "stopped", "closed"}
FINAL_STEP = {"done", "skipped", "failed"}


def schema(name: str, root: Path = ROOT) -> dict:
    return read_json(Path(root) / name)


def check(data, schema_path: str, label: str, root: Path = ROOT) -> None:
    errors = validate(data, schema(schema_path, root))
    if errors:
        raise HarnessError(f"{label} is invalid:\n  " + "\n  ".join(errors[:20]))


def load(run_dir: Path, name: str, root: Path = ROOT) -> dict:
    data = read_json(Path(run_dir) / name)
    check(data, SCHEMAS[name], name, root)
    return data


def save(run_dir: Path, name: str, data: dict, root: Path = ROOT) -> None:
    data["revision"] = data.get("revision", 0) + 1
    if name == "run.json":
        data["updated_at"] = iso()
    check(data, SCHEMAS[name], name, root)
    write_json_atomic(Path(run_dir) / name, data)


@contextlib.contextmanager
def locked(run_dir: Path):
    lock = Path(run_dir) / ".state.lock"
    with open(lock, "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _run(run_dir: Path, root: Path):
    return load(run_dir, "run.json", root)


# --- run.json operations -------------------------------------------------------------------------

def set_step(run_dir: Path, step_id: str, status: str, note: str | None = None, output: str | None = None,
             root: Path = ROOT) -> dict:
    if status not in STEP_STATUSES:
        raise HarnessError(f"Step status must be one of {sorted(STEP_STATUSES)}")
    with locked(run_dir):
        run = _run(run_dir, root)
        step = next((s for s in run["steps"] if s["id"] == step_id), None)
        if step is None:
            raise HarnessError(f"Unknown step {step_id!r}; steps: {', '.join(s['id'] for s in run['steps'])}")
        now = iso()
        if status == "in_progress" and not step.get("started_at"):
            step["started_at"] = now
        if status in FINAL_STEP:
            step["started_at"] = step.get("started_at") or now
            step["finished_at"] = now
        step["status"] = status
        if note:
            step["note"] = note
        if output:
            step.setdefault("outputs", []).append(output)
        if run.get("status") in {"active", "paused"} and run_finished(run, step_id):
            # the run ends with its close step: a later run of the ticket can start, and the run's consents stop
            # counting for the guard (decision 2026-12-03: two closed tickets stayed active); a kind without a close
            # step (discovery, review, static) ends when every step is done or skipped (0.5.8)
            run["status"] = "closed"
        save(run_dir, "run.json", run, root)
        return step


def run_finished(run: dict, changed: str) -> bool:
    """A run with a close step ends when that step is set done (a reopened run stays open while other steps change);
    a run without one when every step is done or skipped."""
    steps = run.get("steps", [])
    close = next((s for s in steps if s["id"] == "close"), None)
    if close is not None:
        return changed == "close" and close["status"] == "done"
    return bool(steps) and all(s["status"] in {"done", "skipped"} for s in steps)


def set_status(run_dir: Path, status: str, root: Path = ROOT) -> None:
    if status not in RUN_STATUSES:
        raise HarnessError(f"Run status must be one of {sorted(RUN_STATUSES)}")
    with locked(run_dir):
        run = _run(run_dir, root)
        run["status"] = status
        save(run_dir, "run.json", run, root)


def add_consent(run_dir: Path, action: str, scope: str, granted_by: str, note: str | None = None, root: Path = ROOT) -> dict:
    with locked(run_dir):
        run = _run(run_dir, root)
        entry = {"id": f"C{len(run['consents']) + 1}", "action": action, "scope": scope, "granted_by": granted_by,
                 "granted_at": iso()}
        if note:
            entry["note"] = note
        run["consents"].append(entry)
        save(run_dir, "run.json", run, root)
        return entry


def has_consent(run: dict, action: str) -> bool:
    return any(c["action"] == action for c in run.get("consents", []))


VARIANT_C_CONSENT = "explore-variant-c"


def set_explore_scope(run_dir: Path, scope: dict, root: Path = ROOT) -> dict:
    """An explore run's scope (exploration P2, design 7.4): the variant the tester chose at session start and the smoke
    preset. Variant C (the agent chooses, no list acceptance) needs the tester's recorded consent; the scope is fixed
    once the plan is accepted."""
    with locked(run_dir):
        run = _run(run_dir, root)
        if run.get("kind") != "explore":
            raise HarnessError("The scope with a variant belongs to an explore run (python3 qa.py start --mode explore)")
        if load(run_dir, "plan.json", root)["status"] == "accepted":
            raise HarnessError("The plan is accepted: the variant and the preset are fixed for this run; start a new "
                               "explore run for another variant")
        if scope["variant"] == "C" and not has_consent(run, VARIANT_C_CONSENT):
            raise HarnessError("Variant C is the tester's decision for this run: record it first with python3 qa.py state "
                               f"consent <run> --action {VARIANT_C_CONSENT} --scope \"variant C for this run\" --by <tester>")
        run["explore"] = dict(scope, at=iso())
        save(run_dir, "run.json", run, root)
        return run["explore"]


def external_write(run_dir: Path, key: str, system: str | None = None, action: str | None = None,
                   target: str | None = None, status: str = "planned", result: str | None = None,
                   root: Path = ROOT) -> dict:
    """Record a write outside the harness before it runs, then its outcome (rule 60). Planning is idempotent."""
    with locked(run_dir):
        run = _run(run_dir, root)
        entry = next((w for w in run["external_writes"] if w["key"] == key), None)
        if entry is None:
            if status != "planned":
                raise HarnessError(f"External write {key!r} was never planned; plan it before running it (rule 60)")
            if not (system and action and target):
                raise HarnessError("Planning an external write needs --system, --action and --target")
            entry = {"key": key, "system": system, "action": action, "target": target, "status": "planned",
                     "planned_at": iso(), "done_at": None}
            run["external_writes"].append(entry)
        elif status != "planned":
            entry["status"] = status
            entry["done_at"] = iso()
            if result:
                entry["result"] = result
        save(run_dir, "run.json", run, root)
        return entry


def _all_active_locks(root: Path, run_dir: Path) -> list[tuple[Path, dict]]:
    base = Path(run_dir).resolve().parents[1]  # <artifact_root>/<task-KEY|discovery>/<run>
    found = []
    for run_json in base.glob("**/run.json"):
        try:
            data = json.loads(run_json.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if data.get("status") in {"active", "paused"}:
            found += [(run_json.parent, lock) for lock in data.get("locks", [])]
    return found


def lock_resource(run_dir: Path, resource: str, kind: str, holder: str, root: Path = ROOT) -> dict:
    for other, lock in _all_active_locks(root, run_dir):
        if lock["resource"] == resource and (other.resolve() != Path(run_dir).resolve() or lock["holder"] != holder):
            raise HarnessError(f"{resource} is locked by {lock['holder']} in run {other.name}")
    with locked(run_dir):
        run = _run(run_dir, root)
        entry = {"resource": resource, "kind": kind, "holder": holder, "since": iso()}
        if not any(l["resource"] == resource for l in run["locks"]):
            run["locks"].append(entry)
            save(run_dir, "run.json", run, root)
        return entry


def assign_account(run_dir: Path, platform: str, alias: str, root: Path = ROOT) -> dict:
    """The test account a platform uses in this run (orders carry it; API checks borrow its token)."""
    with locked(run_dir):
        run = _run(run_dir, root)
        if platform not in run.get("platforms", []):
            raise HarnessError(f"{platform} is not a platform of this run")
        run.setdefault("accounts", {})[platform] = alias
        save(run_dir, "run.json", run, root)
        return run["accounts"]


def add_tester_note(run_dir: Path, text: str, by: str, platform: str | None = None, root: Path = ROOT) -> list[dict]:
    """A fact the tester gives during the run (a discount code, a store, a switch) that every later executor order of the
    platform (all platforms without one) carries as a note, also the orders `exec drive` writes without --note
    (decision 2026-12-03). Never an account identifier or a one-time code (rule 9)."""
    from scripts import account_mask
    text = (text or "").strip()
    if not text:
        raise HarnessError("A tester note needs text")
    if account_mask.contains(text, account_mask.load(root)):
        raise HarnessError("A tester note names a test account by its alias, never by its identifier or password (rule 9)")
    if account_mask.mask_codes(text)[1]:
        raise HarnessError("A tester note never holds a one-time code (rule 9)")
    with locked(run_dir):
        run = _run(run_dir, root)
        if platform and platform not in run.get("platforms", []):
            raise HarnessError(f"{platform} is not a platform of this run")
        entry = {"text": text, "by": by, "at": iso()}
        if platform:
            entry["platform"] = platform
        run.setdefault("tester_notes", []).append(entry)
        save(run_dir, "run.json", run, root)
        return run["tester_notes"]


def unlock_resource(run_dir: Path, resource: str, root: Path = ROOT) -> None:
    with locked(run_dir):
        run = _run(run_dir, root)
        run["locks"] = [l for l in run["locks"] if l["resource"] != resource]
        save(run_dir, "run.json", run, root)


def add_session(run_dir: Path, role: str, session_id: str, kind: str, transcript: str | None = None,
                root: Path = ROOT) -> None:
    with locked(run_dir):
        run = _run(run_dir, root)
        if not any(s["session_id"] == session_id for s in run["sessions"]):
            entry = {"role": role, "session_id": session_id, "kind": kind, "started_at": iso()}
            if transcript:
                entry["transcript"] = transcript
            run["sessions"].append(entry)
            save(run_dir, "run.json", run, root)


def failed_fix(run_dir: Path, root: Path = ROOT) -> int:
    """Count failed fix attempts; at two, the superagent stops and proposes /clear with a better prompt (rule 34)."""
    with locked(run_dir):
        run = _run(run_dir, root)
        run["failed_fixes"] += 1
        save(run_dir, "run.json", run, root)
        return run["failed_fixes"]


def set_budget_usage(run_dir: Path, usage: dict, root: Path = ROOT) -> list[str]:
    with locked(run_dir):
        run = _run(run_dir, root)
        run["budget"]["usage"] = usage
        limits = run["budget"]["limits"]
        exceeded = [k for k in ("tokens", "cost_usd", "minutes") if limits.get(k) is not None and usage[k] > limits[k]]
        run["budget"]["exceeded"] = exceeded
        save(run_dir, "run.json", run, root)
        return exceeded


def set_sizes(run_dir: Path, sizes: dict, root: Path = ROOT) -> dict:
    """Record sizes such as raw JSON and ticket.md bytes, so the saving of the filter is visible (brief section 7)."""
    with locked(run_dir):
        run = _run(run_dir, root)
        run.setdefault("sizes", {}).update({k: int(v) for k, v in sizes.items()})
        save(run_dir, "run.json", run, root)
        return run["sizes"]


# --- created-records.jsonl -----------------------------------------------------------------------

def read_records(run_dir: Path, root: Path = ROOT) -> list[dict]:
    path = Path(run_dir) / "created-records.jsonl"
    records = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.strip():
            record = json.loads(line)
            check(record, RECORD_SCHEMA, f"created-records.jsonl line {number}", root)
            records.append(record)
    return records


def record(run_dir: Path, fields: dict, root: Path = ROOT) -> dict:
    """Add or update a created record by its idempotency key (rule 60)."""
    with locked(run_dir):
        run = _run(run_dir, root)
        records = read_records(run_dir, root)
        existing = next((r for r in records if r["key"] == fields["key"]), None)
        if existing is None:
            entry = {"marker": f"qa-{run['run_id']}", "created_at": iso(), "state": "planned", "cleanup": "pending",
                     "cleanup_at": None, "id": None}
            entry.update({k: v for k, v in fields.items() if v is not None})
            records.append(entry)
        else:
            entry = existing
            entry.update({k: v for k, v in fields.items() if v is not None})
            if fields.get("cleanup") and fields["cleanup"] != "pending":
                entry["cleanup_at"] = iso()
        for item in records:
            check(item, RECORD_SCHEMA, "created record", root)
        write_text_atomic(Path(run_dir) / "created-records.jsonl", "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records))
        return entry


# --- risk acceptance -----------------------------------------------------------------------------

def accept_risk(run_dir: Path, risk: str, cases: list[str], platforms: list[str], accepted_by: str, link: str,
                root: Path = ROOT) -> dict:
    with locked(run_dir):
        data = load(run_dir, "risk-acceptance.json", root)
        entry = {"risk": risk, "scope": {"cases": cases, "platforms": platforms}, "accepted_by": accepted_by,
                 "accepted_at": iso(), "link": link}
        data["acceptances"].append(entry)
        save(run_dir, "risk-acceptance.json", data, root)
        return entry


# --- plan ----------------------------------------------------------------------------------------

def _plan_view(run_dir: Path, plan: dict, run: dict) -> None:
    from scripts.run_folder import render_plan_view
    if run.get("issue"):
        write_text_atomic(Path(run_dir) / f"task-{run['issue']}-test-plan.md", render_plan_view(plan, run["issue"]))


def _check_charters(plan: dict, run: dict, root: Path) -> None:
    """Exploration P2 at plan acceptance: a charter's critical_path names one of the profile's critical paths (the
    coverage ages paths by it), and its allowed_actions lift only listed forbidden actions and only where the tester
    reviews the list (never in variant C)."""
    from scripts import profile as profile_mod
    charters = plan.get("charters") or []
    if not charters:
        return
    data = profile_mod.load(root)
    paths = [p["path"] for p in data.get("critical_paths") or []]
    forbidden = list((data.get("explore") or {}).get("forbidden_actions") or [])
    variant = (run.get("explore") or {}).get("variant")
    problems = []
    for charter in charters:
        if charter.get("critical_path") and charter["critical_path"] not in paths:
            problems.append(f"{charter['id']}: critical_path {charter['critical_path']!r} is not a critical path of the "
                            f"profile; use one of: {'; '.join(paths) or 'none (the profile lists no critical paths)'}")
        allowed = charter.get("allowed_actions") or []
        unknown = [a for a in allowed if a not in forbidden]
        if unknown:
            problems.append(f"{charter['id']}: allowed_actions {', '.join(unknown)} are not forbidden actions of the "
                            "profile (explore.forbidden_actions)")
        if allowed and variant == "C":
            problems.append(f"{charter['id']}: allowed_actions need the tester's review of the charter: not in variant C")
    if problems:
        raise HarnessError("The plan's charters cannot be accepted:\n  " + "\n  ".join(problems))


def accept_plan(run_dir: Path, accepted_by: str, root: Path = ROOT) -> dict:
    """Gate 4: the tester accepts the proposed plan. Settings make this command ask for confirmation."""
    with locked(run_dir):
        run = _run(run_dir, root)
        plan = load(run_dir, "plan.json", root)
        if plan["status"] != "proposed":
            raise HarnessError(f"Only a proposed plan can be accepted; plan status is {plan['status']}")
        if run.get("kind") == "explore":  # exploration P2: the variant decides who accepts the charters
            if not run.get("explore"):
                raise HarnessError("Choose the variant first: python3 qa.py explore scope <run> --variant A|B|C --by <tester>")
            plan["variant"] = run["explore"]["variant"]
        _check_charters(plan, run, root)
        from scripts.validate_testcases import expected_changes
        accepted_at = iso()
        # rule 63: an updated case whose expected result changes without a registry change of the run is the tester's
        # decision; accepting the plan in which the change is shown is that decision (0.5.10)
        changed = expected_changes(run_dir, plan, root)
        plan.update(status="accepted", accepted_by=accepted_by, accepted_at=accepted_at,
                    expected_changes_accepted=[{"id": cid, "by": accepted_by, "at": accepted_at} for cid in changed])
        save(run_dir, "plan.json", plan, root)
        _plan_view(run_dir, plan, run)
        registry = _apply_requirements(run_dir, run, accepted_by, root)
        if registry["changes"]:
            save(run_dir, "run.json", run, root)
        plan["registry"] = registry
        return plan


def accept_requirements(run_dir: Path, accepted_by: str, root: Path = ROOT) -> dict:
    """Review mode: the tester accepts the pending registry entries without a plan."""
    with locked(run_dir):
        run = _run(run_dir, root)
        report = _apply_requirements(run_dir, run, accepted_by, root)
        if not report["files"]:
            raise HarnessError("No pending requirements in this run; merge a requirements proposal first")
        save(run_dir, "run.json", run, root)
        return report


def _stage_requirements(run_dir: Path, proposal: dict, root: Path) -> tuple[str, str]:
    from scripts import requirements_registry as registry
    payload = proposal["payload"]
    registry.check(payload, root, "requirements proposal")
    folder = Path(run_dir) / "requirements-pending"
    folder.mkdir(mode=0o700, exist_ok=True)
    target = folder / f"{payload['source_key']}.json"
    write_text_atomic(target, dumps(payload))
    return f"requirements-pending/{target.name}", registry.pending_sha(target)


def _apply_requirements(run_dir: Path, run: dict, accepted_by: str, root: Path) -> dict:
    """Write pending registry documents whose content still matches the merged proposal (tamper check)."""
    from scripts import requirements_registry as registry
    folder = Path(run_dir) / "requirements-pending"
    pending = sorted(folder.glob("*.json")) if folder.is_dir() else []
    for path in pending:
        notes = [m.get("note", "") for m in run["merges"] if m["target"] == f"requirements-pending/{path.name}"]
        if not notes or f"sha256={registry.pending_sha(path)}" not in notes[-1]:
            raise HarnessError(f"{path.name} changed after it was merged; merge the proposal again (rule 61)")
    report = registry.apply_pending(root, pending) if pending else {"files": [], "changes": []}
    for path in pending:
        done = folder / "accepted"
        done.mkdir(mode=0o700, exist_ok=True)
        path.replace(done / path.name)
        run["merges"].append({"source": f"requirements-pending/{path.name}", "target": f"requirements/{path.name}", "at": iso(),
                              "note": f"accepted by {accepted_by}"})
    if report["changes"]:
        write_text_atomic(Path(run_dir) / "requirements-changes-applied.md", registry.changes_markdown(report))
    return report


# --- merges --------------------------------------------------------------------------------------

def _inside(run_dir: Path, path: Path, folder: str) -> Path:
    path = Path(path)
    if not path.is_absolute():
        path = Path(run_dir) / path
    path = path.resolve()
    if path.parent != (Path(run_dir) / folder).resolve():
        raise HarnessError(f"{path.name} must be a file directly in {folder}/ of the run")
    return path


def _record_merge(run: dict, source: Path, target: str, run_dir: Path, note: str = "") -> None:
    entry = {"source": str(source.relative_to(Path(run_dir).resolve())), "target": target, "at": iso()}
    if note:
        entry["note"] = note
    run["merges"].append(entry)


EXECUTED = {"PASS", "FAIL", "INCONCLUSIVE"}


def _retry_problem(item: dict, retries: int) -> str | None:
    """Brief section 8: an agent FAIL is retried once from a clean state; a PASS on the retry keeps the FAIL."""
    if item["executed_by"] != "agent" or retries < 1:
        return None
    attempts = item["attempts"]
    if item["status"] == "FAIL" and len(attempts) < 2:
        return (f"{item['id']}: an agent FAIL needs one retry from a clean state on the same device with the same data "
                "before it is reported (brief section 8); return it with both attempts")
    if item["status"] == "PASS" and any(a["status"] == "FAIL" for a in attempts):
        return (f"{item['id']}: a PASS on the retry does not erase the failure; report FAIL marked non-reproducible "
                "(\"X of Y attempts\") for Log triage (brief section 8)")
    return None


def _evidence_missing(run_dir: Path, item: dict) -> list[str]:
    return [p for p in item["evidence"] if not (Path(run_dir) / p).exists()]


def _state_check(run_dir: Path, case_id: str, platform: str) -> dict | None:
    """The newest state check record of a case on a platform (api_run.py, rule 59)."""
    path = Path(run_dir) / "state-checks" / f"{case_id}-{platform}-state.json"
    return read_json(path) if path.is_file() else None


def _ledger_runner_rows(run_dir: Path, root: Path) -> int:
    """Runner rows of the Maestro runs this run's executors started (`automation-runs.jsonl`, written by maestro_run);
    appending twice adds nothing. The quarantine of the index follows (rule 50)."""
    from scripts import automation_index, execution_ledger
    path = Path(run_dir) / "automation-runs.jsonl"
    if not path.is_file():
        return 0
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    appended = execution_ledger.append(root, rows)
    if appended:
        automation_index.refresh_quarantine(root)
    return appended


def merge_result(run_dir: Path, result_path: Path, root: Path = ROOT) -> dict:
    """Merge results/exec-<role>.json into run-results.json. Executors never edit run-results.json.

    The executor's status is a proposal until the Verifier's merge (build step 5): it writes no ledger row; the ledger
    row follows the final status (brief section 7). A PASS whose evidence files are missing becomes
    INCONCLUSIVE/no_evidence (rule 2); an agent FAIL without its one retry is refused (brief section 8). In a retest run
    each row carries `retest_of` or `retest_parent` from the plan's retest block."""
    from scripts import profile as profile_mod
    run_dir = Path(run_dir).resolve()
    source = _inside(run_dir, result_path, "results")
    result = read_json(source)
    check(result, "config/exec-result.schema.json", source.name, root)
    from scripts import account_mask
    masked, count = account_mask.mask_json(result, account_mask.load(root))
    if count:  # identifiers and one-time codes never reach run-results.json or later orders (decision 2026-12-02)
        result = masked
        write_json_atomic(source, result)
    data = profile_mod.load(root, require_project=False)
    retries = (data.get("exec") or {}).get("agent_failure_retries", 1)
    with locked(run_dir):
        run = _run(run_dir, root)
        if result["run_id"] != run["run_id"]:
            raise HarnessError("Result belongs to another run")
        plan = load(run_dir, "plan.json", root)
        if plan["status"] != "accepted":
            raise HarnessError("Results merge only into a run with an accepted plan (gate 4)")
        if result.get("kind") == "cleanup":
            return _merge_cleanup(run_dir, run, source, result, root)
        if result.get("kind") == "charter":
            return _merge_charter(run_dir, run, source, result, root)
        cases = {c["id"]: c for c in plan["cases"]}
        results = load(run_dir, "run-results.json", root)
        index = {(s["id"], s["platform"]): s for s in results["scenarios"]}
        for item in result["cases"]:
            if item["id"] not in cases:
                raise HarnessError(f"{item['id']} is not in plan.json")
            if result["platform"] not in cases[item["id"]]["platforms"]:
                raise HarnessError(f"{item['id']} is not planned for {result['platform']}")
        for item in result["cases"]:  # a case never tried may come without executed_by (0.5.10): the case's executor
            if not item.get("executed_by"):
                item["executed_by"] = "tester" if cases[item["id"]].get("executor") == "tester" else "agent"
        problems = [p for p in (_retry_problem(item, retries) for item in result["cases"]) if p]
        checks = {item["id"]: _state_check(run_dir, item["id"], result["platform"]) for item in result["cases"]
                  if cases[item["id"]]["assertion_scope"] == "ui+state"}
        problems += [f"{item['id']}: the state check through the API failed ({checks[item['id']]['record']}); a PASS needs the "
                     "effect too (rule 59): report FAIL with the state check as evidence"
                     for item in result["cases"] if item["status"] == "PASS" and (checks.get(item["id"]) or {}).get("status") == "FAIL"]
        if problems:
            raise HarnessError("Result refused:\n  " + "\n  ".join(problems))
        downgraded = []
        retests = {(i["case"], i["platform"]): i for i in (plan.get("retest") or {}).get("items", [])}
        for item in result["cases"]:
            case = cases[item["id"]]
            scenario = index.get((item["id"], result["platform"]))
            if scenario is None:
                scenario = {"id": item["id"], "platform": result["platform"]}
                results["scenarios"].append(scenario)
                index[(item["id"], result["platform"])] = scenario
            if scenario.get("final"):
                raise HarnessError(f"{item['id']} on {result['platform']} already has a final status")
            if scenario.get("status") and scenario.get("batch") not in (None, result["batch"]):
                # executed again in a later batch (a repeat or a requeued case): keep the earlier outcome
                scenario.setdefault("previous", []).append({k: scenario.get(k) for k in (
                    "status", "subtype", "reason", "batch", "build", "executed_by", "evidence", "timing", "checked_scope") if scenario.get(k) is not None})
            status = item["status"]
            missing = _evidence_missing(run_dir, item) if status in {"PASS", "FAIL"} else []
            if status == "PASS" and missing:
                status = "INCONCLUSIVE"
                item = dict(item, subtype="no_evidence", reason=f"evidence files missing: {', '.join(missing[:3])}")
                downgraded.append(item["id"])
            attempts = item["attempts"]  # empty only for BLOCKED, NOT_RUN or NOT_APPLICABLE before any try
            start, end = (attempts[0]["start"], attempts[-1]["end"]) if attempts else (None, None)
            scenario.update({
                "title": case["title"], "classification": case["classification"], "status": status,
                "status_source": "executor", "final": False,
                "data_mode": item.get("data_mode") or scenario.get("data_mode", "Live"),
                "assertion_scope": case["assertion_scope"], "evidence": item["evidence"],
                "executed_by": item["executed_by"], "automation_status": case["automation"],
                "build": result["device"]["build"], "batch": result["batch"], "expected": case["expected"],
            })
            if attempts:
                scenario["timing"] = {"start": start, "end": end, "attempts": len(attempts),
                                      "minutes": round(max(0.0, (parse_iso(end) - parse_iso(start)).total_seconds() / 60), 1)}
            if case["assertion_scope"] == "ui+state":
                found = checks.get(item["id"])
                if found:
                    scenario["state_check"] = {k: found.get(k) for k in ("status", "checked_at", "record", "junit", "reason")
                                               if found.get(k) is not None}
                else:
                    scenario.pop("state_check", None)
                # rule 59: without a passed state check a PASS covers the UI only
                scenario["checked_scope"] = "ui+state" if (found or {}).get("status") == "PASS" else "ui"
            if case["classification"] == "requirement":
                scenario["requirement_id"] = case["basis"]
            scenario["priority"] = case["priority"]
            retest = retests.get((item["id"], result["platform"]))
            if retest:
                if retest.get("retest_of"):
                    scenario["retest_of"] = retest["retest_of"]
                else:
                    scenario["retest_parent"] = f"{plan['retest']['parent_run_id']}:{item['id']}:{result['platform']}"
            scenario.pop("preset_source", None)  # an executed result is never a preset again
            scenario.pop("verification", None)  # a new execution is verified again
            for key in ("subtype", "reason", "observed"):
                if key in item:
                    scenario[key] = item[key]
                elif key in scenario and status in {"PASS", "FAIL"}:
                    scenario.pop(key)
            if status == "FAIL" and run["first_failure"] is None:
                attempt = item["attempts"][-1]
                run["first_failure"] = {"case_id": item["id"], "step": str(attempt.get("first_failure_step", "unknown")),
                                        "at": attempt["end"]}
        save(run_dir, "run-results.json", results, root)
        appended = _ledger_runner_rows(run_dir, root)  # automation runs feed the flaky rate (rule 50), never rule 31
        _record_merge(run, source, "run-results.json", run_dir,
                      f"{len(result['cases'])} cases, {len(result['returned'])} returned; statuses wait for the Verifier")
        rel = source.relative_to(run_dir).as_posix()
        merged_batch = next((b for b in run.get("batches", []) if b.get("result") == rel), None)
        _clear_repeats(run, result["cases"], result["platform"], merged_batch, rel)
        for batch in run.get("batches", []):
            if batch.get("result") == rel:
                batch.update(status="done" if not result["returned"] else "interrupted", finished_at=iso())
        # account locks of the executor end with its batch (rule 39); its next order takes them again
        run["locks"] = [l for l in run["locks"] if not (l["kind"] == "account" and l["holder"] == result["executor"])]
        save(run_dir, "run.json", run, root)
        from scripts import app_knowledge
        proposed = app_knowledge.from_result(root, run_dir, result, cases)  # accepted by the tester at closure
        return {"merged": len(result["cases"]), "returned": result["returned"], "carry_over": result["carry_over"],
                "ledger_rows": appended, "downgraded_no_evidence": downgraded,
                "knowledge_proposed": [p["id"] for p in proposed],
                **({"assertion_proposals": result["assertion_proposals"]} if result.get("assertion_proposals") else {})}


def _merge_cleanup(run_dir: Path, run: dict, source: Path, result: dict, root: Path) -> dict:
    """A cleanup-only batch (decision 2026-12-02): the batch is done, no case status or ledger row changes; restored
    entries are already in the device session (device note, condition, proxy-confirm) for device release, leftovers
    are listed on the batch. Called inside the state lock."""
    rel = source.relative_to(run_dir).as_posix()
    batch = next((b for b in run.get("batches", []) if b.get("result") == rel), None)
    if batch is None or batch.get("kind") != "cleanup":
        raise HarnessError("A cleanup result belongs to a cleanup batch (python3 qa.py exec cleanup)")
    block = result["cleanup"]
    left = [item["key"] for item in block["leftovers"]]
    note = f"cleanup: {len(block['restored'])} restored, {len(left)} left for the tester" + (f" ({', '.join(left)})" if left else "")
    batch.update(status="done", finished_at=iso(), note=note)
    _record_merge(run, source, "run.json", run_dir, note)
    run["locks"] = [l for l in run["locks"] if not (l["kind"] == "account" and l["holder"] == result["executor"])]
    save(run_dir, "run.json", run, root)
    return {"merged": 0, "kind": "cleanup", "restored": len(block["restored"]), "leftovers": block["leftovers"],
            "returned": [], "carry_over": result["carry_over"], "ledger_rows": 0, "downgraded_no_evidence": []}


def _merge_charter(run_dir: Path, run: dict, source: Path, result: dict, root: Path) -> dict:
    """An exploratory session (build step 7): the batch is done, no case status or ledger row; the session's hypotheses
    and findings go to exploration/<charter>-<platform>.json and the view exploration.md. A finding is a defect draft
    only after the tester reproduced it (rule 22). Called inside the state lock."""
    rel = source.relative_to(run_dir).as_posix()
    batch = next((b for b in run.get("batches", []) if b.get("result") == rel), None)
    if batch is None or batch.get("kind") != "charter":
        raise HarnessError("A charter result belongs to a charter batch (python3 qa.py exec charter)")
    sessions = result.get("charters") or []
    if [s["id"] for s in sessions] != [batch["charter"]]:
        raise HarnessError(f"The result of {batch['id']} reports charter {batch['charter']} and only it")
    missing = [e for s in sessions for item in s["hypotheses"] + s["findings"] for e in item.get("evidence") or []
               if not (Path(run_dir) / e).exists()]
    if missing:
        raise HarnessError("Evidence files missing: " + ", ".join(missing[:5]))
    platform = result["platform"]
    if platform in {"ios", "android"}:  # exploration P2: a phone finding is reproducible only from its exact steps
        bare = [f["title"] for s in sessions for f in s["findings"] if not f.get("steps") or not f.get("attempts")]
        if bare:
            raise HarnessError("A finding on a phone needs its exact steps and attempts (replay the steps once: '2 of 2'): "
                               + "; ".join(bare[:5]))
    from scripts import explore_log
    folder = Path(run_dir) / "exploration"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    # the session's own minutes, else from the batch start to the result file: the batch's end waited 25 minutes for a
    # hung browser call in the step 7 demo after the result was written
    started = batch.get("started_at")
    worked = round(max(0.0, (source.stat().st_mtime - parse_iso(started).timestamp()) / 60), 1) if started else None
    deleted = _mask_charter_recordings(run_dir, sessions, root) if platform in {"ios", "android"} else {}
    stored = []
    for session in sessions:
        ids = explore_log.candidate_ids(session["id"], platform, session["findings"])
        cited = {e for item in session["hypotheses"] + session["findings"] for e in item.get("evidence") or []}
        entry = dict(session, platform=platform, batch=batch["id"], build=result["device"]["build"],
                     findings=[dict(f, candidate=cid) for f, cid in zip(session["findings"], ids)],
                     **({"minutes": worked} if session.get("minutes") is None and worked is not None else {}),
                     **({"deleted": [{"file": f, "reason": deleted[f]} for f in sorted(cited & set(deleted))]}
                        if cited & set(deleted) else {}))
        write_json_atomic(folder / f"{session['id']}-{platform}.json", entry)
        stored.append(entry)
    _render_exploration(run_dir)
    findings = sum(len(s["findings"]) for s in sessions)
    note = f"charter {batch['charter']}: {findings} findings"
    batch.update(status="done", finished_at=iso(), note=note)
    # the charter's accounts were locked by its order (rule 39); free them as a case batch's merge does
    run["locks"] = [l for l in run.get("locks", []) if not (l["kind"] == "account" and l["holder"] == result["executor"])]
    _record_merge(run, source, "exploration.md", run_dir, note)
    save(run_dir, "run.json", run, root)
    charters = {c["id"]: c for c in load(run_dir, "plan.json", root).get("charters") or []}
    for entry in stored:  # after run.json: a refused or failed merge leaves no row behind (exploration P2, design 7.6)
        explore_log.append(root, explore_log.row(run, batch, entry, platform, charters.get(entry["id"]), entry["build"]))
    from scripts import app_knowledge
    proposed = app_knowledge.from_result(root, run_dir, result, {})  # accepted by the tester at closure, as for cases
    return {"merged": 0, "kind": "charter", "charter": batch["charter"], "findings": findings,
            "hypotheses": {h["result"]: sum(1 for s in sessions for x in s["hypotheses"] if x["result"] == h["result"])
                           for s in sessions for h in s["hypotheses"]},
            "returned": [], "carry_over": result["carry_over"], "ledger_rows": 0, "downgraded_no_evidence": [],
            "knowledge_proposed": [p["id"] for p in proposed]}


def _mask_charter_recordings(run_dir: Path, sessions: list[dict], root: Path) -> dict[str, str]:
    """A phone charter skips the case collector, which masks a case's recordings: mask every recording the sessions cite
    here, before anything is written (decision 2026-12-02; final review of exploration P2). Screenshots and trees are
    masked when they are taken. Returns {path: reason} for recordings that could not be masked and were deleted; with
    no test accounts nothing is opened; when ffmpeg or OCR cannot run at all the merge is refused before any change."""
    from scripts import account_mask
    accounts = account_mask.load(root)
    videos = sorted({e for s in sessions for item in s["hypotheses"] + s["findings"] for e in item.get("evidence") or []
                     if Path(e).suffix.lower() in account_mask.VIDEO_SUFFIXES})
    if not accounts or not videos:
        return {}
    account_mask.check_tools(video=True)
    deleted = {}
    for rel in videos:
        report = account_mask.mask_recording(Path(run_dir) / rel, accounts)
        if report["status"] == "deleted":
            deleted[rel] = report.get("reason") or "could not be masked"
    return deleted


def _render_exploration(run_dir: Path) -> None:
    lines = ["# Exploration", "", "Exploratory sessions of the plan's charters (brief section 6). Findings are candidates: "
             "the tester reproduces each before a defect draft (rule 22).", ""]
    for path in sorted((Path(run_dir) / "exploration").glob("CH-*.json")):
        data = read_json(path)
        minutes = data.get("minutes")
        lines += [f"## {data['id']} on {data['platform']} ({'?' if minutes is None else minutes} min, build {data.get('build')})", ""]
        lines += [f"- Hypothesis: {h['text']}: **{h['result']}**" + (f" ({h['note']})" if h.get("note") else "")
                  + (f"; evidence {', '.join(h['evidence'])}" if h.get("evidence") else "") for h in data["hypotheses"]]
        lines += ["- Finding" + (f" {f['candidate']}" if f.get("candidate") else "")
                  + f" ({f.get('severity', 'unrated')}): {f['title']}: {f['observed']}"
                  + (f"; steps: {' > '.join(f['steps'])}" if f.get("steps") else "")
                  + (f"; {f['attempts']}" if f.get("attempts") else "")
                  + (f"; expected from {f['expected_source']}" if f.get("expected_source") else "")
                  + (f"; test `{f['test']}`" if f.get("test") else "") + f"; evidence {', '.join(f['evidence'])}"
                  for f in data["findings"]] or ["- No finding."]
        if data.get("notes"):
            lines += [f"- Notes: {data['notes']}"]
        lines.append("")
    write_text_atomic(Path(run_dir) / "exploration.md", "\n".join(lines))


# --- execution queue, panes and stop (build step 3) ----------------------------------------------

def open_repeats(run: dict) -> set[tuple[str, str]]:
    return {(r["case"], r["platform"]) for r in run.get("repeats", []) if not r.get("cleared_at")}


def request_repeats(run_dir: Path, pairs: set[tuple[str, str]], by: str, drop: set[tuple[str, str]] | None = None,
                    root: Path = ROOT) -> set[tuple[str, str]]:
    """Record `exec plan --repeat` requests (and `--drop-repeat` drops) in run.json; returns the open requests."""
    with locked(run_dir):
        run = _run(run_dir, root)
        requests = run.setdefault("repeats", [])
        now = iso()
        for case, platform in sorted(pairs):
            if (case, platform) not in open_repeats(run):
                requests.append({"case": case, "platform": platform, "requested_at": now, "by": by, "cleared_at": None,
                                 "cleared_by": None})
        for request in requests:
            if not request.get("cleared_at") and (request["case"], request["platform"]) in (drop or set()):
                request.update(cleared_at=now, cleared_by=f"dropped by {by}")
        save(run_dir, "run.json", run, root)
        return open_repeats(run)


def _clear_repeats(run: dict, items: list[dict], platform: str, batch: dict | None, result_name: str) -> None:
    """A repeat request is answered by a result of the case on the platform executed after the request."""
    for item in items:
        attempts = item.get("attempts") or []
        executed = attempts[0]["start"] if attempts else (batch or {}).get("started_at") or iso()
        for request in run.get("repeats", []):
            if not request.get("cleared_at") and request["case"] == item["id"] and request["platform"] == platform \
                    and executed >= request["requested_at"]:
                request.update(cleared_at=iso(), cleared_by=result_name)


def set_batches(run_dir: Path, batches: list[dict], root: Path = ROOT) -> None:
    with locked(run_dir):
        run = _run(run_dir, root)
        run["batches"] = batches
        save(run_dir, "run.json", run, root)


def update_batch(run_dir: Path, batch_id: str, fields: dict, root: Path = ROOT) -> dict:
    with locked(run_dir):
        run = _run(run_dir, root)
        batch = next((b for b in run.get("batches", []) if b["id"] == batch_id), None)
        if batch is None:
            raise HarnessError(f"Batch {batch_id} is not in the queue")
        batch.update(fields)
        save(run_dir, "run.json", run, root)
        return batch


def add_pane(run_dir: Path, entry: dict, root: Path = ROOT) -> None:
    with locked(run_dir):
        run = _run(run_dir, root)
        panes = run.setdefault("panes", [])
        for pane in panes:
            if pane["role"] == entry["role"] and pane["status"] == "open":
                pane.update(status="lost", closed_at=iso())
        panes.append(entry)
        save(run_dir, "run.json", run, root)


def update_pane(run_dir: Path, role: str, fields: dict, root: Path = ROOT, pane_id: str | None = None) -> dict | None:
    """Update the open pane of a role; with `pane_id` exactly that pane (two exec-manual script panes can be open at
    once, one per platform, and the last open one of the role is not always the one meant)."""
    with locked(run_dir):
        run = _run(run_dir, root)
        pane = next((p for p in reversed(run.get("panes", [])) if p["role"] == role and p["status"] == "open"
                     and (pane_id is None or p["pane_id"] == pane_id)), None)
        if pane is None:
            return None
        pane.update(fields)
        save(run_dir, "run.json", run, root)
        return pane


PRESET_SOURCES = {"envcheck"}
ENVCHECK_REASON = "{service} is unavailable"
EXECUTED_FIELDS = ("batch", "timing", "build")  # written by merge_result only


def is_envcheck_preset(scenario: dict, services=()) -> bool:
    """A gate 31 preset of env check: BLOCKED, never executed, no evidence, not final, marked with preset_source or
    (unmarked, before 0.2.5) a reason that starts with "<dependency name> is unavailable"."""
    if (scenario.get("status") != "BLOCKED" or scenario.get("evidence") or scenario.get("final")
            or scenario.get("status_source", "executor") != "executor" or any(k in scenario for k in EXECUTED_FIELDS)):
        return False
    if "preset_source" in scenario:
        return scenario["preset_source"] == "envcheck"
    reason = scenario.get("reason") or ""
    return any(name and reason.startswith(ENVCHECK_REASON.format(service=name)) for name in services)


def preset_results(run_dir: Path, platform: str, items: list[dict], root: Path = ROOT, source: str | None = None) -> int:
    """Statuses decided before a batch (gate 31 BLOCKED, out-of-scope NOT_RUN, NOT_APPLICABLE), with their reason.

    `source` marks presets a script may lift again (env check: `envcheck`); without it the mark is removed."""
    allowed = {"BLOCKED", "NOT_RUN", "NOT_APPLICABLE"}
    if source is not None and source not in PRESET_SOURCES:
        raise HarnessError(f"A preset source is one of {sorted(PRESET_SOURCES)}")
    with locked(run_dir):
        plan = load(run_dir, "plan.json", root)
        cases = {c["id"]: c for c in plan["cases"]}
        results = load(run_dir, "run-results.json", root)
        index = {(s["id"], s["platform"]): s for s in results["scenarios"]}
        for item in items:
            case = cases.get(item["id"])
            if case is None or platform not in case["platforms"]:
                raise HarnessError(f"{item['id']} is not planned for {platform}")
            if item["status"] not in allowed:
                raise HarnessError(f"A preset status is one of {sorted(allowed)}")
            if item["status"] == "BLOCKED" and not item.get("unblock"):
                raise HarnessError("BLOCKED needs what unblocks it (rule 10)")
            scenario = index.get((item["id"], platform))
            if scenario and scenario.get("status") in EXECUTED:
                raise HarnessError(f"{item['id']} on {platform} already has an executed result")
            if scenario is None:
                scenario = {"id": item["id"], "platform": platform}
                results["scenarios"].append(scenario)
                index[(item["id"], platform)] = scenario
            scenario.update({"title": case["title"], "classification": case["classification"], "status": item["status"],
                             "status_source": "executor", "final": False, "data_mode": "Live",
                             "assertion_scope": case["assertion_scope"], "evidence": [], "executed_by":
                             "tester" if case["executor"] == "tester" else "agent", "automation_status": case["automation"],
                             "expected": case["expected"], "reason": item["reason"] + (f" Unblock: {item['unblock']}" if item.get("unblock") else "")})
            if item.get("subtype"):
                scenario["subtype"] = item["subtype"]
            else:
                scenario.pop("subtype", None)  # a status change must not keep the previous status's subtype
            if source:
                scenario["preset_source"] = source
            else:
                scenario.pop("preset_source", None)
            if case["classification"] == "requirement":
                scenario["requirement_id"] = case["basis"]
        save(run_dir, "run-results.json", results, root)
        run = _run(run_dir, root)
        for batch in run.get("batches", []):
            if batch["platform"] == platform and batch["status"] in {"pending", "ordered"}:
                batch["cases"] = [c for c in batch["cases"] if c not in {i["id"] for i in items}]
                if not batch["cases"]:
                    batch["status"] = "cancelled"
        save(run_dir, "run.json", run, root)
        return len(items)


def lift_presets(run_dir: Path, keep: set[str], services, root: Path = ROOT) -> list[dict]:
    """Gate 31 again: env check presets of cases it no longer blocks are removed, so the queue takes the cases again.

    Only env check presets go (is_envcheck_preset); executed results, BLOCKED from executors, the tester's presets and
    cases in `keep` (still blocked) stay. Every lift is logged in run.json merges."""
    with locked(run_dir):
        results = load(run_dir, "run-results.json", root)
        kept, lifted = [], []
        for scenario in results["scenarios"]:
            (lifted if scenario["id"] not in keep and is_envcheck_preset(scenario, services) else kept).append(scenario)
        if not lifted:
            return []
        results["scenarios"] = kept
        save(run_dir, "run-results.json", results, root)
        run = _run(run_dir, root)
        for scenario in lifted:
            run["merges"].append({"source": "env-check.json", "target": "run-results.json", "at": iso(),
                                  "note": f"gate 31 preset lifted: {scenario['id']} on {scenario['platform']}, "
                                          f"its dependency answers now (was: {scenario.get('reason', '')})"})
        save(run_dir, "run.json", run, root)
        return [{"id": s["id"], "platform": s["platform"], "reason": s.get("reason", "")} for s in lifted]


def reopen_plan(run_dir: Path, by: str, reason: str, root: Path = ROOT) -> dict:
    """Gate 4 again: the tester reopens an accepted plan (e.g. automation statuses from a new index); results stay."""
    with locked(run_dir):
        run = _run(run_dir, root)
        plan = load(run_dir, "plan.json", root)
        if plan["status"] != "accepted":
            raise HarnessError("Only an accepted plan can be reopened")
        plan.update(status="proposed", accepted_by=None, accepted_at=None, expected_changes_accepted=[])
        save(run_dir, "plan.json", plan, root)
        run["merges"].append({"source": "plan.json", "target": "plan.json", "at": iso(), "note": f"reopened by {by}: {reason}"})
        save(run_dir, "run.json", run, root)
        _plan_view(run_dir, plan, run)
        return plan


def set_budget_limits(run_dir: Path, by: str, tokens: int | None = None, cost_usd: float | None = None,
                      minutes: int | None = None, root: Path = ROOT) -> dict:
    """Rule 44: after a stop at the budget the tester may continue with new limits; the decision is recorded."""
    with locked(run_dir):
        run = _run(run_dir, root)
        limits = run["budget"]["limits"]
        old = dict(limits)
        for key, value in (("tokens", tokens), ("cost_usd", cost_usd), ("minutes", minutes)):
            if value is not None:
                limits[key] = value
        usage = run["budget"]["usage"]
        run["budget"]["exceeded"] = [k for k in ("tokens", "cost_usd", "minutes") if limits.get(k) is not None and usage[k] > limits[k]]
        run["consents"].append({"id": f"C{len(run['consents']) + 1}", "action": "budget-limits", "scope": f"{old} -> {limits}",
                                "granted_by": by, "granted_at": iso()})
        save(run_dir, "run.json", run, root)
        return run["budget"]


def record_stop(run_dir: Path, by: str, actions: list[str], leftovers: list[str], root: Path = ROOT) -> dict:
    with locked(run_dir):
        run = _run(run_dir, root)
        run["status"] = "stopped"
        run["stop"] = {"at": iso(), "by": by, "actions": actions, "leftovers": leftovers}
        for batch in run.get("batches", []):
            if batch["status"] == "running":
                batch["status"] = "interrupted"
        save(run_dir, "run.json", run, root)
        return run["stop"]


def merge_proposal(run_dir: Path, proposal_path: Path, root: Path = ROOT) -> dict:
    run_dir = Path(run_dir).resolve()
    source = _inside(run_dir, proposal_path, "proposals")
    proposal = read_json(source)
    check(proposal, "config/proposal.schema.json", source.name, root)
    with locked(run_dir):
        run = _run(run_dir, root)
        if proposal["kind"] == "requirements":
            target, digest = _stage_requirements(run_dir, proposal, root)
            _record_merge(run, source, target, run_dir, f"{proposal.get('summary', '')} pending sha256={digest}".strip())
            save(run_dir, "run.json", run, root)
            return {"target": target, "pending": True, "requirements": len(proposal["payload"]["requirements"])}
        if proposal["kind"] == "plan":
            target = "plan.json"
            plan = load(run_dir, target, root)
            if plan["status"] == "accepted":
                raise HarnessError("The plan is already accepted; a change needs a new proposal round with the tester")
            _stale(proposal, plan)
            payload = dict(proposal["payload"])
            for fixed in ("schema_version", "revision", "run_id", "issue", "status", "accepted_by", "accepted_at",
                          "expected_changes_accepted"):
                payload.pop(fixed, None)
            plan.update(payload)
            plan["status"] = "proposed"
            save(run_dir, target, plan, root)
            _plan_view(run_dir, plan, run)
            outcome = {"target": target, "cases": len(plan["cases"])}
        else:
            target = "run-results.json"
            results = load(run_dir, target, root)
            _stale(proposal, results)
            outcome = _merge_status(run_dir, run, results, proposal, root)
        _record_merge(run, source, target, run_dir, proposal.get("summary", ""))
        save(run_dir, "run.json", run, root)
        return outcome


def _merge_status(run_dir: Path, run: dict, results: dict, proposal: dict, root: Path) -> dict:
    """Verifier or tester statuses (brief section 4): every row passes the script's rules first (verification.py) or the
    whole proposal is refused; a final status writes the verified ledger row (brief section 7)."""
    from scripts import execution_ledger, verification
    plan = load(run_dir, "plan.json", root)
    cases = {c["id"]: c for c in plan["cases"]}
    role = proposal["role"]
    checked, problems = [], []
    for update in proposal["payload"]["updates"]:
        found, block, check = verification.check_update(run_dir, results, cases, update, role, run["run_id"], root)
        problems += found
        checked.append((update, block, check))
    if problems:
        raise HarnessError("Status proposal refused (nothing merged):\n  " + "\n  ".join(problems))
    index = {(s["id"], s["platform"]): s for s in results["scenarios"]}
    rows = []
    source = "verifier" if role == "verifier" else "tester"
    for update, block, check in checked:
        scenario = index[(update["id"], update["platform"])]
        if scenario.get("status") != update["status"]:
            scenario.setdefault("previous", []).append({"status": scenario.get("status"), "status_source": scenario.get("status_source"),
                                                        **({"subtype": scenario["subtype"]} if scenario.get("subtype") else {}),
                                                        **({"reason": scenario["reason"]} if scenario.get("reason") else {})})
        scenario["status"] = update["status"]
        scenario["status_source"] = source
        scenario["final"] = bool(update.get("final"))
        scenario["verification"] = block
        for key in ("subtype", "reason"):
            if key in update:
                scenario[key] = update[key]
            elif key in scenario and update["status"] in {"PASS", "FAIL"}:
                scenario.pop(key)
        if scenario.get("assertion_scope") == "ui+state":
            scenario["checked_scope"] = "ui+state" if (scenario.get("state_check") or {}).get("status") == "PASS" else "ui"
        if scenario["final"] and scenario["status"] in verification.EXECUTED:
            rows.append(verification.ledger_row(run["run_id"], scenario, cases.get(scenario["id"], {}), check, source))
    save(run_dir, "run-results.json", results, root)
    appended = execution_ledger.append(root, rows)
    return {"target": "run-results.json", "updates": len(checked), "ledger_rows": appended,
            "final": sum(1 for u, _, _ in checked if u.get("final"))}


def merge_design_verdict(run_dir: Path, updates: list[dict], by: str, root: Path = ROOT) -> dict:
    """Final statuses of design comparison cases (plan cases with `design_frames`) from the decided design review
    (scripts/design_review.py verdict, rule 41, gate 22). The executor only captured the state; the comparison script, the
    figma-compare subagent and the tester's decision on every difference give the verdict, so the row's status source is
    the tester. The design files join the row's evidence; a final status writes the verified ledger row."""
    from scripts import execution_ledger, validate_evidence, verification
    run_dir = Path(run_dir).resolve()
    with locked(run_dir):
        run = _run(run_dir, root)
        plan = load(run_dir, "plan.json", root)
        cases = {c["id"]: c for c in plan["cases"]}
        results = load(run_dir, "run-results.json", root)
        index = {(s["id"], s["platform"]): s for s in results["scenarios"]}
        rows, problems = [], []
        for update in updates:
            scenario = index.get((update["id"], update["platform"]))
            if scenario is None or not cases.get(update["id"], {}).get("design_frames"):
                problems.append(f"{update['id']} on {update['platform']} is not an executed design comparison case")
                continue
            if scenario.get("final"):
                problems.append(f"{update['id']} on {update['platform']} already has a final status")
            missing = [e for e in update.get("evidence_add", []) if not (run_dir / e).is_file()]
            if missing:
                problems.append(f"{update['id']}: design evidence missing: {', '.join(missing[:3])}")
        if problems:
            raise HarnessError("Design verdict refused (nothing merged):\n  " + "\n  ".join(problems))
        for update in updates:
            scenario = index[(update["id"], update["platform"])]
            if scenario.get("status") != update["status"]:
                scenario.setdefault("previous", []).append({"status": scenario.get("status"),
                                                            "status_source": scenario.get("status_source"),
                                                            **({"subtype": scenario["subtype"]} if scenario.get("subtype") else {}),
                                                            **({"reason": scenario["reason"]} if scenario.get("reason") else {})})
            scenario.update(status=update["status"], status_source="tester", final=True)
            for key in ("subtype", "reason"):
                scenario.pop(key, None)
            if update.get("classification"):
                scenario["classification"] = update["classification"]
            scenario["evidence"] = list(dict.fromkeys(list(scenario.get("evidence") or []) + update.get("evidence_add", [])))
            block = {"by": "tester", "at": iso(), "evidence_check": "ok"}
            block.update({k: v for k, v in update.get("verification", {}).items() if v})
            scenario["verification"] = block
            hashes = [validate_evidence.sha(run_dir / e) for e in scenario["evidence"]
                      if (run_dir / e).is_file() and e.endswith(".png")]
            rows.append(verification.ledger_row(run["run_id"], scenario, cases[scenario["id"]], {"hashes": hashes}, "tester"))
        save(run_dir, "run-results.json", results, root)
        appended = execution_ledger.append(root, rows)
        _record_merge(run, run_dir / "design/review.json", "run-results.json", run_dir,
                      f"design verdict by {by}: {len(updates)} rows")
        save(run_dir, "run.json", run, root)
    return {"target": "run-results.json", "ledger_rows": appended}


def verdict(run_dir: Path, root: Path = ROOT, draft: bool = False) -> dict:
    """Gate 10: the run's verdict in run-results.json and its final rows in the run_results table. Without --draft every
    row must be final first."""
    from scripts import qa_db, verification
    run_dir = Path(run_dir).resolve()
    with locked(run_dir):
        run = _run(run_dir, root)
        plan = load(run_dir, "plan.json", root)
        results = load(run_dir, "run-results.json", root)
        open_rows = [f"{s['id']} {s['platform']}" for s in results["scenarios"] if not s.get("final")]
        if open_rows and not draft:
            raise HarnessError("Rows without a final status (merge the Verifier's proposal first, or use --draft): "
                               + ", ".join(open_rows[:10]))
        result = verification.compute_verdict(results, plan, run)
        results["verdict"] = result
        results["timing"] = verification.run_timing(results, plan, run)
        results["open_risks"] = verification.open_risks(results, plan)
        save(run_dir, "run-results.json", results, root)
        recorded = 0 if draft else verification.record_results_db(qa_db.db_path(root), results, run.get("issue"))
        _record_merge(run, run_dir / "run-results.json", "run-results.json", run_dir,
                      f"verdict {result['status']}{' (draft)' if draft else ''}; {recorded} run_results rows")
        save(run_dir, "run.json", run, root)
    return dict(result, run_results_rows=recorded)


def link_defect(run_dir: Path, case_id: str, platform: str, key: str, by: str, root: Path = ROOT) -> dict:
    """The Jira key of a defect the tester filed from this run (brief section 10): stored on the result row; defect_link.py
    adds the manifest and the defect_links table."""
    import re as _re
    if not _re.fullmatch(r"[A-Z][A-Z0-9_]*-[1-9][0-9]*", key or ""):
        raise HarnessError(f"{key!r} is not a Jira key")
    run_dir = Path(run_dir).resolve()
    with locked(run_dir):
        run = _run(run_dir, root)
        results = load(run_dir, "run-results.json", root)
        scenario = next((s for s in results["scenarios"] if (s["id"], s["platform"]) == (case_id, platform)), None)
        if scenario is None:
            raise HarnessError(f"{case_id} on {platform} has no result in this run")
        defects = scenario.setdefault("defects", [])
        if not any(d["jira_key"] == key for d in defects):
            defects.append({"jira_key": key, "linked_at": iso()})
        save(run_dir, "run-results.json", results, root)
        _record_merge(run, run_dir / "run-results.json", "run-results.json", run_dir, f"defect {key} linked to {case_id} {platform} by {by}")
        save(run_dir, "run.json", run, root)
    return dict(scenario)


def _stale(proposal: dict, target: dict) -> None:
    base = proposal.get("base_revision")
    if base is not None and base != target["revision"]:
        raise HarnessError(f"Stale proposal: written against revision {base}, target is at {target['revision']}")


# --- requests ------------------------------------------------------------------------------------

def list_requests(run_dir: Path, root: Path = ROOT, status: str = "open") -> list[tuple[str, dict]]:
    found = []
    for path in sorted((Path(run_dir) / "requests").glob("*.json")):
        data = read_json(path)
        check(data, "config/request.schema.json", path.name, root)
        if status is None or data["status"] == status:
            found.append((path.name, data))
    return found


def resolve_request(run_dir: Path, name: str, status: str, resolution: str, root: Path = ROOT) -> dict:
    path = _inside(Path(run_dir).resolve(), Path("requests") / name, "requests")
    data = read_json(path)
    check(data, "config/request.schema.json", name, root)
    if status not in {"done", "rejected"}:
        raise HarnessError("A request resolves as done or rejected")
    data.update(status=status, resolution=resolution)
    check(data, "config/request.schema.json", name, root)
    write_json_atomic(path, data)
    return data


def summary(run_dir: Path, root: Path = ROOT) -> str:
    run = _run(run_dir, root)
    plan = load(run_dir, "plan.json", root)
    results = load(run_dir, "run-results.json", root)
    steps = ", ".join(f"{s['id']}={s['status']}" for s in run["steps"])
    budget = run["budget"]
    lines = [
        f"Run {run['run_id']} ({run['mode']}, {run['status']}) issue={run['issue']} platforms={','.join(run['platforms']) or '-'}",
        f"Steps: {steps}",
        f"Plan: {plan['status']}, {len(plan['cases'])} cases; results: {len(results['scenarios'])} scenarios",
        f"Budget: {budget['usage']['tokens']} tokens, ${budget['usage']['cost_usd']:.2f}, {budget['usage']['minutes']:.0f} min"
        f" of limits {budget['limits']}" + (f"; EXCEEDED {budget['exceeded']}" if budget["exceeded"] else ""),
        f"Open requests: {len(list_requests(run_dir, root))}; consents: {len(run['consents'])}; locks: {len(run['locks'])}",
    ]
    return "\n".join(lines)


def to_json(data) -> str:
    return dumps(data)
