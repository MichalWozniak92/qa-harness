"""qa.py commands of task step 4 and 7 (build step 3): devices, execution queue, herdr panes, run control, artifacts.

Registered into qa.py's parser by `register`. Every command runs without a model and prints a short, fixed-format
answer; the superagent and the executors read these answers instead of raw device or API output (rule 51).
"""
from __future__ import annotations

import json
from pathlib import Path

from scripts import profile as profile_mod
from scripts.common import ROOT, HarnessError


def _run(ref: str) -> Path:
    from scripts import run_folder
    return run_folder.resolve_run(ROOT, ref)


def _print(data) -> None:
    print(json.dumps(data, ensure_ascii=False) if not isinstance(data, str) else data)


# --- device --------------------------------------------------------------------------------------

def cmd_device(args) -> int:
    from scripts import devices, proxy_ctl
    op = args.op
    if op == "list":
        data = profile_mod.load(ROOT)
        found = devices.inventory(profile_mod.platforms(data))
        os_name = {"android": "Android", "ios": "iOS"}
        _print("\n".join(f"{d['platform']} {d['ref']} {d['state']} {d['kind']} {d.get('model', '')} "
                         f"{(os_name[d['platform']] + ' ' + d['os_version']) if d.get('os_version') else ''}".rstrip() for d in found)
               or "No device connected.")
        if any(d["state"] == "available" for d in found):
            _print("available: CoreDevice reaches the iPhone; its tunnel comes up at device health or the reservation")
        return 0
    if op == "health":
        from scripts import android, ios
        data = profile_mod.load(ROOT)
        platforms = profile_mod.platforms(data)
        code = 0
        targets = [("android", d["serial"], d["ref"]) for d in (android.list_devices() if "android" in platforms else [])]
        # an iPhone CoreDevice reaches counts too (its tunnel is raised by the check), a named one in any state: the
        # check then names the layer that failed instead of skipping the phone (0.7.4)
        targets += [("ios", d["udid"], d["ref"]) for d in (ios.list_physical() if "ios" in platforms else [])
                    if d["connected"] or d.get("reachable") or args.device]
        chosen = [t for t in targets if not args.device or args.device in t[1:]]
        if not chosen:
            _print(f"No device {args.device}: python3 qa.py device list shows the connected devices and their refs"
                   if args.device else "No device is connected or reachable: connect the phone with a data cable and "
                   "unlock it (gate 28); python3 qa.py device list")
            return 3
        for platform, serial, ref in chosen:
            result = devices.health(platform, serial, data, repair=not args.no_repair)
            _print(devices.render_health(platform, ref, result))
            code = max(code, 3 if result["status"] == "failed" else 0)
        return code
    run_dir = _run(args.run)
    platform = args.platform
    target = getattr(args, "target", "phone") or "phone"
    if op == "reserve":
        session = devices.reserve(run_dir, platform, args.device, ROOT, simulator=args.simulator)
        answer = {"device": session["device"]["ref"], "model": session["device"]["model"], "os": session["device"]["os_version"],
                  "build": session["build"], "health": session["health"]["status"], "proxy": session["proxy"]["method"]}
        if session.get("simulator"):
            sim = session["simulator"]
            answer["simulator"] = {"ref": sim["ref"], "name": sim["name"], "os": sim["os_version"], "build": sim["build"],
                                   "agent_device_session": sim["agent_device_session"]}
        _print(answer)
    elif op == "sim-boot-check":
        result = devices.sim_boot_check(run_dir, ROOT)
        _print(result)
        return 0 if result["status"] == "ok" else 3
    elif op == "condition":
        from scripts import device_conditions
        try:
            if args.confirm:
                result = device_conditions.confirm(run_dir, platform, args.condition, args.before, args.value, target,
                                                   args.restore, ROOT)
            elif args.restore:
                result = device_conditions.restore(run_dir, platform, args.condition, target, ROOT)
            elif args.read:
                result = {"condition": args.condition, "target": target,
                          "value": device_conditions.read(run_dir, platform, args.condition, target, ROOT)}
            else:
                result = device_conditions.set_condition(run_dir, platform, args.condition, args.value, target, ROOT)
        except device_conditions.ExecutorStep as step:
            _print({"executor_step": str(step).replace("<run>", str(args.run))})
            return 4
        _print(result)
    elif op == "fresh-install":
        from scripts import fresh_install
        try:
            if args.confirm:
                result = fresh_install.confirm(run_dir, platform, ROOT)
            elif args.resume:
                result = fresh_install.resume(run_dir, platform, ROOT)
            else:
                result = fresh_install.start(run_dir, platform, ROOT)
        except fresh_install.ExecutorStep as step:
            _print({"executor_step": str(step).replace("<run>", str(args.run))})
            return 4
        _print(result)
    elif op == "release":
        session = devices.release(run_dir, platform, ROOT, force=args.force)
        _print({"released": bool(session["released_at"]), "cleanup": session["cleanup"]})
        return 0 if session["released_at"] else 3
    elif op == "stay-awake":
        _print(devices.stay_awake(run_dir, platform, args.on, ROOT))
    elif op == "boot-check":
        result = devices.boot_check(run_dir, platform, ROOT)
        _print(result)
        return 0 if result["status"] == "ok" else 3
    elif op == "shot":
        if getattr(args, "design", None) and not args.case:
            raise HarnessError("--design belongs to a design comparison case (--case)")
        path = devices.shot(run_dir, platform, args.case or args.charter, args.label, ROOT, target=target)
        if getattr(args, "design", None):  # the same state for the Figma comparison (rule 41, build step 7)
            _print(str(devices.design_copy(run_dir, path, args.case, args.design, platform).relative_to(run_dir)))
        _print(str(path.relative_to(run_dir)))
    elif op == "tree":
        _print(str(devices.tree(run_dir, platform, args.case or args.charter, args.label, ROOT, target=target)
                   .relative_to(run_dir)))
    elif op == "record":
        path = devices.record(run_dir, platform, args.case or args.charter, args.action, ROOT, target_device=target)
        _print(str(path.relative_to(run_dir)) if path else "no recording file")
    elif op == "account":
        _print(devices.account(run_dir, platform, args.alias, ROOT))
    elif op == "type-secret":  # prints only "typed" or an error (0.7.6, rule 9)
        _print(devices.type_secret(run_dir, platform, args.alias, ROOT, target=target, delay_ms=args.delay_ms))
    elif op == "note":
        _print(devices.note(run_dir, platform, args.key, args.before, args.after, args.by, args.restored, args.text or "", ROOT,
                            target, account=args.account, field=args.field))
    elif op == "proxy":
        if args.action == "set":
            _print(proxy_ctl.set_proxy(run_dir, platform, ROOT, force=args.force))
        elif args.action == "restore":
            left = proxy_ctl.restore(run_dir, platform, ROOT)
            _print({"restored": left is None, "left": left})
        else:
            _print(devices.load_session(run_dir, platform, ROOT)["proxy"])
    elif op == "proxy-confirm":
        _print(proxy_ctl.confirm(run_dir, platform, args.before, args.after, args.restored, ROOT, channel=args.channel,
                                 by=args.by))
    elif op == "network":
        _print(proxy_ctl.network_check(run_dir, platform, ROOT))
    return 0


# --- exec ----------------------------------------------------------------------------------------

def cmd_exec(args) -> int:
    from scripts import exec_queue, maestro_run, state, validate_orders
    run_dir = _run(args.run)
    op = args.op
    if op == "plan":
        queue = exec_queue.build_queue(run_dir, ROOT, args.platform, args.repeat, args.drop_repeat, args.by)
        _print("\n".join(f"{b['id']} {b['executor']} {b['status']}{' ' + b['group'] if b.get('group') else ''}: "
                         f"{', '.join(b['cases'])}" for b in queue) or "Nothing to run.")
    elif op == "next":
        run = state.load(run_dir, "run.json", ROOT)
        if args.platform:
            _print(exec_queue.next_batch(run, args.platform) or {"next": None})
        else:
            group = exec_queue.next_group(run)
            _print({"next": [b["id"] for b in group], "group": group[0].get("group") if group else None})
    elif op == "api-order":
        order = exec_queue.write_api_order(run_dir, ROOT, args.case, args.payload)
        _print({"order": f"orders/exec-api-b{order['batch']}.md", "cases": [c["id"] for c in order["cases"]],
                "payloads": [p["file"] for p in order["payloads"]], "restore": list(order["restore"]), "writes": order["writes"]})
    elif op == "compare":
        from scripts import platform_comparison
        if args.classify:
            _print(platform_comparison.classify(run_dir, args.classify[0], args.classify[1], args.note or ""))
            return 0
        path, rows = platform_comparison.write(run_dir, ROOT)
        _print({"file": path.relative_to(run_dir).as_posix(), "rows": len(rows),
                "differ": [r["case"] for r in rows if r["difference"] == "differs"]})
    elif op == "order":
        order = exec_queue.write_order(run_dir, args.batch, ROOT, args.carry, args.note)
        stem = Path(order["result_path"]).stem
        _print({"order": f"orders/{stem}.md", "kind": order.get("kind", "cases"), "cases": [c["id"] for c in order["cases"]],
                "run_as": {c["id"]: c["run_as"] for c in order["cases"]}, "limits": order["limits"],
                "session_setup": order["session_setup"], "cleanup": order["cleanup"]})
    elif op == "validate":
        problems = validate_orders.check(run_dir, run_dir / args.order, ROOT)
        _print("\n".join(problems) or "order OK (gate 21)")
        return 3 if problems else 0
    elif op == "maestro":
        result = maestro_run.run(run_dir, args.case, args.platform, args.prefix, ROOT)
        _print({k: result[k] for k in ("case_id", "mode", "status", "flaky", "evidence", "junit", "debug_output", "report",
                                       "continuation_step", "continuation_state", "note") if k in result})
        return 0 if result["status"] == "PASS" and not result.get("flaky") else 3
    elif op == "skip":
        plan = state.load(run_dir, "plan.json", ROOT)
        ids = [c["id"] for c in plan["cases"] if args.platform in c["platforms"]] if args.all else args.case
        items = [{"id": i, "status": args.status, "reason": args.reason, **({"subtype": args.subtype} if args.subtype else {})}
                 for i in ids or []]
        _print({"preset": state.preset_results(run_dir, args.platform, items, ROOT)})
    elif op == "cleanup":
        batch = exec_queue.queue_cleanup(run_dir, args.platform, ROOT, args.note)
        _print(f"{batch['id']} {batch['executor']} cleanup {batch['status']} {batch['group']}: next python3 qa.py exec order "
               f"{args.run} {batch['id']}")
    elif op == "charter":
        _print(exec_queue.queue_charter(run_dir, args.charter, args.platform, ROOT, args.minutes))
    elif op == "finalize":
        result = exec_queue.finalize(run_dir, args.batch, args.subtype, args.reason, ROOT)
        _print({"result": f"{len(result['cleanup']['leftovers'])} leftovers" if result.get("kind") == "cleanup"
                else f"{len(result['cases'])} cases"})
    elif op == "drive":
        from scripts import exec_drive
        outcome = exec_drive.drive(run_dir, ROOT, minutes=args.minutes, wait_ms=args.wait_ms, platforms=args.platform)
        print(exec_drive.render(outcome))
        return 0 if outcome["stop"] == "queue_empty" else 3
    elif op == "quick-stop":
        found = exec_queue.quick_stop(run_dir, args.batch, ROOT)
        _print("\n".join(["GATE 18: a critical case failed; stop further batches and ask the tester:"] + found) if found
               else "gate 18: no critical failure")
        return 3 if found else 0
    return 0


# --- herdr ---------------------------------------------------------------------------------------

def cmd_herdr(args) -> int:
    from scripts import herdr_ctl
    op = args.op
    if op == "check":
        _print(herdr_ctl.check())
        return 0
    if op == "notify":
        _print(herdr_ctl.notify(args.title, args.body))
        return 0
    if op == "read":
        print(herdr_ctl.read_screen(args.role, args.lines))
        return 0
    run_dir = _run(args.run)
    if op == "start":
        _print(herdr_ctl.start(run_dir, args.role, ROOT, retest=args.retest, from_pane=args.pane))
    elif op == "start-manual":
        command = f"python3 qa.py manual {run_dir} --batch {args.batch}"
        result = herdr_ctl.start_script(run_dir, "exec-manual", command, ROOT, from_pane=args.pane, batch=args.batch)
        result["tell_the_tester"] = ("The exec-manual pane shows each case; answer with one letter after '>': "
                                     "c screenshot, r start/stop recording, p PASS, f FAIL, b BLOCKED, s skip, o note, q stop. "
                                     "A PASS needs a screenshot or recording. The pane closes itself at the end.")
        _print(result)
    elif op == "clear":
        _print(herdr_ctl.clear(run_dir, args.role, ROOT))
    elif op == "prompt":
        _print(herdr_ctl.prompt(run_dir, args.role, args.order, ROOT))
    elif op == "wait-any":
        _print(herdr_ctl.wait_any(run_dir, args.timeout_ms, ROOT, roles=args.role))
    elif op == "interrupt":
        _print(herdr_ctl.interrupt(run_dir, args.role, ROOT, hard=args.hard))
    elif op == "message":
        _print(herdr_ctl.message(run_dir, args.role, args.file, ROOT, interrupt_first=args.interrupt))
    elif op == "close":
        _print({"closed": herdr_ctl.close(run_dir, args.role, ROOT)})
    return 0


# --- run control, artifacts, environment, provenance, automation, ledger, manual, image -------------

def cmd_status(args) -> int:
    from scripts import run_control
    print(run_control.status_text(_run(args.run), ROOT))
    return 0


def cmd_stop(args) -> int:
    from scripts import run_control
    entry = run_control.stop(_run(args.run), args.by, ROOT, hard=args.hard)
    print(run_control.leftovers_text(entry))
    return 3 if entry["leftovers"] else 0


def cmd_resume(args) -> int:
    from scripts import run_control
    print(run_control.render_resume(run_control.resume(_run(args.run), ROOT)))
    return 0


def cmd_cleanup_check(args) -> int:
    from scripts import run_control
    problems = run_control.cleanup_check(_run(args.run), ROOT)
    print("\n".join(["Gate 12 open items:"] + problems) if problems else "Gate 12: cleanup complete")
    return 3 if problems else 0


def cmd_collect(args) -> int:
    from scripts import collect_artifacts
    run_dir = _run(args.run)
    if args.prune:
        data = profile_mod.load(ROOT)
        _print(collect_artifacts.prune(run_dir, args.case, args.platform, args.status or "", args.evidence or [],
                                       args.keep_all, data.get("artifact_keep_on_pass", "critical")))
        return 0
    summary = collect_artifacts.collect(run_dir, args.case, args.platform, args.start, args.end, args.status, ROOT,
                                        target=args.target)
    _print({"summary": f"artifacts/{args.case}/{args.platform}/collector-summary.json", "crash": summary["crash"],
            "error_lines": len(summary["error_lines"]), "files": len(summary["files"]), "flows": summary["flows"].get("count", 0)})
    return 0


def cmd_envcheck(args) -> int:
    from scripts import env_check
    run_dir = _run(args.run)
    report = env_check.check(run_dir, ROOT)
    print(env_check.render(report))
    if args.apply:
        outcome = env_check.apply(run_dir, report, ROOT)
        print(f"Preset BLOCKED before the batch: {outcome['preset']} (gate 31)")
        for item in outcome["kept"]:
            print(f"  kept {item['id']} on {item['platform']}: it already has {item['status']} (not an env check preset)")
        if outcome["lifted"]:
            print(f"Lifted env check presets: {len(outcome['lifted'])} (logged in run.json); queue them again with "
                  f"python3 qa.py exec plan {args.run}")
            for item in outcome["lifted"]:
                print(f"  lifted {item['id']} on {item['platform']}")
    return 0


def cmd_provenance(args) -> int:
    from scripts import provenance
    from scripts import app_repo
    run_dir = _run(args.run)
    entry = provenance.resolve(run_dir, args.platform, ROOT, args.commit, args.build, args.by)
    report = {k: entry.get(k) for k in ("label", "commit", "commit_source", "status", "note")}
    code = app_repo.compare_build(run_dir, args.platform, entry.get("commit"), ROOT)
    if code:  # the code the roles read against the build under test (decision 2026-12-03)
        report["code_read"] = code["note"]
    _print(report)
    return 0


AUTOMATION_OPS = ["index", "diff", "propose", "candidates", "decide", "target", "restart", "release", "order", "run", "validate",
                  "hierarchy", "merge", "lint", "gate", "probe", "review-order", "approve-assertions", "defect-check"]


def cmd_automation(args) -> int:
    """The automation module (build step 6): index, candidates, the agent's target, orders, runs and gate 17."""
    from scripts import (automation_agent, automation_candidates, automation_index, automation_lint, mutation_probe,
                         qa_db, state)
    op = args.op
    if op == "index":
        index = automation_index.build(ROOT)
        cases = automation_index.sync_db(ROOT, qa_db.db_path(ROOT))
        _print({"entries": {k: v["status"] + (" quarantine" if v.get("quarantine") else "") for k, v in index["entries"].items()},
                "testcases_indexed": cases})
        return 0
    if op == "lint":
        paths = ([args.run] if args.run else []) + list(args.paths or [])  # lint takes paths, no run
        report = automation_lint.lint(ROOT, paths or None, syntax=not args.no_syntax)
        _print(report if args.json else automation_lint.render(report))
        return 0 if report["ok"] else 3
    if not args.run:
        raise HarnessError(f"automation {op} needs the run")
    run_dir = _run(args.run)
    if op == "propose":
        _print(automation_index.propose_plan(ROOT, run_dir))
    elif op == "diff":
        _print(automation_index.plan_differences(ROOT, state.load(run_dir, "plan.json", ROOT)))
    elif op == "candidates":
        data = automation_candidates.refresh(run_dir, ROOT, project=args.project)
        _print(automation_candidates.to_json(data) if args.json else automation_candidates.render(data))
    elif op == "decide":
        if not (args.case and args.decision and args.by):
            raise HarnessError("automation decide needs --case, --decision and --by")
        for case in args.case:
            _print(automation_candidates.decide(run_dir, case, args.decision, args.by))
    elif op == "target":
        _print(automation_agent.target(run_dir, _platform(args), ROOT, args.commit, install=not args.no_install))
    elif op == "restart":
        _print(automation_agent.restart(run_dir, _platform(args), ROOT))
    elif op == "release":
        _print(automation_agent.release(run_dir, ROOT))
    elif op == "order":
        _print(automation_agent.order(run_dir, args.case or [], _platform(args), ROOT, fix_commit=args.fix_commit))
    elif op == "run":
        if not args.flow:
            raise HarnessError("automation run needs --flow <path under automation/maestro>")
        outcome = automation_agent.run_flow(run_dir, automation_agent._flow_path(ROOT, args.flow), _platform(args), "debug", ROOT)
        _print({k: outcome.get(k) for k in ("passed", "junit", "debug_output", "failure", "report", "infrastructure", "next")
                if outcome.get(k) is not None})
        return 0 if outcome["passed"] else 3
    elif op == "validate":
        result = automation_agent.validate(run_dir, _one_case(args), _platform(args), ROOT)
        _print({k: result[k] for k in ("case", "platform", "flow", "consecutive_green", "passed", "infrastructure", "next", "path")
                if k in result})
        return 0 if result["passed"] else 3
    elif op == "hierarchy":
        _print(automation_agent.hierarchy(run_dir, _platform(args), ROOT))
    elif op == "merge":
        if not args.result:
            raise HarnessError("automation merge needs --result results/exec-auto-<platform>-b<n>.json")
        _print(automation_agent.merge(run_dir, args.result, ROOT))
    elif op == "gate":
        result = automation_lint.gate(run_dir, _one_case(args), ROOT)
        _print(automation_lint.render_gate(result))
        return 0 if result["passed"] else 3
    elif op == "probe":
        result = mutation_probe.probe(run_dir, _one_case(args), _platform(args), ROOT, by=args.by or "superagent")
        _print({k: result.get(k) for k in ("case", "platform", "verdict", "detail", "rule", "flows_hit", "junit")})
        return 0 if result["verdict"] in {"killed_in_assertion", "not_applicable"} else 3
    elif op == "review-order":
        _print(automation_agent.review_order(run_dir, args.case or [], ROOT))
    elif op == "approve-assertions":
        if not args.by:
            raise HarnessError("approve-assertions needs --by <tester> after the tester's decision (rule 63)")
        _print(automation_lint.approve_assertions(run_dir, _one_case(args), args.by))
    elif op == "defect-check":
        result = automation_agent.defect_check(run_dir, _one_case(args), _platform(args), args.fix_commit, ROOT,
                                               unbuildable=args.unbuildable)
        _print({k: result.get(k) for k in ("case", "verdict", "detail", "fix_commit", "before_commit")})
        return 0 if result["verdict"] in {"proven", "unbuildable"} else 3
    return 0


def _platform(args) -> str:
    if not args.platform:
        raise HarnessError("give --platform ios|android")
    return args.platform


def _one_case(args) -> str:
    if not args.case or len(args.case) != 1:
        raise HarnessError("give exactly one --case L-<hex>")
    return args.case[0]


def cmd_ledger(args) -> int:
    from scripts import automation_index, execution_ledger, qa_db
    if args.op == "sync":
        _print({"indexed": execution_ledger.sync_db(ROOT, qa_db.db_path(ROOT))})
    elif args.op == "stats":
        _print(execution_ledger.stats(ROOT, args.case, automation_index.profile_quarantine(ROOT)))
    else:
        _print(execution_ledger.summary(ROOT))
    return 0


def cmd_manual(args) -> int:
    from scripts import manual_run
    manual_run.run(_run(args.run), args.batch, ROOT)
    return 0


def cmd_mask_accounts(args) -> int:
    from scripts import account_mask
    _print(account_mask.mask_run(_run(args.run), ROOT))
    return 0


def cmd_image(args) -> int:
    from scripts import image_prep
    run_dir = _run(args.run)
    if args.op == "frames":  # a message shown briefly: recording frames read by OCR (frames.py, gate 27)
        from scripts import frames
        item = getattr(args, "finding", None)
        if bool(args.case) == bool(item):
            raise HarnessError("image frames takes --case or --finding (one of them), with --platform and --recording")
        if not (args.platform and args.recording):
            raise HarnessError("image frames needs --platform and --recording")
        _print(frames.extract(run_dir, args.case or item, args.platform, args.recording, args.fps))
        return 0
    if not args.file:
        raise HarnessError("image prep needs a file")
    source = Path(args.file)
    if not source.is_absolute():  # relative to the run folder, or to the harness root (rehearsal: doubled run path)
        source = run_dir / source if (run_dir / source).exists() or not (ROOT / source).exists() else ROOT / source
    print(image_prep.prep(run_dir, source, args.max, args.crop).relative_to(run_dir))
    return 0


def cmd_api(args) -> int:
    from scripts import api_run, api_token, state
    run_dir = _run(args.run)
    if args.op == "tokens":
        data = profile_mod.load(ROOT)
        run = state.load(run_dir, "run.json", ROOT)
        account = api_run.account_for(ROOT, run, args.platform, args.account)
        try:
            found = api_token.describe(data, run.get("environment") or data.get("default_environment"), args.platform, account)
        except api_token.TokenUnavailable as exc:
            _print({"tokens": [], "unblock": str(exc)})
            return 4
        _print({"tokens": found})
        return 0
    if args.op == "run" and args.dry_run:
        result = api_run.dry_run(run_dir, Path(args.test), ROOT)
        _print(result)
        return 0 if result["status"] == "ready" else 1
    if args.op == "run":
        result = api_run.run_test(run_dir, Path(args.test), args.case, args.platform, args.kind, args.account, root=ROOT)
    elif args.op == "restore":
        result = api_run.restore(run_dir, args.account, args.platform, ROOT)
    else:
        result = api_run.check(run_dir, args.case, args.platform, "state" if args.op == "check" else "setup", ROOT,
                               ui_step_at=args.ui_step_at, account=args.account)
    _print(api_run.render(result))
    return {"PASS": 0, "FAIL": 1}.get(result["status"], 4)


def cmd_build_sim(args) -> int:
    from scripts import build_sim
    run_dir = _run(args.run) if args.run else None
    result = build_sim.build(ROOT, run_dir, args.commit, rebuild=args.rebuild)
    _print(build_sim.summary(result))
    if args.install:
        if run_dir is None:
            raise SystemExit("--install needs the run folder")
        _print(build_sim.install(run_dir, result, ROOT))
    return 0


def register(sub) -> None:
    s = sub.add_parser("api", help="API tests with the borrowed session token: tokens, run, check (rule 59), setup, restore")
    ops = s.add_subparsers(dest="op", required=True)
    o = ops.add_parser("tokens"); o.add_argument("run"); o.add_argument("--platform"); o.add_argument("--account")
    o = ops.add_parser("run"); o.add_argument("run"); o.add_argument("test"); o.add_argument("--case"); o.add_argument("--platform")
    o.add_argument("--kind", choices=["api", "state", "setup", "restore", "payload"], default="api"); o.add_argument("--account")
    o.add_argument("--dry-run", action="store_true", help="collect only: syntax, imports and fixtures, no request")
    for name in ("check", "setup"):
        o = ops.add_parser(name); o.add_argument("run"); o.add_argument("--case", required=True)
        o.add_argument("--platform", required=True); o.add_argument("--account")
        o.add_argument("--ui-step-at", help="start of the case or time of the UI step (default: the running batch's start, "
                                            "at most 15 minutes back)")
    o = ops.add_parser("restore"); o.add_argument("run"); o.add_argument("--account", required=True)
    o.add_argument("--platform", help="default: the platform whose run account it is (run.json accounts)")
    s.set_defaults(handler=cmd_api)

    s = sub.add_parser("build-sim", help="iOS simulator build of the commit under test from the app repository (gate 2)")
    s.add_argument("run", nargs="?"); s.add_argument("--commit"); s.add_argument("--install", action="store_true")
    s.add_argument("--rebuild", action="store_true")
    s.set_defaults(handler=cmd_build_sim)

    s = sub.add_parser("device", help="Devices: list, health (gate 28), reserve, release, evidence, proxy (build step 3)")
    ops = s.add_subparsers(dest="op", required=True)
    ops.add_parser("list")
    o = ops.add_parser("health"); o.add_argument("--device"); o.add_argument("--no-repair", action="store_true")
    o = ops.add_parser("proxy"); o.add_argument("action", choices=["set", "restore", "status"]); o.add_argument("run")
    o.add_argument("--platform", required=True); o.add_argument("--force", action="store_true")
    for name in ("reserve", "release", "stay-awake", "boot-check", "sim-boot-check", "shot", "tree", "record", "note", "account",
                 "type-secret", "proxy-confirm", "network", "condition", "fresh-install"):
        o = ops.add_parser(name); o.add_argument("run"); o.add_argument("--platform", required=name != "sim-boot-check",
                                                                        default="ios")
        if name in {"shot", "tree", "record", "note", "condition", "type-secret"}:
            o.add_argument("--target", choices=["phone", "simulator"], default="phone",
                           help="iOS: the iPhone (default) or the simulator of the session")
        if name == "reserve":
            o.add_argument("--device")
            o.add_argument("--simulator", action="store_true", help="iOS: also reserve a simulator for cases with automation")
        elif name == "condition":
            o.add_argument("condition", choices=["airplane", "dark_mode", "text_size", "rotation", "language", "slow_network"])
            o.add_argument("value", nargs="?", help="default: airplane on, dark_mode dark, text_size extra-extra-large, "
                                                    "rotation landscape, language pl, slow_network gsm")
            g = o.add_mutually_exclusive_group()
            g.add_argument("--restore", action="store_true", help="put back the value recorded before")
            g.add_argument("--read", action="store_true")
            o.add_argument("--confirm", action="store_true", help="the executor changed it on the device itself")
            o.add_argument("--before", help="with --confirm: the value before the executor's change")
        elif name == "release":
            o.add_argument("--force", action="store_true")
        elif name == "fresh-install":
            g = o.add_mutually_exclusive_group()
            g.add_argument("--resume", action="store_true", help="iOS: go on after the tester unlocked the restarted iPhone")
            g.add_argument("--confirm", action="store_true", help="iOS: the build is installed from TestFlight, not launched")
        elif name == "stay-awake":
            g = o.add_mutually_exclusive_group(required=True)
            g.add_argument("--on", dest="on", action="store_true"); g.add_argument("--off", dest="on", action="store_false")
        elif name in {"shot", "tree", "record"}:
            item = o.add_mutually_exclusive_group(required=True)  # a case, or a charter session on a phone (exploration P2)
            item.add_argument("--case"); item.add_argument("--charter", help="CH-<n>: evidence of an exploratory session")
            if name == "record":
                o.add_argument("action", choices=["start", "stop"])
            else:
                o.add_argument("--label", required=True)
            if name == "shot":
                o.add_argument("--design", help="<screen>__<state> of a design comparison case: also saved as "
                                                "design/app/<case>__<screen>__<state>__<platform>.png (rule 41)")
        elif name == "note":
            o.add_argument("--key", required=True); o.add_argument("--before"); o.add_argument("--after")
            o.add_argument("--by", default="executor", choices=["script", "executor", "tester"])
            o.add_argument("--restored", action="store_true"); o.add_argument("--text")
            o.add_argument("--account", help="alias of the account an account-level setting belongs to (an API restore covers it)")
            o.add_argument("--field", help="the setting's API field (api.state_fields)")
        elif name == "proxy-confirm":
            o.add_argument("--before"); o.add_argument("--after"); o.add_argument("--restored", action="store_true")
            o.add_argument("--channel", choices=["app", "system"], default="app",
                           help="system: the system (Wi-Fi) part of proxy_method app_debug_menu+system")
            o.add_argument("--by", choices=["executor", "tester"], default="executor",
                           help="tester: a change the tester made by hand (e.g. the debug menu proxy switched off)")
        elif name == "account":
            o.add_argument("--alias", required=True)
        elif name == "type-secret":
            o.add_argument("--alias", required=True, help="the run's test account whose stored password goes into the "
                                                          "focused field; prints only 'typed' or an error")
            o.add_argument("--delay-ms", type=int, help="iOS: delay between typed characters")
    s.set_defaults(handler=cmd_device)

    s = sub.add_parser("exec", help="Execution queue: plan, next, order (gate 21), drive, cleanup, maestro, skip, finalize, quick-stop")
    ops = s.add_subparsers(dest="op", required=True)
    o = ops.add_parser("plan"); o.add_argument("run"); o.add_argument("--platform", action="append")
    o.add_argument("--repeat", action="append", help="L-x or L-x:<platform>: queue a case with a result again (kept in "
                   "run.json until a newer result merges)")
    o.add_argument("--drop-repeat", action="append", help="L-x or L-x:<platform>: withdraw an open repeat request")
    o.add_argument("--by", default="superagent", help="who asked for the repeat (recorded in run.json)")
    o = ops.add_parser("next"); o.add_argument("run"); o.add_argument("--platform")
    o = ops.add_parser("api-order"); o.add_argument("run"); o.add_argument("--case", action="append")
    o.add_argument("--payload", action="append", help="\"<scenario>|<METHOD> <path>|<the change>\": a mocked payload the API "
                   "executor writes to payloads/mocked/<scenario>.json (build step 8, skill qa-mocks)")
    o = ops.add_parser("compare"); o.add_argument("run")
    o.add_argument("--classify", nargs=2, metavar=("CASE", "DIFFERENCE"), help="product or setup for a differing row")
    o.add_argument("--note")
    o = ops.add_parser("order"); o.add_argument("run"); o.add_argument("batch"); o.add_argument("--carry", action="append")
    o.add_argument("--note", action="append")
    o = ops.add_parser("validate"); o.add_argument("run"); o.add_argument("order")
    o = ops.add_parser("maestro"); o.add_argument("run"); o.add_argument("--case", required=True)
    o.add_argument("--platform", required=True); o.add_argument("--prefix", action="store_true")
    o = ops.add_parser("skip"); o.add_argument("run"); o.add_argument("--platform", required=True)
    o.add_argument("--case", action="append"); o.add_argument("--all", action="store_true")
    o.add_argument("--status", default="NOT_RUN", choices=["NOT_RUN", "NOT_APPLICABLE"])
    o.add_argument("--subtype", default="out_of_scope"); o.add_argument("--reason", required=True)
    o = ops.add_parser("cleanup", help="queue a cleanup-only batch for a platform whose last cleanup did not finish")
    o.add_argument("run"); o.add_argument("--platform", required=True, choices=["ios", "android", "web"]); o.add_argument("--note")
    o = ops.add_parser("charter", help="queue an exploratory session of a plan charter (web: build step 7; ios and android: exploration P2)")
    o.add_argument("run"); o.add_argument("--charter", required=True)
    o.add_argument("--platform", default="web", choices=["web", "ios", "android"])
    o.add_argument("--minutes", type=float, help="this session's time box (a second session the tester extended), else the charter's")
    o = ops.add_parser("finalize"); o.add_argument("run"); o.add_argument("batch"); o.add_argument("--reason", required=True)
    o.add_argument("--subtype", default="batch_limit")
    o = ops.add_parser("quick-stop"); o.add_argument("run"); o.add_argument("batch")
    o = ops.add_parser("drive", help="the dispatch loop as a script; returns only at a decision point (decision 2026-12-02)")
    o.add_argument("run"); o.add_argument("--platform", action="append"); o.add_argument("--minutes", type=float, default=240)
    o.add_argument("--wait-ms", type=int, default=540000)
    s.set_defaults(handler=cmd_exec)

    s = sub.add_parser("herdr", help="herdr panes: check, start, clear, prompt, message, wait-any, interrupt, close, notify, read")
    ops = s.add_subparsers(dest="op", required=True)
    ops.add_parser("check")
    o = ops.add_parser("notify"); o.add_argument("title"); o.add_argument("--body", default="")
    o = ops.add_parser("read"); o.add_argument("role"); o.add_argument("--lines", type=int, default=120)
    o = ops.add_parser("start"); o.add_argument("run"); o.add_argument("role"); o.add_argument("--retest", action="store_true")
    o.add_argument("--pane", help="Split this pane instead of the current one")
    o = ops.add_parser("start-manual"); o.add_argument("run"); o.add_argument("--batch", required=True); o.add_argument("--pane")
    o = ops.add_parser("clear"); o.add_argument("run"); o.add_argument("role")
    o = ops.add_parser("prompt"); o.add_argument("run"); o.add_argument("role"); o.add_argument("--order", required=True)
    o = ops.add_parser("wait-any"); o.add_argument("run"); o.add_argument("--timeout-ms", type=int, default=540000)
    o.add_argument("--role", action="append")
    o = ops.add_parser("interrupt"); o.add_argument("run"); o.add_argument("role"); o.add_argument("--hard", action="store_true")
    o = ops.add_parser("message", help="send a pane one message file orders/<role>-msg-<n>.md (exec.pane_messages, rule 54)")
    o.add_argument("run"); o.add_argument("role"); o.add_argument("--file", required=True)
    o.add_argument("--interrupt", action="store_true", help="a pane with an open dialog: close it (Esc) first")
    o = ops.add_parser("close"); o.add_argument("run"); o.add_argument("--role", action="append")
    s.set_defaults(handler=cmd_herdr)

    s = sub.add_parser("status", help="Run status per platform from run.json and results, no model (brief section 8)")
    s.add_argument("run"); s.set_defaults(handler=cmd_status)
    s = sub.add_parser("stop", help="Kill switch: stop panes, restore devices, delete qa- rules, list leftovers")
    s.add_argument("run"); s.add_argument("--by", default="tester"); s.add_argument("--hard", action="store_true")
    s.set_defaults(handler=cmd_stop)
    s = sub.add_parser("resume", help="Check the real state of an interrupted run before anything is repeated (rule 60)")
    s.add_argument("run"); s.set_defaults(handler=cmd_resume)
    s = sub.add_parser("cleanup-check", help="Gate 12: devices, proxy, panes, Proxyman rules and created records")
    s.add_argument("run"); s.set_defaults(handler=cmd_cleanup_check)

    s = sub.add_parser("collect", help="Artifact collector for one case window; --prune applies artifact_keep_on_pass")
    s.add_argument("run"); s.add_argument("--case", required=True); s.add_argument("--platform", required=True)
    s.add_argument("--start"); s.add_argument("--end"); s.add_argument("--status")
    s.add_argument("--prune", action="store_true"); s.add_argument("--evidence", action="append"); s.add_argument("--keep-all", action="store_true")
    s.add_argument("--target", choices=["phone", "simulator"], default="phone", help="iOS: the iPhone or the simulator")
    s.set_defaults(handler=cmd_collect)

    s = sub.add_parser("envcheck", help="Gate 31: environment services and test accounts before the first batch")
    s.add_argument("run"); s.add_argument("--apply", action="store_true",
                                          help="Write BLOCKED for dependent cases and lift env check presets of dependencies that answer now")
    s.set_defaults(handler=cmd_envcheck)

    s = sub.add_parser("provenance", help="Gate 2: installed build and its commit (CI, distribution, or stated by the tester)")
    s.add_argument("run"); s.add_argument("--platform", required=True); s.add_argument("--commit"); s.add_argument("--build")
    s.add_argument("--by"); s.set_defaults(handler=cmd_provenance)

    s = sub.add_parser("automation", help="Automation module: index | candidates | decide | target | release | order | run | "
                                          "validate | hierarchy | merge | lint | gate | probe | review-order | "
                                          "approve-assertions | defect-check | diff | propose (build step 6, gate 17)")
    s.add_argument("op", choices=AUTOMATION_OPS); s.add_argument("run", nargs="?")
    s.add_argument("paths", nargs="*", help="lint: files (default: all of automation/)")
    s.add_argument("--case", action="append"); s.add_argument("--platform", choices=["ios", "android"])
    s.add_argument("--decision", choices=["accepted", "rejected", "deferred"]); s.add_argument("--by")
    s.add_argument("--commit"); s.add_argument("--no-install", action="store_true"); s.add_argument("--flow")
    s.add_argument("--result"); s.add_argument("--project", action="store_true"); s.add_argument("--json", action="store_true")
    s.add_argument("--no-syntax", action="store_true"); s.add_argument("--fix-commit"); s.add_argument("--unbuildable")
    s.set_defaults(handler=cmd_automation)

    s = sub.add_parser("ledger", help="Execution ledger: summary | stats [--case L-x] | sync (verified rows after the final "
                                      "status; runner rows of automation runs feed the flaky rate, rule 50)")
    s.add_argument("op", choices=["summary", "stats", "sync"]); s.add_argument("--case"); s.set_defaults(handler=cmd_ledger)

    s = sub.add_parser("manual", help="exec-manual pane script: guides the tester through their cases (no model)")
    s.add_argument("run"); s.add_argument("--batch", required=True); s.set_defaults(handler=cmd_manual)

    s = sub.add_parser("mask-accounts", help="Mask test account identifiers in a run folder: screenshots from their trees, "
                                             "screenshots without a tree and recordings by OCR (removed when they cannot "
                                             "be checked), text files, run-results.json")
    s.add_argument("run")
    s.set_defaults(handler=cmd_mask_accounts)

    s = sub.add_parser("image", help="image prep <run> <file> [--crop x,y,w,h]: shrink and crop before a model views it; "
                                     "image frames <run> --case L-x --platform p --recording <file>: OCR of recording frames")
    s.add_argument("op", choices=["prep", "frames"]); s.add_argument("run"); s.add_argument("file", nargs="?")
    s.add_argument("--crop"); s.add_argument("--max", type=int, default=1280)
    s.add_argument("--case"); s.add_argument("--finding", help="An exploration finding F-<n> instead of --case")
    s.add_argument("--platform", choices=["ios", "android"]); s.add_argument("--recording")
    s.add_argument("--fps", type=float, default=4.0)
    s.set_defaults(handler=cmd_image)
