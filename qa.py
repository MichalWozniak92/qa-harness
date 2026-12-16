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
from scripts.common import ROOT, HarnessError, iso

LATER = {
    "traces": 9, "retention": 9,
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
    run_dir = run_folder.create_run(ROOT, args.issue, args.mode, args.environment, args.platform, args.parent, args.parallel,
                                    args.refresh)
    print(run_dir)
    procedure = "/qa-explore" if args.mode == "explore" else "/qa-ticket"
    print(f"Run folder created (0700). The superagent continues with the {procedure} procedure; nothing was executed.")
    return 0


def _run(ref: str) -> Path:
    return run_folder.resolve_run(ROOT, ref)


def cmd_state(args) -> int:
    run_dir = _run(args.run)
    op = args.op
    if op == "show":
        print(state.summary(run_dir, ROOT))
    elif op == "step":
        before = state.load(run_dir, "run.json", ROOT)["status"]
        step = state.set_step(run_dir, args.step_id, args.status, args.note, args.output, ROOT)
        run = state.load(run_dir, "run.json", ROOT)
        if run["kind"] == "discovery":
            from scripts import discovery
            discovery._update_state(ROOT, run, None, None, None)
        print(f"{step['id']}: {step['status']}")
        if run["status"] == "closed" and before != "closed":
            print("run status: closed (its consents no longer count)")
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
        changed = [e["id"] for e in plan.get("expected_changes_accepted") or []]
        if changed:
            print(f"changed expected results accepted with the plan (rule 63): {', '.join(changed)}")
    elif op == "accept-risk":
        state.accept_risk(run_dir, args.risk, args.cases or [], args.platforms or [], args.by, args.link, ROOT)
        print("risk acceptance recorded; test statuses are unchanged")
    elif op == "accept-requirements":
        report = state.accept_requirements(run_dir, args.by, ROOT)
        print(json.dumps({"files": report["files"], "changes": report["changes"]}))
    elif op == "verdict":
        from scripts import verification
        result = state.verdict(run_dir, ROOT, draft=args.draft)
        print(verification.render_verdict(result) + f"\nrun_results rows: {result['run_results_rows']}")
    elif op == "promote":
        from scripts import discovery
        run = state.load(run_dir, "run.json", ROOT)
        result = discovery.promote(ROOT, run_dir, run, args.artifact, args.by)
        with state.locked(run_dir):
            run = state.load(run_dir, "run.json", ROOT)
            run["merges"].append({"source": discovery.ARTIFACTS[args.artifact][0], "target": result["target"], "at": iso(),
                                  "note": f"promoted by {args.by or 'superagent'} sha256={result['sha256'][:12]}"})
            state.save(run_dir, "run.json", run, ROOT)
        print(json.dumps(result))
    elif op == "failed-fix":
        count = state.failed_fix(run_dir, ROOT)
        print(f"failed fixes: {count}" + ("; stop, propose /clear and a better prompt (rule 34)" if count >= 2 else ""))
    elif op == "requests":
        for name, data in state.list_requests(run_dir, ROOT):
            print(f"{name}: {data['role']} ({data['requested_by']}): {data['reason']}")
    elif op == "resolve-request":
        state.resolve_request(run_dir, args.name, args.status, args.resolution, ROOT)
        print(f"{args.name}: {args.status}")
    elif op == "reopen-plan":
        plan = state.reopen_plan(run_dir, args.by, args.reason, ROOT)
        print(f"plan reopened ({len(plan['cases'])} cases); merge the revised proposal, then accept-plan (gate 4)")
    elif op == "budget-limits":
        budget = state.set_budget_limits(run_dir, args.by, args.tokens, args.cost_usd, args.minutes, ROOT)
        print(json.dumps(budget))
    elif op == "account":
        print(json.dumps(state.assign_account(run_dir, args.platform, args.alias, ROOT)))
    elif op == "tester-note":
        notes = state.add_tester_note(run_dir, args.text, args.by, args.platform, ROOT)
        proposed = []
        if not args.run_only:  # a lasting fact also becomes an app knowledge proposal for closure (decision 2026-12-03)
            from scripts import app_knowledge
            proposed = app_knowledge.propose(ROOT, run_dir, [{"area": args.area, "kind": args.kind, "text": args.text,
                                                              "platform": args.platform or "all"}],
                                             f"tester ({args.by}), run {run_dir.name}")
        print(json.dumps({"tester_notes": notes, "knowledge_proposed": [p["id"] for p in proposed]}))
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
    sync_note = None
    if not args.no_sync and (data.get("tracker") or {}).get("project_key") and qa_db.db_path(ROOT).is_file():
        sync_note = _sync_if_stale(data)
    result = qa_db.stats(ROOT, data, args.name, args.sql, params)
    if sync_note:
        result["sync"] = sync_note
    print(json.dumps(result) if args.json else qa_db.render(result) + (f"\n{sync_note}" if sync_note else ""))
    return 0


def _sync_if_stale(data: dict) -> str | None:
    """Incremental Jira sync before a counting query on stale data (brief section 7); no model involved."""
    import contextlib
    import sqlite3
    with contextlib.closing(sqlite3.connect(qa_db.db_path(ROOT))) as conn:
        if not qa_db.is_stale(qa_db.as_of(conn), data):
            return None
    try:
        from scripts import jira_sync
        report = jira_sync.sync(ROOT, data)
        return f"synced first: {report['inserted']} new, {report['updated']} updated"
    except HarnessError as exc:
        return f"incremental sync failed, data may be stale: {exc}"


def cmd_sync(args) -> int:
    from scripts import jira_sync
    report = jira_sync.sync(ROOT, full=args.full)
    print(json.dumps(report))
    if report.get("warning"):
        print(f"Warning: {report['warning']}", file=sys.stderr)
    return 0


def cmd_enrich(args) -> int:
    from scripts import enrich
    if args.sample:
        print(f"Review sheet for the tester: {enrich.sample(ROOT, args.sample, args.seed)}")
        return 0
    report = enrich.run(ROOT, backfill=args.backfill, limit=args.limit, dry_run=args.dry_run)
    rejected = report.pop("rejected")
    report["rejected_count"] = len(rejected)
    report["rejected_examples"] = rejected[:5]
    print(json.dumps(report))
    if report.get("pilot") and report.get("proposed_enrich_budget_usd") is not None:
        print(f"Pilot run: propose enrich_budget_usd = {report['proposed_enrich_budget_usd']} to the tester "
              "(measured cost per record x enrich_backfill_limit x 1.5); the full backfill waits for the acceptance.")
    return 0


def cmd_jira(args) -> int:
    from scripts import jira_count, jira_fetch
    data = profile_mod.load(ROOT)
    if args.op == "count":
        print(json.dumps(jira_count.count(args.jql, data)))
        return 0
    if args.golden:
        if not args.key:
            raise HarnessError("Give --key with --golden")
        summary = jira_fetch.fetch_golden(ROOT, profile_mod.issue_key(args.key, data), data, args.as_of,
                                          attachments=not args.no_attachments)
        print(json.dumps(summary))
        return 0
    if not args.run:
        raise HarnessError("Give the run folder (or --golden for a golden ticket)")
    run_dir = _run(args.run)
    run = state.load(run_dir, "run.json", ROOT)
    key = args.key or run.get("issue")
    if not key:
        raise HarnessError("Give --key: the run has no issue")
    key = profile_mod.issue_key(key, data)
    summary = jira_fetch.fetch(run_dir, key, data, as_of=args.as_of, attachments=not args.no_attachments)
    state.set_sizes(run_dir, {f"{key}.raw_json_bytes": summary["raw_json_bytes"], f"{key}.ticket_md_bytes": summary["ticket_md_bytes"]}, ROOT)
    print(json.dumps(summary))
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
    if args.after_merge:  # called by the upgrading process on the merged code (stable interface, 0.5.8)
        print(json.dumps(upgrade_mod.after_merge(ROOT)))
        return 0
    result = upgrade_mod.upgrade(ROOT, allow_major=args.allow_major, remote=args.remote, branch=args.branch)
    print(json.dumps(result, indent=2))
    return 0


def cmd_version(args) -> int:
    print(run_folder.harness_version(ROOT))
    return 0


PASSTHROUGH = {
    "design": ("Test design scripts: boundaries, pairwise, decision-table, computed, timebox (section 6)", None),
    "testdata": ("Seeded synthetic test data from a generator spec (rule 36)", "scripts.test_data"),
    "deps": ("Reverse dependencies of shared components: scan | impact (code map, impact analysis)", "scripts.code_deps"),
    "checks": ("Passive checks without a model: localization | traffic | logs | run (section 10)", "scripts.passive_checks"),
    "logs": ("Log triage, grep first: logs grep --file <f>", None),
    "ingest": ("Convert materials to docs/source/ with page markers and an index", "scripts.docs_ingest"),
    "testplan": ("Business test plan: render | validate | diff (section 12)", "scripts.render_test_plan"),
    "capabilities": ("docs/capabilities.md from profile, gate 1 results and files", "scripts.capabilities"),
    "preflight": ("Gate 1: one small read per integration into docs/integrations.json", "scripts.preflight"),
    "testomat": ("testomat.io: pull a baseline, list upstream conflicts, publish an accepted change list, retire named cases, delete-sandbox, "
                 "junit (regression results; gate 20)", "scripts.testomat"),
    "postman": ("Postman: build --openapi <file> | traffic <run> (from Proxyman, diff in the run) | accept <run> <name>... "
                "| sync to the profile workspace (external write)", None),
    "proxy": ("Proxyman mocks and network conditions of a run, recorded and restored: rule add|on|off|remove|list|check|"
              "cleanup|proof, ssl add, flows, payload (skill qa-mocks; rules 4 and 14, gates 6 and 12)", "scripts.proxyman_rules"),
    "eval": ("Golden tickets: run | validate | compare, pass@k and pass^k against the baseline (gate 26)", "scripts.eval_golden"),
    "judge": ("Rubric judge: score | sheet | calibrate with the tester's scores (section 14)", "scripts.judge"),
    "figma": ("Figma frames and the UI comparison (rule 41, gate 22): request | import | decline | map | compare | order | "
              "review | decide | verdict | gate", "scripts.design_review"),
    "web": ("Web module (build step 7): setup | login | state | session | release | smoke | spec | test | validate | probe | "
            "promote", "scripts.web"),
    "consent": ("Tester consent for a subagent or agent definition without a run, bound to this Claude session: add | list "
                "(rule 43, gate 24)", "scripts.session_consent"),
    "explore": ("Explore run: import the tester's inbox findings, answer their questions, list them (exploration P1)",
                "scripts.explore_intake"),
}
DESIGN = {"boundaries": "scripts.test_design.boundaries", "pairwise": "scripts.test_design.pairwise",
          "decision-table": "scripts.test_design.decision_table", "computed": "scripts.test_design.computed",
          "timebox": "scripts.test_design.timebox"}
VALIDATE = {"citations": "scripts.validate_citations", "testcases": "scripts.validate_testcases",
            "bug": "scripts.validate_bug_report", "test-plan": None, "proposal": "scripts.validate_proposal"}


def _module_main(name: str, argv: list[str]) -> int:
    import importlib
    return importlib.import_module(name).main(argv)


def cmd_passthrough(args) -> int:
    rest = list(args.rest)
    if args.command == "design":
        if not rest or rest[0] not in DESIGN:
            raise HarnessError(f"Choose one of: {', '.join(DESIGN)}")
        return _module_main(DESIGN[rest[0]], rest[1:])
    if args.command == "postman":
        if rest[:1] == ["sync"]:
            return _module_main("scripts.postman_api", rest)
        if rest[:1] in (["traffic"], ["accept"]) and len(rest) >= 2:
            from scripts import postman_build
            run_dir = run_folder.resolve_run(ROOT, rest[1])
            result = postman_build.traffic(run_dir, ROOT) if rest[0] == "traffic" else postman_build.accept(run_dir, ROOT, rest[2:])
            print(json.dumps(result, ensure_ascii=False))
            return 0
        if not rest or rest[0] != "build":
            raise HarnessError("Use: qa.py postman build --openapi <file> [--out postman] | traffic <run> | accept <run> "
                               "<request name>... | sync")
        if "--out" not in rest:
            rest += ["--out", str(ROOT / "postman")]
        return _module_main("scripts.postman_build", rest[1:])
    if args.command == "logs":
        if not rest or rest[0] != "grep":
            raise HarnessError("Use: qa.py logs grep --file <log> [--max N]")
        return _module_main("scripts.log_grep", rest[1:])
    if args.command in {"deps", "checks"} and rest and "--repo" not in rest and "--graph" not in rest:
        rest += ["--repo", str(ROOT.resolve().parent)]  # the application repository around the harness folder
    if args.command == "ingest" and "--out" not in rest:
        rest += ["--out", str(ROOT / "docs/source")]
    return _module_main(PASSTHROUGH[args.command][1], rest)


def cmd_validate(args) -> int:
    rest = list(args.rest)
    if rest and not rest[0].startswith("-") and not Path(rest[0]).exists():
        try:  # a run ID or ticket key instead of the run folder path (first demo of build step 3)
            rest[0] = str(run_folder.resolve_run(ROOT, rest[0]))
        except HarnessError:
            pass
    if args.kind == "test-plan":
        return _module_main("scripts.render_test_plan", ["validate", "--plan", *rest])
    return _module_main(VALIDATE[args.kind], rest)


def cmd_new_id(args) -> int:
    from scripts import testcase_files
    taken = set(testcase_files.load_all(ROOT))
    print(testcase_files.new_id(args.suite, args.title, taken))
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
    s.add_argument("--parallel", action="store_true", help="Allow a second active run of the same issue, or a second attended explore run")
    s.add_argument("--refresh", action="store_true",
                   help="Discovery run of /qa-init --refresh: the steps a refresh never uses start as skipped")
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
    o = ops.add_parser("accept-requirements"); o.add_argument("run"); o.add_argument("--by", required=True)
    o = ops.add_parser("promote"); o.add_argument("run"); o.add_argument("artifact"); o.add_argument("--by")
    o = ops.add_parser("failed-fix"); o.add_argument("run")
    o = ops.add_parser("requests"); o.add_argument("run")
    o = ops.add_parser("resolve-request"); o.add_argument("run"); o.add_argument("name")
    o.add_argument("--status", required=True); o.add_argument("--resolution", required=True)
    o = ops.add_parser("reopen-plan"); o.add_argument("run"); o.add_argument("--by", required=True); o.add_argument("--reason", required=True)
    o = ops.add_parser("budget-limits"); o.add_argument("run"); o.add_argument("--by", required=True)
    o.add_argument("--tokens", type=int); o.add_argument("--cost-usd", type=float); o.add_argument("--minutes", type=int)
    o = ops.add_parser("verdict", help="Gate 10: the run's verdict and its run_results rows")
    o.add_argument("run"); o.add_argument("--draft", action="store_true")
    o = ops.add_parser("account"); o.add_argument("run"); o.add_argument("--platform", required=True)
    o.add_argument("--alias", required=True, help="test account alias from config/test-accounts.local.json")
    o = ops.add_parser("tester-note", help="A fact the tester gave (discount code, store, switch) that every later "
                       "executor order carries, also those of exec drive; never identifiers or one-time codes")
    o.add_argument("run"); o.add_argument("--text", required=True); o.add_argument("--by", required=True)
    o.add_argument("--platform", help="only the orders of this platform (default: every platform)")
    o.add_argument("--area", default="general", help="area of config/areas.json for the knowledge proposal")
    o.add_argument("--kind", default="data", choices=["navigation", "sign-in", "data", "device", "environment",
                                                     "behaviour", "quirk"])
    o.add_argument("--run-only", action="store_true", help="a fact of this run only: no app knowledge proposal")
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
    s.add_argument("--no-sync", action="store_true", help="Do not sync first even when the data is stale")
    s.set_defaults(handler=cmd_stats)

    s = sub.add_parser("sync", help="Jira project sync into the database, no model (rule 51)")
    s.add_argument("--full", action="store_true", help="Whole sync window instead of the incremental cursor")
    s.set_defaults(handler=cmd_sync)

    s = sub.add_parser("enrich", help="Defect enrichment on Haiku through claude -p (rule 53, gate 30)")
    s.add_argument("--backfill", action="store_true", help="Newest defects up to enrich_backfill_limit (discovery)")
    s.add_argument("--limit", type=int)
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--sample", type=int, metavar="N", help="Write a review sheet of N enriched records for the tester")
    s.add_argument("--seed", type=int)
    s.set_defaults(handler=cmd_enrich)

    s = sub.add_parser("jira", help="Jira reads: one ticket into a run folder, approximate counts")
    jops = s.add_subparsers(dest="op", required=True)
    o = jops.add_parser("fetch"); o.add_argument("run", nargs="?"); o.add_argument("--key"); o.add_argument("--as-of")
    o.add_argument("--no-attachments", action="store_true")
    o.add_argument("--golden", action="store_true", help="Golden ticket sources into evals/golden/<KEY>/source/ "
                   "(--key and --as-of YYYY-MM-DD, no run)")
    o = jops.add_parser("count"); o.add_argument("jql", nargs="?", default="")
    s.set_defaults(handler=cmd_jira)

    s = sub.add_parser("db", help="Create or migrate the project database")
    s.add_argument("action", choices=["init"])
    s.set_defaults(handler=cmd_db)

    s = sub.add_parser("update", help="Check pinned tools for newer stable releases (rule 45)")
    s.add_argument("--check", action="store_true")
    s.add_argument("--apply", action="store_true")
    s.set_defaults(handler=cmd_update)

    s = sub.add_parser("upgrade", help="Update core files from the template remote")
    s.add_argument("--allow-major", action="store_true", help="The tester consented to a major version change")
    s.add_argument("--after-merge", action="store_true", help=argparse.SUPPRESS)
    s.add_argument("--remote", help="Template remote for this upgrade (default: template_remote.name)")
    s.add_argument("--branch", help="Template branch for this upgrade (default: template_remote.branch)")
    s.set_defaults(handler=cmd_upgrade)

    s = sub.add_parser("version", help="Print the template version")
    s.set_defaults(handler=cmd_version)

    for name, (text, _) in PASSTHROUGH.items():
        s = sub.add_parser(name, help=text, add_help=False)
        s.add_argument("rest", nargs=argparse.REMAINDER)
        s.set_defaults(handler=cmd_passthrough)

    s = sub.add_parser("validate", help="Validators: citations (gate 15), testcases (gate 14), test-plan, bug, proposal")
    s.add_argument("kind", choices=list(VALIDATE))
    s.add_argument("rest", nargs=argparse.REMAINDER)
    s.set_defaults(handler=cmd_validate)

    s = sub.add_parser("new-id", help="A new local case ID L-<hex>")
    s.add_argument("--suite", required=True)
    s.add_argument("--title", required=True)
    s.set_defaults(handler=cmd_new_id)

    from scripts import automation_cli, exec_cli, project_cli, report_cli
    exec_cli.register(sub)
    report_cli.register(sub)
    project_cli.register(sub)
    automation_cli.register(sub)

    for name, step in LATER.items():
        s = sub.add_parser(name, help=f"Arrives in build step {step}", add_help=False)
        s.add_argument("rest", nargs=argparse.REMAINDER)
        s.set_defaults(handler=cmd_later)
    return p


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv and argv[0] in PASSTHROUGH:  # argparse REMAINDER cannot start with an option such as --help
        args = argparse.Namespace(command=argv[0], rest=argv[1:], handler=cmd_passthrough)
    else:
        args = parser().parse_args(argv)
    try:
        return args.handler(args)
    except (HarnessError, OSError, KeyError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
