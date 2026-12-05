"""Command line of the automation module's reports and runs (build step 6): suite, impact, regression, release-readiness,
build-apk. The automation agent's own commands are `qa.py automation ...` (exec_cli.py)."""
from __future__ import annotations

import json
from pathlib import Path

from scripts import run_folder
from scripts.common import ROOT, HarnessError


def _print(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2) if not isinstance(data, str) else data)


def _run(ref: str | None) -> Path | None:
    return run_folder.resolve_run(ROOT, ref) if ref else None


def cmd_suite(args) -> int:
    from scripts import suite
    summary = suite.run(ROOT, args.name, args.platform, args.device, _run(args.run), args.base, args.head, dry_run=args.dry_run)
    _print(suite.render(summary))
    if args.testomat and not args.dry_run:
        from scripts import testomat_junit
        files, case_of = testomat_junit.files_from_suite(Path(summary["folder"]))
        _print(testomat_junit.send(_run(args.testomat), files, ROOT, None, case_of))
    return 0 if args.dry_run or summary["verdict"] == "PASS" else 3


def cmd_impact(args) -> int:
    from scripts import impact
    result = impact.analyze(ROOT, _run(args.run), args.base, args.head)
    _print(impact.render(result) if not args.json else result)
    return 0


def cmd_regression(args) -> int:
    from scripts import regression_plan
    _print(regression_plan.propose(_run(args.run), ROOT, args.impact, args.include, args.only))
    return 0


def cmd_readiness(args) -> int:
    from scripts import release_readiness
    _print(release_readiness.build(_run(args.run), ROOT, args.summary))
    return 0


def cmd_build_apk(args) -> int:
    from scripts import build_apk
    _print(build_apk.summary(build_apk.build(ROOT, _run(args.run), args.commit, rebuild=args.rebuild)))
    return 0


def register(sub) -> None:
    s = sub.add_parser("suite", help="Automation suite pr | nightly | rc, locally on a simulator or emulator (brief section 9)")
    s.add_argument("name", choices=["pr", "nightly", "rc"]); s.add_argument("--platform", required=True, choices=["ios", "android", "web"])
    s.add_argument("--device"); s.add_argument("--run"); s.add_argument("--base"); s.add_argument("--head")
    s.add_argument("--testomat", metavar="RUN", help="send the JUnit to testomat.io as this regression run's results")
    s.add_argument("--dry-run", action="store_true"); s.set_defaults(handler=cmd_suite)

    s = sub.add_parser("impact", help="Change impact between builds: areas, shared components, API contracts, cases (section 12)")
    s.add_argument("run", nargs="?"); s.add_argument("--base"); s.add_argument("--head"); s.add_argument("--json", action="store_true")
    s.set_defaults(handler=cmd_impact)

    s = sub.add_parser("regression", help="regression plan <run> [--impact] [--include L-x ...]: the regression run's plan "
                                          "proposal (checklist) and its automated part")
    s.add_argument("op", choices=["plan"]); s.add_argument("run"); s.add_argument("--impact", action="store_true")
    s.add_argument("--only", nargs="*", default=[], help="only these cases of the regression set")
    s.add_argument("--include", nargs="*", default=[]); s.set_defaults(handler=cmd_regression)

    s = sub.add_parser("release-readiness", help="Release readiness report of a regression run, no model (section 12)")
    s.add_argument("run"); s.add_argument("--summary", action="store_true", help="add a business summary written by Haiku")
    s.set_defaults(handler=cmd_readiness)

    s = sub.add_parser("build-apk", help="Android APK of a commit for the emulator, from the application repository")
    s.add_argument("run", nargs="?"); s.add_argument("--commit"); s.add_argument("--rebuild", action="store_true")
    s.set_defaults(handler=cmd_build_apk)


__all__ = ["register", "HarnessError"]
