"""qa.py exec drive: the execution dispatch loop as a script (decision 2026-12-02; brief section 8, orchestration).

In the step 4 run the superagent spent 55% of the run's cost on turns between batches (Opus reading a large context
every time). The loop has no judgement in it: order the next group, clear or start each pane, prompt it, wait without a
model, merge the result, run the passive checks and the quick stop, go on. The superagent starts it as a background
command and gets one JSON line back only at a decision point:

- `blocked`: a pane waits for the tester (permission, login, MFA); the tester answers in that pane (two channels,
  brief section 4) and the superagent starts the drive again, which waits for the other panes meanwhile;
- `quick_stop` (gate 18), `budget` (gate 23), `requests` (a role asked for another role), `merge_refused`,
  `no_result`, `order_refused`, `exited`, `manual_batch` (the tester's exec-manual batch needs the superagent to tell
  the tester what to do), `queue_empty` (execution is over), `group_waiting` (0.7.4: a drive limited by `--platform`
  whose next batch waits for another platform's batch of an earlier shared group, which this drive does not run) and
  `timeout` (the drive's own time limit);
- `candidates` (build step 6): a merged batch made cases automation candidates (rule 31) the tester has not seen; the
  superagent asks once at the end of the batch and starts the automation agent for accepted ones;
- `automation_result`: the automation agent's pane (exec-auto, on its own simulator or emulator, in parallel with the
  executors) finished its order; the superagent merges it with `qa.py automation merge` and runs the review.

Every event is appended to `orders/drive-log.jsonl`, so nothing depends on the superagent reading pane screens.

Usage: python3 qa.py exec drive <run> [--platform <p> ...] [--minutes 240] [--wait-ms 540000]
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from scripts.common import ROOT, HarnessError, iso

STOPS = ("blocked", "quick_stop", "budget", "requests", "merge_refused", "no_result", "order_refused", "exited",
         "manual_batch", "queue_empty", "timeout", "start_blocked", "candidates", "automation_result",
         "message_done", "group_waiting")


def _log(run_dir: Path, entry: dict) -> None:
    path = Path(run_dir) / "orders" / "drive-log.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(dict(entry, at=iso()), ensure_ascii=False) + "\n")


def _status_counts(run_dir: Path, root: Path) -> dict:
    from scripts import exec_queue
    try:
        status = exec_queue.status(Path(run_dir), root)
    except (HarnessError, KeyError, ValueError):
        return {}
    return {p: dict({k: v for k, v in row["counts"].items() if v}, remaining=row["remaining"])
            for p, row in (status.get("platforms") or {}).items()}


FRESH_SESSION_TOKENS = 180_000
RECENT_SECONDS = 1800


def superagent_context(run_dir: Path, root: Path) -> int | None:
    """Context tokens of the superagent session now: the newest status line metrics of a session that is not one of the
    run's panes (open item after step 5: the superagent was 85% of a retest's cost, its context growing to 300k tokens
    over 240 turns)."""
    import json as json_mod
    from scripts.common import now_utc, parse_iso
    panes = set()
    sessions = Path(run_dir) / "pane-sessions.jsonl"
    if sessions.is_file():
        for line in sessions.read_text(encoding="utf-8").splitlines():
            try:
                panes.add(json_mod.loads(line).get("session_id"))
            except ValueError:
                continue
    best = None
    for path in (Path(root) / ".cache/context").glob("*.json"):
        if path.stem in panes:
            continue
        try:
            data = json_mod.loads(path.read_text(encoding="utf-8"))
            age = (now_utc() - parse_iso(data["updated_at"])).total_seconds()
        except (ValueError, KeyError, OSError):
            continue
        if age <= RECENT_SECONDS and data.get("context_tokens") and (best is None or data["updated_at"] > best[0]):
            best = (data["updated_at"], int(data["context_tokens"]))
    return best[1] if best else None


def _stop(run_dir: Path, root: Path, reason: str, merged: list[str], **detail) -> dict:
    out = {"stop": reason, "merged": merged, "status": _status_counts(run_dir, root), **detail}
    from scripts import profile as profile_mod
    try:
        limit = int((profile_mod.load(root).get("exec") or {}).get("superagent_fresh_session_tokens", FRESH_SESSION_TOKENS))
    except (HarnessError, OSError, ValueError):
        limit = FRESH_SESSION_TOKENS
    tokens = superagent_context(run_dir, root)
    if tokens and tokens > limit:  # brief section 8: the superagent proposes a new session resumed from run.json
        out["fresh_session"] = (f"your context is {tokens // 1000}k tokens (limit {limit // 1000}k): at this decision point "
                                "propose /clear and /qa-ticket <KEY> to the tester; the run resumes from run.json")
    _log(run_dir, {"event": "stop", **{k: v for k, v in out.items() if k != "status"}})
    return out


def _waiting(run: dict, platforms: list[str] | None) -> dict | None:
    """The drive's own batches still queued when nothing of theirs can start: they wait for unfinished batches of an
    earlier shared group (another platform's, which a `--platform` drive neither starts nor merges)."""
    from scripts import exec_queue
    mine = [b for b in run.get("batches", []) if b["status"] in {"pending", "ordered"}
            and b["executor"] not in {"exec-api", "exec-auto"} and (not platforms or b["platform"] in platforms)]
    if not mine:
        return None
    first = next((b for b in mine if b.get("group")), None)
    blocking = [b["id"] for b in run.get("batches", []) if first and b.get("group")
                and exec_queue._group_rank(b["group"]) < exec_queue._group_rank(first["group"])
                and b["status"] not in exec_queue.FINISHED | {"interrupted", "failed"}]
    return {"batches": [b["id"] for b in mine], "waiting_for": blocking,
            "detail": "the next batches start with their shared group after the batches in waiting_for; start "
                      "python3 qa.py exec drive <run> without --platform when no other drive runs (it starts and merges "
                      "every platform's batches), or this drive again once those batches are merged"}


def _open_roles(run: dict) -> set[str]:
    return {p["role"] for p in run.get("panes", []) if p.get("status", "open") == "open"}


def _dispatch(run_dir: Path, root: Path, herdr, group: list[dict], retest: bool) -> dict | None:
    """Order, clear or start, and prompt every batch of the group; a stop dict when something needs the superagent."""
    from scripts import exec_queue, herdr_ctl, state
    for batch in group:
        try:
            order = exec_queue.write_order(run_dir, batch["id"], root)
        except HarnessError as exc:
            return {"reason": "order_refused", "batch": batch["id"], "detail": str(exc)[:600]}
        order_md = f"orders/{Path(order['result_path']).stem}.md"
        role = batch["executor"]
        run = state.load(run_dir, "run.json", root)
        if role in _open_roles(run):
            herdr_ctl.clear(run_dir, role, root, herdr)
        else:
            started = herdr_ctl.start(run_dir, role, root, herdr, retest=retest)
            if started.get("status") == "blocked":
                return {"reason": "start_blocked", "role": role, "batch": batch["id"], "detail": started.get("reason")}
        herdr_ctl.prompt(run_dir, role, order_md, root, herdr)
        _log(run_dir, {"event": "prompted", "role": role, "batch": batch["id"], "order": order_md})
    return None


def drive(run_dir: Path, root: Path = ROOT, herdr=None, minutes: float = 240, wait_ms: int = 540000,
          platforms: list[str] | None = None, clock=time.monotonic, passive=None) -> dict:
    from scripts import exec_queue, herdr_ctl, passive_checks, state, usage_report
    run_dir = Path(run_dir).resolve()
    deadline = clock() + minutes * 60
    merged: list[str] = []
    passive = passive or getattr(passive_checks, "run_all", None)
    while True:
        run = state.load(run_dir, "run.json", root)
        _report, exceeded = usage_report.budget_check(run_dir, root)
        if exceeded:
            return _stop(run_dir, root, "budget", merged, exceeded=exceeded)
        open_requests = [name for name, _ in state.list_requests(run_dir, root)]
        if open_requests:
            return _stop(run_dir, root, "requests", merged, requests=open_requests)
        running = [b for b in run.get("batches", []) if b["status"] == "running" and b["executor"] != "exec-auto"
                   and (not platforms or b["platform"] in platforms)]  # the automation agent works beside the queue
        automating = [b for b in run.get("batches", []) if b["status"] == "running" and b["executor"] == "exec-auto"]
        if not running:
            group = [b for b in exec_queue.next_group(run) if not platforms or b["platform"] in platforms]
            if not group and not automating:
                waiting = _waiting(run, platforms)  # queue_empty read as "execution is over" (0.7.4)
                return _stop(run_dir, root, "group_waiting", merged, **waiting) if waiting else \
                    _stop(run_dir, root, "queue_empty", merged)
            manual = [b["id"] for b in group if b["executor"] == "exec-manual"]
            if manual:
                return _stop(run_dir, root, "manual_batch", merged, batches=manual)
            stopped = _dispatch(run_dir, root, herdr, group, run.get("mode") == "retest") if group else None
            if stopped:
                return _stop(run_dir, root, stopped.pop("reason"), merged, **stopped)
        remaining_ms = int(max(1.0, deadline - clock()) * 1000)
        event = herdr_ctl.wait_any(run_dir, min(wait_ms, remaining_ms), root, herdr)
        _log(run_dir, {"event": "wait", **event})
        kind = event.get("event")
        if kind == "timeout":
            if clock() >= deadline:
                return _stop(run_dir, root, "timeout", merged, waited_minutes=minutes)
            continue
        if kind == "blocked":
            herdr_ctl.notify(f"QA {run.get('issue') or run['run_id']}", f"{event.get('role')} needs an answer in its pane", herdr)
            return _stop(run_dir, root, "blocked", merged, role=event.get("role"))
        if kind in {"exited", "none"}:
            return _stop(run_dir, root, "exited", merged, event=event)
        if kind == "message_done":  # a pane finished with a message outside its batch: the superagent reads it
            return _stop(run_dir, root, "message_done", merged, role=event.get("role"), file=event.get("file"))
        result = event.get("result")
        batch = next((b for b in state.load(run_dir, "run.json", root).get("batches", []) if b.get("result") == result), None)
        if event.get("role") == "exec-auto" or (batch or {}).get("executor") == "exec-auto":
            if batch and batch.get("status") != "running":
                continue  # a settled automation pane whose result was merged already
            return _stop(run_dir, root, "automation_result", merged, result=result,
                         result_exists=bool(result and (run_dir / result).is_file()))
        if result and result in merged and (batch is None or batch.get("status") != "running"):
            _log(run_dir, {"event": "already_merged", "result": result})  # a second status event of the same pane
            continue
        if not result or not (run_dir / result).is_file():
            return _stop(run_dir, root, "no_result", merged, role=event.get("role"), batch=(batch or {}).get("id"),
                         detail="the pane stopped without a result file: read its screen once, then prompt the same order "
                                "once more or finalize the batch")
        try:
            outcome = state.merge_result(run_dir, run_dir / result, root)
        except HarnessError as exc:
            return _stop(run_dir, root, "merge_refused", merged, result=result, detail=str(exc)[:800])
        merged.append(result)
        _log(run_dir, {"event": "merged", "result": result, "returned": outcome.get("returned"),
                       "downgraded": outcome.get("downgraded_no_evidence")})
        if passive:
            try:
                passive(run_dir, root)
            except Exception as exc:  # noqa: BLE001 - a passive check failure is a note, never a stop
                _log(run_dir, {"event": "passive_checks_failed", "detail": str(exc)[:300]})
        if batch:
            critical = exec_queue.quick_stop(run_dir, batch["id"], root)
            if critical:
                return _stop(run_dir, root, "quick_stop", merged, batch=batch["id"], critical=critical)
        if outcome.get("returned"):
            exec_queue.build_queue(run_dir, root)
        if "automation" in (run.get("modules") or []):
            from scripts import automation_candidates
            try:
                fresh = automation_candidates.pending(run_dir, root)
            except (HarnessError, KeyError, ValueError) as exc:  # candidates never stop the execution by failing
                _log(run_dir, {"event": "candidates_failed", "detail": str(exc)[:300]})
                fresh = []
            if fresh:
                return _stop(run_dir, root, "candidates", merged,
                             candidates=[{"id": c["id"], "reason": c["reason"], "level": c["level"]} for c in fresh])


def render(outcome: dict) -> str:
    return json.dumps(outcome, ensure_ascii=False)
