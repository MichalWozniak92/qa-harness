"""qa.py commands of build step 5: verification, report, retest, defects, maintenance, daily (brief sections 3, 4, 10, 12)."""
from __future__ import annotations

import json
from pathlib import Path

from scripts import run_folder
from scripts.common import ROOT, HarnessError


def _run(ref: str) -> Path:
    return run_folder.resolve_run(ROOT, ref)


def _print(data) -> None:
    print(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2))


def _rows(values: list[str] | None) -> set[tuple[str, str]] | None:
    if not values:
        return None
    from scripts import retest
    return set(retest.parse_items(values))


def cmd_verify(args) -> int:
    from scripts import validate_evidence, verify_order
    run_dir = _run(args.run)
    if args.op == "check":
        report = validate_evidence.check_run(run_dir, ROOT)
        _print(validate_evidence.render(report))
        return 3 if report["summary"]["fail"] else 0
    _print(verify_order.build(run_dir, ROOT, _rows(args.case)))
    return 0


def cmd_defect(args) -> int:
    from scripts import defect_link
    run_dir = _run(args.run)
    if args.op == "link" and args.finding:
        _print(defect_link.link_finding(run_dir, args.finding, args.key, args.by, ROOT))
    elif args.op == "link":
        if not args.platform:
            raise HarnessError("defect link --case needs --platform")
        _print(defect_link.link(run_dir, args.case, args.platform, args.key, args.by, ROOT))
    else:
        _print(defect_link.render(defect_link.suggest(run_dir, ROOT, sync=not args.no_sync)))
    return 0


def cmd_retest(args) -> int:
    from scripts import retest, retest_queue
    if args.op == "queue":
        return retest_queue.main((["--json"] if args.json else []) + (["--no-sync"] if args.no_sync else []), root=ROOT)
    run_dir = retest.start(ROOT, args.parent, retest.parse_items(args.case), args.reason, retest.parse_of(args.of),
                           args.environment)
    _print({"run": str(run_dir), "next": "show the retest plan view to the tester; acceptance with "
                                         "python3 qa.py state accept-plan <run> --by <tester>"})
    return 0


def cmd_maintenance(args) -> int:
    from scripts import maintenance
    run_dir = _run(args.run)
    if args.op == "changes":
        _print(maintenance.changes(run_dir, ROOT))
    elif args.op == "candidate":
        _print(maintenance.decide(run_dir, args.case, args.decision, args.by))
    else:
        problems = maintenance.check(run_dir)
        _print("\n".join(["Gate 19 open items:"] + problems) if problems else "Gate 19: maintenance complete")
        return 3 if problems else 0
    return 0


def cmd_handoff_check(args) -> int:
    from scripts import handoff_check
    argv = [str(_run(args.run))] + (["--generate"] if args.generate else [])
    return handoff_check.main(argv, root=ROOT)


def cmd_daily(args) -> int:
    from scripts import daily
    return daily.main((["--date", args.date] if args.date else []) + (["--json"] if args.json else []), root=ROOT)


def register(sub) -> None:
    s = sub.add_parser("verify", help="Gate 27 evidence check and the Verifier's order (build step 5)")
    ops = s.add_subparsers(dest="op", required=True)
    o = ops.add_parser("check"); o.add_argument("run")
    o = ops.add_parser("order"); o.add_argument("run"); o.add_argument("--case", action="append", help="L-x:<platform>")
    s.set_defaults(handler=cmd_verify)
    s = sub.add_parser("defect", help="Link a filed Jira defect to the run (link) or list matches after a sync (suggest)")
    ops = s.add_subparsers(dest="op", required=True)
    o = ops.add_parser("link"); o.add_argument("run")
    which = o.add_mutually_exclusive_group(required=True)
    which.add_argument("--case"); which.add_argument("--finding", help="An explore run's finding F-<n>")
    o.add_argument("--platform", help="With --case"); o.add_argument("--key", required=True); o.add_argument("--by", required=True)
    o = ops.add_parser("suggest"); o.add_argument("run"); o.add_argument("--no-sync", action="store_true")
    s.set_defaults(handler=cmd_defect)
    s = sub.add_parser("retest", help="Retest mode: start <parent> --case L-x:<p> | queue (tester's defects ready for QA)")
    ops = s.add_subparsers(dest="op", required=True)
    o = ops.add_parser("start"); o.add_argument("parent"); o.add_argument("--case", action="append", required=True)
    o.add_argument("--of", action="append", help="L-x:<platform>=KEY-1 when the row retests a Jira defect")
    o.add_argument("--reason", required=True); o.add_argument("--environment")
    o = ops.add_parser("queue"); o.add_argument("--json", action="store_true"); o.add_argument("--no-sync", action="store_true")
    s.set_defaults(handler=cmd_retest)
    s = sub.add_parser("maintenance", help="Gate 19: changes (change list) | candidate <case> <decision> | check")
    ops = s.add_subparsers(dest="op", required=True)
    o = ops.add_parser("changes"); o.add_argument("run")
    o = ops.add_parser("check"); o.add_argument("run")
    o = ops.add_parser("candidate"); o.add_argument("run"); o.add_argument("case")
    o.add_argument("decision", choices=["accepted", "rejected", "deferred"]); o.add_argument("--by", required=True)
    s.set_defaults(handler=cmd_maintenance)
    s = sub.add_parser("handoff-check", help="Gate 11: the four report pages, evidence links, Open risks, drafts")
    s.add_argument("run"); s.add_argument("--generate", action="store_true", help="write the next report version first")
    s.set_defaults(handler=cmd_handoff_check)
    s = sub.add_parser("daily", help="Daily summary from run facts (claude -p on Haiku, rule 42)")
    s.add_argument("--date"); s.add_argument("--json", action="store_true")
    s.set_defaults(handler=cmd_daily)

