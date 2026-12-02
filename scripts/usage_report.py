"""Token, cost and time per role from Claude Code transcripts, and the run budget check (rule 44, gate 23).

Sources (step 0, A17): main and pane sessions write ~/.claude/projects/<cwd-slug>/<session_id>.jsonl,
background subagents write <session_id>/subagents/agent-<id>.jsonl with agentType in a .meta.json,
and claude -p runs report total_cost_usd, which harness scripts append to <run>/usage-print.jsonl.
Plan B when no transcript is found: the budget runs on elapsed time only.

What counts (decision 2026-11-29): tokens are input, cache writes and output (cache reads are reported apart and
weigh in through the list-price cost); minutes are the time the run's sessions worked (union of their working
intervals; a pause over 10 minutes between messages is not work, build step 3). The
profile's run_budget is the lite budget; a full run gets 1.5 times each limit (run_folder.FULL_BUDGET_FACTOR).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from scripts.common import ROOT, HarnessError, iso, now_utc, parse_iso, read_json, write_json_atomic

PROJECTS = Path.home() / ".claude" / "projects"


def project_slug_dir(cwd: str, projects: Path = PROJECTS) -> Path:
    return projects / re.sub(r"[/.]", "-", cwd)


def prices(root: Path = ROOT) -> dict:
    return read_json(Path(root) / "config/model-prices.json")


def _model_prices(model: str, table: dict) -> dict | None:
    model = table["aliases"].get(model, model)
    for name, entry in table["models"].items():
        if model == name or model.startswith(name):
            return entry
    return None


def message_cost(model: str, usage: dict, table: dict) -> float | None:
    entry = _model_prices(model, table)
    if entry is None:
        return None
    cache = usage.get("cache_creation") or {}
    write_1h = cache.get("ephemeral_1h_input_tokens", 0)
    write_5m = cache.get("ephemeral_5m_input_tokens", usage.get("cache_creation_input_tokens", 0) - write_1h)
    prompt = usage.get("input_tokens", 0) + usage.get("cache_read_input_tokens", 0) + write_5m + write_1h
    rates = entry
    if "long_prompt_threshold" in entry and prompt > entry["long_prompt_threshold"]:
        rates = dict(entry, **entry["long"])
    mult = table["cache_write_multipliers"]
    cost = (usage.get("input_tokens", 0) * rates["input"]
            + usage.get("output_tokens", 0) * rates["output"]
            + usage.get("cache_read_input_tokens", 0) * rates["cache_read"]
            + write_5m * rates["input"] * mult["5m"]
            + write_1h * rates["input"] * mult["1h"])
    return cost / 1_000_000


def transcript_usage(path: Path, table: dict, since: float | None = None, until: float | None = None) -> dict:
    """Sum usage of one transcript; streamed entries repeat a message ID, so the last one per ID counts. With `since` or
    `until` (epoch seconds) only entries inside that window count: a discovered session can work on two runs."""
    messages, times = {}, []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if since is not None or until is not None:
            try:
                at = parse_iso(entry["timestamp"]).timestamp()
            except (KeyError, TypeError, ValueError):
                continue
            if (since is not None and at < since) or (until is not None and at >= until):
                continue
        if entry.get("timestamp"):
            times.append(entry["timestamp"])
        message = entry.get("message") or {}
        if (entry.get("type") == "assistant" and message.get("usage") and message.get("id")
                and message.get("model") != "<synthetic>"):  # messages Claude Code inserts itself, no model call
            messages[message["id"]] = (message.get("model", ""), message["usage"])
    totals = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "tokens": 0, "cost_usd": 0.0,
              "unpriced_models": [], "messages": len(messages), "minutes": 0.0}
    for model, usage in messages.values():
        totals["input"] += usage.get("input_tokens", 0)
        totals["output"] += usage.get("output_tokens", 0)
        totals["cache_read"] += usage.get("cache_read_input_tokens", 0)
        totals["cache_write"] += usage.get("cache_creation_input_tokens", 0)
        cost = message_cost(model, usage, table)
        if cost is None:
            if model not in totals["unpriced_models"]:
                totals["unpriced_models"].append(model)
        else:
            totals["cost_usd"] += cost
    # Decision 2026-11-29: the token limit counts input, cache writes and output; cache reads (a tenth of the price,
    # 13M of the first real run's superagent tokens) are reported apart and weigh in through cost_usd.
    totals["tokens"] = totals["input"] + totals["output"] + totals["cache_write"]
    if times:
        totals["span"] = (min(times), max(times))
        totals["intervals"] = work_intervals(times)
        totals["minutes"] = sum((parse_iso(b) - parse_iso(a)).total_seconds() for a, b in totals["intervals"]) / 60
    return totals


IDLE_GAP_MINUTES = 10  # build step 3: a pane that waited overnight counted 558 minutes of "work"


def work_intervals(times: list[str], gap_minutes: float = IDLE_GAP_MINUTES) -> list[tuple[str, str]]:
    """Message times grouped into working intervals; a pause longer than gap_minutes ends an interval."""
    ordered = sorted(times, key=parse_iso)
    intervals, start, last = [], ordered[0], ordered[0]
    for moment in ordered[1:]:
        if (parse_iso(moment) - parse_iso(last)).total_seconds() > gap_minutes * 60:
            intervals.append((start, last))
            start = moment
        last = moment
    intervals.append((start, last))
    return intervals


def active_minutes(spans: list[tuple[str, str]]) -> float:
    """Minutes in which at least one session worked on the run (union of the sessions' first-to-last message)."""
    intervals = sorted((parse_iso(a), parse_iso(b)) for a, b in spans)
    total, current = 0.0, None
    for start, end in intervals:
        if current and start <= current[1]:
            current = (current[0], max(current[1], end))
            continue
        if current:
            total += (current[1] - current[0]).total_seconds()
        current = (start, end)
    if current:
        total += (current[1] - current[0]).total_seconds()
    return total / 60


def _add(role_totals: dict, role: str, usage: dict, session: str) -> None:
    slot = role_totals.setdefault(role, {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "tokens": 0,
                                         "cost_usd": 0.0, "minutes": 0.0, "sessions": [], "unpriced_models": []})
    for key in ("input", "output", "cache_read", "cache_write", "tokens", "cost_usd", "minutes"):
        slot[key] += usage.get(key, 0)
    slot["sessions"].append(session)
    slot["unpriced_models"] = sorted(set(slot["unpriced_models"]) | set(usage.get("unpriced_models", [])))


def discover_sessions(run: dict, root: Path = ROOT, projects: Path = PROJECTS) -> list[dict]:
    """Main session transcripts of the harness folder that name the run: the superagent does not know its session
    id, so a run started in an interactive session is found here (step 2: the first /qa-ticket run had no session)."""
    folder = project_slug_dir(str(Path(root).resolve()), projects)
    if not folder.is_dir():
        return []
    started = parse_iso(run["created_at"]).timestamp()
    needle = run["run_id"].encode()
    found = []
    for path in sorted(folder.glob("*.jsonl")):
        try:
            if path.stat().st_mtime < started or needle not in path.read_bytes():
                continue
        except OSError:
            continue
        found.append({"role": "superagent", "session_id": path.stem, "kind": "discovered", "transcript": str(path)})
    return found


def _related_runs(run_dir: Path) -> list[Path]:
    """The other runs of the same task folder (a parent and its retests)."""
    run_dir = Path(run_dir).resolve()
    return [p for p in run_dir.parent.iterdir() if p.is_dir() and p != run_dir and (p / "run.json").is_file()] \
        if run_dir.parent.is_dir() else []


def _window(run_dir: Path, run: dict) -> tuple[float | None, float | None]:
    """A discovered session counts until a retest of this run was created, and for a retest from its creation: a
    retest's folder and rows name the parent's run ID, and one interactive session often works on both (step 5 demo).
    A first run keeps the session's work before `qa.py start` (scope, ticket)."""
    since = parse_iso(run["created_at"]).timestamp() if run.get("parent_run_id") else None
    children = []
    for other in _related_runs(run_dir):
        if other.name.startswith(f"retest_{run['run_id']}_"):
            try:
                children.append(parse_iso(read_json(other / "run.json")["created_at"]).timestamp())
            except (HarnessError, KeyError, ValueError):
                continue
    return since, min(children) if children else None


def pane_sessions(run_dir: Path) -> list[dict]:
    """Sessions registered by the SessionStart hook of herdr panes (one per batch after /clear, build step 3)."""
    path = Path(run_dir) / "pane-sessions.jsonl"
    found = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if entry.get("session_id"):
                found[entry["session_id"]] = {"role": entry.get("role", "pane"), "session_id": entry["session_id"],
                                              "kind": "pane", "transcript": entry.get("transcript")}
    return list(found.values())


def collect(run_dir: Path, root: Path = ROOT, projects: Path = PROJECTS) -> dict:
    run_dir = Path(run_dir)
    run = read_json(run_dir / "run.json")
    table = prices(root)
    roles: dict = {}
    found = 0
    sessions = list(run.get("sessions", []))
    sessions += [s for s in pane_sessions(run_dir) if s["session_id"] not in {x["session_id"] for x in sessions}]
    known = {s["session_id"] for s in sessions}  # pane sessions live in the same project folder: never "superagent"
    known |= {s["session_id"] for other in _related_runs(run_dir) for s in pane_sessions(other)}
    sessions += [s for s in discover_sessions(run, root, projects) if s["session_id"] not in known]
    since, until = _window(run_dir, run)
    spans = []
    for session in sessions:
        window = {"since": since, "until": until} if session.get("kind") == "discovered" else {}
        path = Path(session["transcript"]) if session.get("transcript") else None
        if path is None:
            matches = list(projects.glob(f"*/{session['session_id']}.jsonl"))
            path = matches[0] if matches else None
        if path is None or not path.is_file():
            continue
        usage = transcript_usage(path, table, **window)
        if window and not usage["messages"]:
            continue
        found += 1
        spans.extend(usage.get("intervals") or [])
        _add(roles, session["role"], usage, session["session_id"])
        sub_dir = path.parent / session["session_id"] / "subagents"
        for sub in sorted(sub_dir.glob("agent-*.jsonl")) if sub_dir.is_dir() else []:
            meta_path = sub.with_suffix(".meta.json")
            meta = read_json(meta_path) if meta_path.is_file() else {}
            sub_usage = transcript_usage(sub, table, **window)
            if window and not sub_usage["messages"]:
                continue
            spans.extend(sub_usage.get("intervals") or [])  # a background role works while its main session waits
            _add(roles, meta.get("agentType", "subagent"), sub_usage, sub.stem)
    print_log = run_dir / "usage-print.jsonl"
    if print_log.is_file():
        for line in print_log.read_text(encoding="utf-8").splitlines():
            if line.strip():
                entry = json.loads(line)
                _add(roles, entry["role"], {"tokens": entry.get("tokens", 0), "cost_usd": entry.get("cost_usd", 0.0),
                                            "minutes": entry.get("minutes", 0.0)}, entry.get("label", "claude -p"))
                found += 1
    elapsed = (now_utc() - parse_iso(run["created_at"])).total_seconds() / 60
    totals = {
        "tokens": sum(r["tokens"] for r in roles.values()),
        "cache_read": sum(r.get("cache_read", 0) for r in roles.values()),
        "cost_usd": round(sum(r["cost_usd"] for r in roles.values()), 4),
        # Time the sessions worked on the run; elapsed time only without transcripts (an open run kept growing).
        "minutes": round(active_minutes(spans) if spans else elapsed, 1),
    }
    for slot in roles.values():
        slot["cost_usd"] = round(slot["cost_usd"], 4)
        slot["minutes"] = round(slot["minutes"], 1)
    return {"run_id": run["run_id"], "measured_at": iso(), "source": "transcripts" if found else "time_only",
            "roles": roles, "totals": totals}


def budget_check(run_dir: Path, root: Path = ROOT, projects: Path = PROJECTS) -> tuple[dict, list[str]]:
    """Write usage.json and the usage block of run.json; return the report and exceeded limits."""
    from scripts import state

    report = collect(run_dir, root, projects)
    write_json_atomic(Path(run_dir) / "usage.json", report)
    usage = {"tokens": int(report["totals"]["tokens"]), "cost_usd": float(report["totals"]["cost_usd"]),
             "minutes": float(report["totals"]["minutes"]), "measured_at": report["measured_at"],
             "source": report["source"]}
    exceeded = state.set_budget_usage(run_dir, usage, root)
    return report, exceeded


def render(report: dict, exceeded: list[str]) -> str:
    totals = report["totals"]
    lines = [f"Usage for run {report['run_id']} (source: {report['source']}): {totals['tokens']} tokens "
             f"(input, cache writes, output; {totals.get('cache_read', 0)} cache reads apart), "
             f"${totals['cost_usd']:.2f} list-price estimate, {totals['minutes']} min "
             + ("of session work" if report["source"] == "transcripts" else "elapsed")]
    for role, slot in sorted(report["roles"].items()):
        lines.append(f"  {role}: {slot['tokens']} tokens, ${slot['cost_usd']:.2f}, {len(slot['sessions'])} sessions"
                     + (f", unpriced models {slot['unpriced_models']}" if slot["unpriced_models"] else ""))
    if exceeded:
        lines.append(f"BUDGET EXCEEDED: {', '.join(exceeded)}. Stop and ask the tester whether to continue (rule 44).")
    return "\n".join(lines)


def subscription_limits(root: Path = ROOT) -> dict | None:
    """Latest subscription rate limits seen by a status line in this harness (open item after step 2: long jobs
    check the remaining limit). None when no session reported them."""
    folder = Path(root) / ".cache/context"
    newest, found = 0.0, None
    for path in folder.glob("*.json") if folder.is_dir() else []:
        try:
            data = read_json(path)
        except Exception:  # noqa: BLE001
            continue
        if data.get("rate_limits") and path.stat().st_mtime > newest:
            newest, found = path.stat().st_mtime, data["rate_limits"]
    return found


def limit_warning(root: Path = ROOT, threshold: float = 80.0) -> str | None:
    limits = subscription_limits(root)
    if not isinstance(limits, dict):
        return None
    high = []
    for name, entry in limits.items():
        pct = (entry or {}).get("used_percentage") if isinstance(entry, dict) else None
        if isinstance(pct, (int, float)) and pct >= threshold:
            high.append(f"{name} {pct:.0f}% used" + (f", resets {entry.get('resets_at')}" if entry.get("resets_at") else ""))
    return ("Subscription limit is high (" + "; ".join(high) + "): a long job may stop half way") if high else None
