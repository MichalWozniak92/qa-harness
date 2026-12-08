"""Run control without a model: qa.py stop (kill switch), qa.py resume (state check first) and the cleanup check
(gate 12). Brief section 8, "Interruption and resumption", rules 14 and 60.

stop: asks each executor pane that changed device settings to restore them (bounded wait), interrupts and closes
the run's panes, restores what scripts can restore (stay-awake, system proxy), deletes the run's Proxyman `qa-`
rules (and restores Proxyman tools and SSL domains it switched on), lists everything left for the tester and records it in run.json. It works from a second terminal.
resume: reads the real state (panes, devices, batches, created records, external writes) and returns the actions
in order: cleanup first, then the batches to merge, finalise or run again. It changes nothing.
"""
from __future__ import annotations

import subprocess
import time
from pathlib import Path

from scripts import android, devices, exec_queue, herdr_ctl, profile as profile_mod
from scripts.common import ROOT, HarnessError, iso, read_json

PLATFORMS = ("ios", "android")


def _sessions(run_dir: Path, root: Path) -> list[dict]:
    found = []
    for platform in PLATFORMS:
        if devices.session_path(run_dir, platform).is_file():
            found.append(devices.load_session(run_dir, platform, root))
    return found


def _needs_executor_cleanup(session: dict) -> bool:
    if session["released_at"]:
        return False
    proxy = session["proxy"]
    pending_proxy = proxy["method"] == "app_debug_menu" and proxy["status"] in {"set", "restore_pending"}
    system = proxy.get("system_proxy") or {}
    pending_proxy = pending_proxy or (session["platform"] == "ios" and system.get("status") in {"set", "restore_pending"})
    return pending_proxy or any(not s["restored"] and s["by"] == "executor" for s in session["settings"])


def cleanup_prompt(platform: str) -> str:
    return (f"STOP. Do not start another case. Restore every setting listed as not restored in device-session-{platform}.json "
            "(debug menu proxy, the iPhone's Wi-Fi proxy, account preferences, OS settings), confirm each with python3 qa.py "
            "device note ... --restored or python3 qa.py device proxy-confirm ... --restored [--channel system], close the "
            "agent-device session and end.")


def stop(run_dir: Path, by: str, root: Path = ROOT, herdr=None, hard: bool = False, runner=subprocess.run,
         mcp_factory=None, wait_ms: int | None = None) -> dict:
    from scripts import state
    run_dir = Path(run_dir).resolve()
    data = profile_mod.load(root)
    run = state.load(run_dir, "run.json", root)
    herdr = herdr or herdr_ctl.Herdr()
    actions, leftovers = [], []
    wait_ms = wait_ms if wait_ms is not None else (data.get("exec") or {}).get("cleanup_timeout_ms", 300000)
    sessions = {s["platform"]: s for s in _sessions(run_dir, root)}
    for pane in [p for p in run.get("panes", []) if p["status"] == "open" and p["kind"] == "agent"]:
        platform = pane["role"].replace("exec-", "")
        try:
            herdr_ctl.interrupt(run_dir, pane["role"], root, herdr)
            actions.append(f"interrupted {pane['role']}")
            session = sessions.get(platform)
            if not hard and session and _needs_executor_cleanup(session):
                time.sleep(1)
                herdr.call("agent", "prompt", pane["role"], cleanup_prompt(platform))
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline and herdr_ctl.agent_info(herdr, pane["role"])["agent_status"] not in {"working", "blocked"}:
                    time.sleep(1)
                herdr_ctl.pane_cache(root, pane["role"]).unlink(missing_ok=True)  # no batch limits during the cleanup
                event = herdr_ctl.wait_any(run_dir, wait_ms, root, herdr, roles=[pane["role"]], poll=5)
                actions.append(f"{pane['role']} cleanup: {event.get('event')}")
        except HarnessError as exc:
            leftovers.append(f"{pane['role']}: {exc}")
    try:
        closed = herdr_ctl.close(run_dir, None, root, herdr)
        actions += [f"closed pane {role}" for role in closed]
    except HarnessError as exc:
        leftovers.append(f"panes not closed: {exc}")
    for platform in sessions:
        try:
            session = devices.release(run_dir, platform, root, runner, force=True)
            actions.append(f"released {platform} device {session['device']['ref']}")
            leftovers += [f"{platform}: {item}" for item in session["cleanup"]["leftovers"]]
        except HarnessError as exc:
            leftovers.append(f"{platform} device not released: {exc}")
    from scripts import automation_agent  # the automation agent's simulator or emulator, when the run booted it (gate 12)
    try:
        actions += automation_agent.release(run_dir, root, runner)
    except HarnessError as exc:
        leftovers.append(f"automation target not released: {exc}")
    if profile_mod.module_enabled(data, "proxy"):
        from scripts import proxyman_rules
        rules = proxyman_rules.cleanup(run_dir, by, root, mcp_factory)  # rules, tools and SSL domains of the run (0.5.10)
        actions += [f"deleted Proxyman rule {name}" for name in rules.get("deleted", [])]
        actions += [f"restored Proxyman {item}" for item in rules.get("restored", [])]
        leftovers += rules.get("left", [])
    for record in state.read_records(run_dir, root):
        if record["cleanup"] == "pending":
            leftovers.append(f"created {record.get('type')} {record.get('id') or record['key']} ({record['marker']}): clean it up")
    stop_entry = state.record_stop(run_dir, by, actions, leftovers, root)
    return stop_entry


def cleanup_check(run_dir: Path, root: Path = ROOT, mcp_factory=None) -> list[str]:
    """Gate 12: proxy, settings and devices restored, panes closed, qa- rules gone, created records cleaned or listed."""
    from scripts import state
    run_dir = Path(run_dir)
    run = state.load(run_dir, "run.json", root)
    data = profile_mod.load(root)
    problems = []
    for session in _sessions(run_dir, root):
        if not session["released_at"]:
            problems.append(f"{session['platform']} device is still reserved: python3 qa.py device release")
        problems += [f"{session['platform']}: {item}" for item in session["cleanup"].get("leftovers", [])]
    web_session = run_dir / "browser-session-web.json"
    if web_session.is_file() and not read_json(web_session).get("released_at"):
        problems.append("the web browser session is still open: python3 qa.py web release <run>")
    problems += [f"pane {p['role']} is still open" for p in run.get("panes", []) if p["status"] == "open"]
    from scripts import automation_agent
    problems += automation_agent.open_targets(run_dir)
    if profile_mod.module_enabled(data, "proxy"):
        from scripts import proxyman_rules
        problems += proxyman_rules.check(run_dir, root, mcp_factory)
    problems += [f"created record {r['key']} not cleaned up" for r in state.read_records(run_dir, root) if r["cleanup"] == "pending"]
    return problems


def resume(run_dir: Path, root: Path = ROOT, herdr=None, runner=subprocess.run) -> dict:
    from scripts import state
    run_dir = Path(run_dir).resolve()
    run = state.load(run_dir, "run.json", root)
    herdr = herdr or herdr_ctl.Herdr()
    actions, facts = [], []
    sessions = _sessions(run_dir, root)
    connected = {d["ref"] for d in android.list_devices(runner) if d["state"] == "device"} if any(
        s["platform"] == "android" for s in sessions) else set()
    unreachable = {}
    from scripts import ios
    for session in [s for s in sessions if s["platform"] == "ios" and s["released_at"] is None]:
        # raises the CoreDevice tunnel of a reachable iPhone, else names the layer that failed (0.7.4)
        _device, problem = ios.connect(runner, session["device"]["serial"])
        if problem:
            unreachable[session["device"]["ref"]] = f": {problem['layer']}: {problem['detail']} -> {problem['fix']}"
        else:
            connected.add(session["device"]["ref"])
    for session in sessions:
        ref = session["device"]["ref"]
        if session["released_at"] is None:
            if ref not in connected:
                actions.append(f"reconnect the {session['platform']} device {ref} (gate 28) before anything else"
                               + unreachable.get(ref, ""))
            pending = [s["key"] for s in session["settings"] if not s["restored"]]
            if session["proxy"]["status"] in {"set", "restore_pending"}:
                pending.append("proxy")
            if (session["proxy"].get("system_proxy") or {}).get("status") in {"set", "restore_pending"}:
                pending.append("system proxy")
            if pending:
                actions.append(f"cleanup {session['platform']} first: restore {', '.join(pending)} (executor cleanup prompt)")
        facts.append(f"{session['platform']} device {ref}: released={bool(session['released_at'])}, cleanup={session['cleanup']['status']}")
    for pane in [p for p in run.get("panes", []) if p["status"] == "open"]:
        alive = pane["kind"] == "script" or herdr_ctl.agent_info(herdr, pane["role"])["agent_status"] != "missing"
        facts.append(f"pane {pane['role']}: {'alive' if alive else 'lost'}")
        if not alive:
            state.update_pane(run_dir, pane["role"], {"status": "lost", "closed_at": iso()}, root, pane["pane_id"])
            actions.append(f"start {pane['role']} again (python3 qa.py herdr start)")
    for batch in run.get("batches", []):
        result = run_dir / batch["result"] if batch.get("result") else None
        if batch["status"] in {"running", "interrupted"}:
            if result and result.is_file():
                actions.append(f"{batch['id']}: finalise the partial result (python3 qa.py exec finalize) and merge it; "
                               "cases without a result go back to the queue")
            else:
                actions.append(f"{batch['id']}: no result file; its cases return to the queue from their starting state "
                               "(python3 qa.py exec plan rebuilds it)")
        elif batch["status"] in {"pending", "ordered"}:
            facts.append(f"{batch['id']} {batch['executor']}: {batch['status']}")
    for record in state.read_records(run_dir, root):
        if record["state"] in {"planned", "created"} and record["cleanup"] == "pending":
            actions.append(f"check created record {record['key']} by its ID or the marker {record['marker']} before repeating "
                           f"case {record.get('case_id')} (rule 60)")
    for write in run.get("external_writes", []):
        if write["status"] == "planned":
            actions.append(f"read {write['system']} to see whether {write['key']} ({write['action']}) happened before retrying")
    if run["status"] != "active":
        actions.append(f"after the checks, the tester reactivates the run: python3 qa.py state status <run> active")
    return {"run_id": run["run_id"], "status": run["status"], "stop": run.get("stop"), "facts": facts, "actions": actions}


def render_resume(report: dict) -> str:
    lines = [f"Run {report['run_id']} is {report['status']}."]
    if report.get("stop"):
        lines.append(f"Stopped {report['stop']['at']} by {report['stop']['by']}; leftovers: {len(report['stop']['leftovers'])}")
    lines += [f"- {fact}" for fact in report["facts"]]
    lines += ["Actions in order:"] + [f"{n}. {a}" for n, a in enumerate(report["actions"], 1)] if report["actions"] else ["Nothing to repair."]
    return "\n".join(lines)


def status_text(run_dir: Path, root: Path = ROOT) -> str:
    return exec_queue.render_status(exec_queue.status(Path(run_dir), root))


def leftovers_text(stop_entry: dict) -> str:
    lines = [f"Run stopped at {stop_entry['at']} by {stop_entry['by']}."]
    lines += [f"done: {a}" for a in stop_entry["actions"]]
    lines += [f"LEFT FOR THE TESTER: {item}" for item in stop_entry["leftovers"]] or ["Nothing left: devices are back to the state before the run."]
    return "\n".join(lines)


def read_order(run_dir: Path, batch: dict) -> dict:
    return read_json(Path(run_dir) / batch["order"].replace(".md", ".json"))
