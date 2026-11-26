#!/usr/bin/env python3
"""QA harness command line. Local only: no external writes. Run it as `python3 qa.py ...` (the sandbox
exclusion and the guard hooks match that exact form)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from scripts import doctor as doctor_mod
from scripts import init_project, profile as profile_mod, qa_db, run_folder, state, tool_versions, upgrade as upgrade_mod
from scripts import usage_report
from scripts.common import ROOT, HarnessError

LATER = {
    "status": 3, "stop": 3, "resume": 3, "suite": 6, "traces": 9, "retention": 9, "sync": 2, "enrich": 2,
    "daily": 5, "eval": 2, "handoff-check": 5,
}


def cmd_doctor(args) -> int:
    text, code = doctor_mod.render(doctor_mod.run(ROOT, versions_only=args.versions))
    print(text)
    return code


def cmd_init(args) -> int:
    result = init_project.apply(Path(args.answers), ROOT, change=args.change)
    print(f"Modules: {', '.join(result['modules'])}")
    if args.change:
        print(f"Added: {', '.join(result['added']) or '-'}; removed: {', '.join(result['removed']) or '-'}")
    print(f"MCP servers in .mcp.json: {', '.join(result['mcp_servers']) or 'none'}")
    if result["excluded_in"]:
        print(f"Harness folder excluded from the application repository in {result['excluded_in']}")
    print("Next: python3 qa.py doctor")
    return 0


def cmd_start(args) -> int:
    run_dir = run_folder.create_run(ROOT, args.issue, args.mode, args.environment, args.platform, args.parent, args.parallel)
    print(run_dir)
    print("Run folder created (0700). The superagent continues with the /qa-ticket procedure; nothing was executed.")
    return 0


def _run(ref: str) -> Path:
    return run_folder.resolve_run(ROOT, ref)


def cmd_state(args) -> int:
    run_dir = _run(args.run)
    op = args.op
    if op == "show":
        print(state.summary(run_dir, ROOT))
    elif op == "step":
        step = state.set_step(run_dir, args.step_id, args.status, args.note, args.output, ROOT)
        print(f"{step['id']}: {step['status']}")
    elif op == "status":
        state.set_status(run_dir, args.status, ROOT)
        print(f"run status: {args.status}")
    elif op == "consent":
        entry = state.add_consent(run_dir, args.action, args.scope, args.by, args.note, ROOT)
        print(f"consent {entry['id']} recorded: {entry['action']}")
    elif op == "external-write":
        entry = state.external_write(run_dir, args.key, args.system, args.action, args.target, args.status, args.result, ROOT)
        print(f"{entry['key']}: {entry['status']}")
    elif op == "record":
        fields = {"key": args.key, "type": args.type, "case_id": args.case, "environment": args.environment, "step": args.step,
                  "id": args.id, "state": args.state, "cleanup": args.cleanup}
        entry = state.record(run_dir, fields, ROOT)
        print(f"{entry['key']}: {entry['state']}, cleanup {entry['cleanup']}")
    elif op == "lock":
        state.lock_resource(run_dir, args.resource, args.kind, args.holder, ROOT)
        print(f"locked {args.resource} for {args.holder}")
    elif op == "unlock":
        state.unlock_resource(run_dir, args.resource, ROOT)
        print(f"unlocked {args.resource}")
    elif op == "session":
        state.add_session(run_dir, args.role, args.session_id, args.kind, args.transcript, ROOT)
        print(f"session {args.session_id} registered for {args.role}")
    elif op == "merge":
        path = Path(args.file)
        folder = path.parent.name if path.parent.name in {"results", "proposals"} else ("results" if path.name.startswith("exec-") else "proposals")
        outcome = state.merge_result(run_dir, path, ROOT) if folder == "results" else state.merge_proposal(run_dir, path, ROOT)
        print(json.dumps(outcome))
    elif op == "accept-plan":
        plan = state.accept_plan(run_dir, args.by, ROOT)
        print(f"plan accepted by {plan['accepted_by']} ({len(plan['cases'])} cases)")
    elif op == "accept-risk":
        state.accept_risk(run_dir, args.risk, args.cases or [], args.platforms or [], args.by, args.link, ROOT)
        print("risk acceptance recorded; test statuses are unchanged")
    elif op == "failed-fix":
        count = state.failed_fix(run_dir, ROOT)
        print(f"failed fixes: {count}" + ("; stop, propose /clear and a better prompt (rule 34)" if count >= 2 else ""))
    elif op == "requests":
        for name, data in state.list_requests(run_dir, ROOT):
            print(f"{name}: {data['role']} ({data['requested_by']}): {data['reason']}")
    elif op == "resolve-request":
        state.resolve_request(run_dir, args.name, args.status, args.resolution, ROOT)
        print(f"{args.name}: {args.status}")
    return 0


def cmd_budget(args) -> int:
    report, exceeded = usage_report.budget_check(_run(args.run), ROOT)
    print(usage_report.render(report, exceeded))
    return 3 if exceeded else 0


def cmd_stats(args) -> int:
    if args.list:
        for query in qa_db.list_queries(ROOT):
            print(f"{query.get('name')}: {query.get('description')} [params: {query.get('params')}]")
        return 0
    data = profile_mod.load(ROOT)
    params = dict(item.split("=", 1) for item in args.param or [])
    result = qa_db.stats(ROOT, data, args.name, args.sql, params)
    print(json.dumps(result) if args.json else qa_db.render(result))
    return 0


def cmd_db(args) -> int:
    version = qa_db.init(ROOT)
    print(f"database ready at {qa_db.DB_PATH} (schema version {version})")
    return 0


def cmd_update(args) -> int:
    if not args.check:
        print("qa.py update --apply arrives in build step 9; use --check")
        return 2
    print(tool_versions.render_updates(tool_versions.check_updates(ROOT)))
    return 0


def cmd_upgrade(args) -> int:
    result = upgrade_mod.upgrade(ROOT, allow_major=args.allow_major)
    print(json.dumps(result, indent=2))
    return 0


def cmd_version(args) -> int:
    print(run_folder.harness_version(ROOT))
    return 0


def cmd_later(args) -> int:
    print(f"qa.py {args.command} arrives in build step {LATER[args.command]}.")
    return 2


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("doctor", help="Check local setup for the enabled modules (gate 25)")
    s.add_argument("--versions", action="store_true", help="Profile, tool versions and remotes only")
    s.set_defaults(handler=cmd_doctor)

    s = sub.add_parser("init", help="Apply /qa-init interview answers (modules, profile, .mcp.json)")
    s.add_argument("--answers", required=True)
    s.add_argument("--change", action="store_true", help="Change modules of an existing deployment")
    s.set_defaults(handler=cmd_init)

    s = sub.add_parser("start", help="Create a private run folder")
    s.add_argument("issue", nargs="?")
    s.add_argument("--mode", default="lite")
    s.add_argument("--environment")
    s.add_argument("--platform", action="append")
    s.add_argument("--parent", help="Parent run ID for a retest")
    s.add_argument("--parallel", action="store_true", help="Allow a second active run of the same issue")
    s.set_defaults(handler=cmd_start)

    s = sub.add_parser("state", help="The only writer of run state files (rule 61)")
    ops = s.add_subparsers(dest="op", required=True)
    o = ops.add_parser("show"); o.add_argument("run")
    o = ops.add_parser("step"); o.add_argument("run"); o.add_argument("step_id"); o.add_argument("--status", required=True)
    o.add_argument("--note"); o.add_argument("--output")
    o = ops.add_parser("status"); o.add_argument("run"); o.add_argument("status")
    o = ops.add_parser("consent"); o.add_argument("run"); o.add_argument("--action", required=True)
    o.add_argument("--scope", required=True); o.add_argument("--by", required=True); o.add_argument("--note")
    o = ops.add_parser("external-write"); o.add_argument("run"); o.add_argument("--key", required=True); o.add_argument("--system")
    o.add_argument("--action"); o.add_argument("--target"); o.add_argument("--status", default="planned"); o.add_argument("--result")
    o = ops.add_parser("record"); o.add_argument("run"); o.add_argument("--key", required=True); o.add_argument("--type")
    o.add_argument("--case"); o.add_argument("--environment"); o.add_argument("--step"); o.add_argument("--id")
    o.add_argument("--state"); o.add_argument("--cleanup")
    o = ops.add_parser("lock"); o.add_argument("run"); o.add_argument("--resource", required=True)
    o.add_argument("--kind", required=True); o.add_argument("--holder", required=True)
    o = ops.add_parser("unlock"); o.add_argument("run"); o.add_argument("--resource", required=True)
    o = ops.add_parser("session"); o.add_argument("run"); o.add_argument("--role", required=True)
    o.add_argument("--session-id", required=True); o.add_argument("--kind", required=True); o.add_argument("--transcript")
    o = ops.add_parser("merge"); o.add_argument("run"); o.add_argument("file")
    o = ops.add_parser("accept-plan"); o.add_argument("run"); o.add_argument("--by", required=True)
    o = ops.add_parser("accept-risk"); o.add_argument("run"); o.add_argument("--risk", required=True)
    o.add_argument("--cases", nargs="*"); o.add_argument("--platforms", nargs="*"); o.add_argument("--by", required=True)
    o.add_argument("--link", required=True)
    o = ops.add_parser("failed-fix"); o.add_argument("run")
    o = ops.add_parser("requests"); o.add_argument("run")
    o = ops.add_parser("resolve-request"); o.add_argument("run"); o.add_argument("name")
    o.add_argument("--status", required=True); o.add_argument("--resolution", required=True)
    s.set_defaults(handler=cmd_state)

    s = sub.add_parser("budget", help="Usage per role and the run budget check (gate 23); exit 3 when exceeded")
    s.add_argument("run")
    s.set_defaults(handler=cmd_budget)

    s = sub.add_parser("stats", help="Read-only counting queries on the project database (rule 52)")
    s.add_argument("name", nargs="?")
    s.add_argument("--sql")
    s.add_argument("--param", action="append", metavar="KEY=VALUE")
    s.add_argument("--list", action="store_true")
    s.add_argument("--json", action="store_true")
    s.set_defaults(handler=cmd_stats)

    s = sub.add_parser("db", help="Create or migrate the project database")
    s.add_argument("action", choices=["init"])
    s.set_defaults(handler=cmd_db)

    s = sub.add_parser("update", help="Check pinned tools for newer stable releases (rule 45)")
    s.add_argument("--check", action="store_true")
    s.add_argument("--apply", action="store_true")
    s.set_defaults(handler=cmd_update)

    s = sub.add_parser("upgrade", help="Update core files from the template remote")
    s.add_argument("--allow-major", action="store_true", help="The tester consented to a major version change")
    s.set_defaults(handler=cmd_upgrade)

    s = sub.add_parser("version", help="Print the template version")
    s.set_defaults(handler=cmd_version)

    for name, step in LATER.items():
        s = sub.add_parser(name, help=f"Arrives in build step {step}", add_help=False)
        s.add_argument("rest", nargs=argparse.REMAINDER)
        s.set_defaults(handler=cmd_later)
    return p


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        return args.handler(args)
    except (HarnessError, OSError, KeyError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
