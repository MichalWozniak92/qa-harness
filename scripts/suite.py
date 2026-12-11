"""qa.py suite pr|nightly|rc: run an automation suite locally from the command line (brief section 9, suites).

| Suite | Flows |
| --- | --- |
| `pr` | flows tagged `suite-pr` and the automated cases of the areas the change touches (`impact.py` between `--base` and `--head`), P0 first, within `suite_pr_max_minutes` (each flow's mean duration from the ledger) |
| `nightly` | the whole automated regression (tag `regression` or `suite-nightly`) outside the quarantine |
| `rc` | `nightly` plus the automation of the profile's critical paths (P0 cases, cases of a critical path's areas, tag `suite-rc`), on the release candidate build |

Quarantined flows (rule 50) run after the suite in their own group: their results feed the flaky statistics (3 green runs
bring a flow back) and are never part of the suite's verdict. A failed flow runs again at once; a PASS on the re-run is
flaky. Each run writes a runner row to the ledger and the quarantine is recomputed.

Suites run locally and on demand (decision 2026-12-04) on a booted simulator or emulator with the app installed:
`--device <udid|serial>`, or `--run <run>` to use that run's automation target. Output: `<artifact_root>/suites/<suite>-
<platform>-<stamp>/` with one JUnit report per run, `summary.json` and `summary.md`; the command prints only the summary
(counts, failed flows with the failing step, flaky and quarantined flows). `--testomat <run>` sends the suite's JUnit to
testomat.io as that regression run's results (consent `testomatio-junit`, `testomat_junit.py`).

Web (build step 7): `--platform web` runs the Playwright tests of the index (`automation/playwright/tests/`, tags in
`// qa-tags:` or `@suite-*` titles) against the profile's default web environment with the stored sign-in; no device.

Usage: python3 qa.py suite <pr|nightly|rc> --platform ios|android|web (--device <id> | --run <run>) [--base <rev>]
                           [--head <rev>] [--testomat <run>] [--dry-run]
"""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from scripts import automation_index, execution_ledger, maestro_run, profile as profile_mod
from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic, write_text_atomic

SUITES = ("pr", "nightly", "rc")
PRIORITY_ORDER = {"P0": 0, "P1": 1, "P2": 2}


def _critical_suites(root: Path, data: dict) -> set[str]:
    from scripts import impact
    area_map = impact.areas(root)
    names = {a for path in data.get("critical_paths") or [] for a in path.get("areas") or []}
    return {(area_map.get(n) or {}).get("suite", "").lower() for n in names if area_map.get(n)}


def _mean_seconds(rows: list[dict], case_id: str, default: float) -> float:
    found = [r["seconds"] for r in rows if r["case_id"] == case_id and execution_ledger.is_runner(r) and r.get("seconds")]
    return sum(found) / len(found) if found else default


def select(root: Path, name: str, platform: str, run_dir: Path | None = None, base: str | None = None,
           head: str | None = None, runner=subprocess.run) -> dict:
    from scripts import testcase_files
    if name not in SUITES:
        raise HarnessError(f"Suites: {', '.join(SUITES)}")
    root = Path(root)
    data = profile_mod.load(root)
    entries = {c: e for c, e in (automation_index.load(root, missing_ok=True).get("entries") or {}).items()
               if e["status"] == "full" and platform in e["platforms"]}
    if platform == "web":  # the Playwright test of each entry (build step 7)
        entries = {c: dict(automation_index.web_test(e), quarantine=e.get("quarantine") if e["runner"] == "playwright" else False)
                   for c, e in entries.items() if automation_index.web_test(e)}
    cases = testcase_files.load_all(root)
    reasons: dict[str, str] = {}
    if name in {"nightly", "rc"}:
        for case_id, entry in entries.items():
            if "nightly" in (entry.get("suites") or []):
                reasons[case_id] = "regression (nightly)"
    if name == "rc":
        critical = _critical_suites(root, data)
        for case_id, entry in entries.items():
            case = cases.get(case_id) or {}
            if case_id not in reasons and ("rc" in (entry.get("suites") or []) or case.get("priority") == "P0"
                                           or (case.get("suite") or "").lower() in critical):
                reasons[case_id] = "critical path automation (rc)"
    skipped = []
    if name == "pr":
        from scripts import impact
        for case_id, entry in entries.items():
            if "pr" in (entry.get("suites") or []):
                reasons[case_id] = "tagged suite-pr"
        result = impact.analyze(root, run_dir, base, head, runner)
        for case in result["smoke"] + result["regression_subset"]:
            if case["id"] in entries and case["id"] not in reasons:
                reasons[case["id"]] = case["reason"]
        rows = execution_ledger.read(root)
        default = 60.0 * float((data.get("automation") or {}).get("pr_flow_minutes", 2))
        budget = data.get("suite_pr_max_minutes")
        ordered = sorted(reasons, key=lambda c: (PRIORITY_ORDER.get((cases.get(c) or {}).get("priority"), 3), c))
        kept, used = [], 0.0
        for case_id in ordered:
            seconds = _mean_seconds(rows, case_id, default)
            if budget and used + seconds > budget * 60:
                skipped.append({"case_id": case_id, "reason": f"over suite_pr_max_minutes ({budget})"})
                continue
            kept.append(case_id)
            used += seconds
        reasons = {c: reasons[c] for c in kept}
    main = [c for c in sorted(reasons) if not entries[c].get("quarantine")]
    quarantine = [c for c in sorted(entries) if entries[c].get("quarantine") and (c in reasons or name != "pr")]
    return {"suite": name, "platform": platform, "main": [{"case_id": c, "flow": entries[c]["path"], "reason": reasons[c]}
                                                          for c in main],
            "quarantine": [{"case_id": c, "flow": entries[c]["path"]} for c in quarantine], "skipped": skipped,
            "budget_minutes": data.get("suite_pr_max_minutes") if name == "pr" else None}


def _device(root: Path, platform: str, device: str | None, run_dir: Path | None) -> tuple[str, str, str, str]:
    data = profile_mod.load(root)
    ids = (data.get("platforms", {}).get(platform) or {}).get("app_ids") or {}
    if run_dir is not None and not device:
        from scripts import automation_agent
        record = automation_agent.load_target(run_dir, platform)
        build = record.get("build") or {}
        return record["udid"], record["app_id"], record["kind"], f"{build.get('version')} ({build.get('build_number')})"
    if not device:
        raise HarnessError("Give --device <udid|serial> of a booted simulator or emulator, or --run <run> with an automation target")
    if not ids:
        raise HarnessError(f"platforms.{platform}.app_ids is empty in the profile")
    return device, next(iter(ids.values())), "simulator" if platform == "ios" else "emulator", "unknown"


def run(root: Path = ROOT, name: str = "nightly", platform: str = "android", device: str | None = None,
        run_dir: Path | None = None, base: str | None = None, head: str | None = None, runner=subprocess.run,
        dry_run: bool = False, timeout: int = 900) -> dict:
    from scripts import run_folder
    root = Path(root)
    chosen = select(root, name, platform, run_dir, base, head, runner)
    if dry_run:
        return dict(chosen, dry_run=True)
    if platform == "web":
        from scripts import web
        udid, app_id, kind, build = "", "", "browser", "unknown"
        env_name, base_url = web.environment(profile_mod.load(root))
    else:
        udid, app_id, kind, build = _device(root, platform, device, run_dir)
    stamp = time.strftime("%Y%m%dT%H%M%S")
    base = run_folder.artifact_root(root, profile_mod.load(root)) / "suites"
    folder, number = base / f"{name}-{platform}-{stamp}", 1
    while folder.exists():  # two suites in one second
        number += 1
        folder = base / f"{name}-{platform}-{stamp}-{number}"
    old = os.umask(0o077)
    try:
        folder.mkdir(parents=True, mode=0o700, exist_ok=False)
    finally:
        os.umask(old)
    config = root / automation_index.SUITE / "config.yaml"
    entries = automation_index.load(root).get("entries") or {}
    results, ledger_rows = [], []
    for group, items in (("main", chosen["main"]), ("quarantine", chosen["quarantine"])):
        for item in items:
            attempts = []
            for attempt in (1, 2):
                junit = folder / "junit" / f"{item['case_id']}-{attempt}.xml"
                debug = folder / "debug" / f"{item['case_id']}-{attempt}"
                junit.parent.mkdir(parents=True, exist_ok=True)
                if platform == "web":
                    outcome = web.suite_run(root, root / item["flow"], junit, debug, env_name, base_url, runner, timeout)
                else:
                    outcome = maestro_run.execute(runner, maestro_run.maestro_argv(udid, root / item["flow"], junit, debug,
                                                                                   {"APP_ID": app_id}, config), junit, debug, timeout,
                                                  root=root)  # output masked; a suite has no run account to inject
                attempts.append(dict(outcome, junit=junit.relative_to(folder).as_posix()))
                if outcome["passed"]:
                    break
            last = attempts[-1]
            flaky = last["passed"] and len(attempts) > 1
            status = "PASS" if last["passed"] else "FAIL"
            results.append({"case_id": item["case_id"], "flow": item["flow"], "group": group, "status": status, "flaky": flaky,
                            "attempts": len(attempts), "junit": last["junit"], "reason": item.get("reason"),
                            "failure": None if last["passed"] else last.get("failure")})
            ledger_rows.append(execution_ledger.runner_row(
                item["case_id"], platform, folder.name, build, status, flaky, name if group == "main" else "quarantine", kind,
                item["flow"], (entries.get(item["case_id"]) or {}).get("sha256"), last["junit"],
                maestro_run.seconds_between(attempts[0]["started"], last["ended"]),
                executed_by="playwright" if platform == "web" else "maestro"))
    appended = execution_ledger.append(root, ledger_rows)
    changed = automation_index.refresh_quarantine(root)
    main = [r for r in results if r["group"] == "main"]
    summary = {"schema_version": 1, "suite": name, "platform": platform, "device": kind, "build": build, "folder": str(folder),
               "started_at": stamp, "finished_at": iso(),
               "counts": {"flows": len(main), "pass": sum(r["status"] == "PASS" and not r["flaky"] for r in main),
                          "fail": sum(r["status"] == "FAIL" for r in main), "flaky": sum(r["flaky"] for r in main),
                          "quarantine_runs": len(results) - len(main)},
               "verdict": "PASS" if main and all(r["status"] == "PASS" and not r["flaky"] for r in main) else
               ("NOT_RUN" if not main else "FAIL"),
               "results": results, "skipped": chosen["skipped"], "quarantine_changes": changed, "ledger_rows": appended}
    write_json_atomic(folder / "summary.json", summary)
    write_text_atomic(folder / "summary.md", render(summary))
    if run_dir is not None:  # a regression run's report reads its automated part from here (release_readiness.py)
        pointer = Path(run_dir) / "suite-runs.json"
        known = read_json(pointer).get("suites", []) if pointer.is_file() else []
        write_json_atomic(pointer, {"suites": known + [str(folder)]})
    return summary


def render(summary: dict) -> str:
    if summary.get("dry_run"):
        lines = [f"suite {summary['suite']} ({summary['platform']}), dry run: {len(summary['main'])} flows, "
                 f"{len(summary['quarantine'])} in quarantine, {len(summary['skipped'])} skipped"]
        lines += [f"- {i['case_id']} {i['flow']}: {i['reason']}" for i in summary["main"]]
        lines += [f"- quarantine {i['case_id']} {i['flow']}" for i in summary["quarantine"]]
        lines += [f"- skipped {i['case_id']}: {i['reason']}" for i in summary["skipped"]]
        return "\n".join(lines)
    c = summary["counts"]
    lines = [f"# Suite {summary['suite']} ({summary['platform']}, {summary['device']}, build {summary['build']}): "
             f"{summary['verdict']}", "",
             f"{c['flows']} flows: {c['pass']} pass, {c['fail']} fail, {c['flaky']} flaky (not evidence); "
             f"{c['quarantine_runs']} quarantined flows ran apart (rule 50).", ""]
    for r in summary["results"]:
        if r["status"] == "FAIL" or r["flaky"] or r["group"] == "quarantine":
            failure = r.get("failure") or {}
            lines.append(f"- {r['group']} {r['case_id']} {r['status']}{' flaky' if r['flaky'] else ''}: {r['flow']}"
                         + (f"; failed at {failure.get('command') or ''} {failure.get('message') or ''}".rstrip() if failure else ""))
    for change in summary.get("quarantine_changes") or []:
        lines.append(f"- {change['case_id']} {'enters' if change['quarantine'] else 'leaves'} the quarantine "
                     f"(flaky rate {change['flaky_rate']})")
    lines += [f"- skipped {s['case_id']}: {s['reason']}" for s in summary.get("skipped") or []]
    lines += ["", f"JUnit reports: {summary['folder']}/junit/"]
    return "\n".join(lines) + "\n"


def junit_files(summary: dict) -> list[Path]:
    """The last JUnit report of each main-group flow (what a regression run sends to testomat.io)."""
    folder = Path(summary["folder"])
    return [folder / r["junit"] for r in summary["results"] if r["group"] == "main"]


def load_summary(folder: Path) -> dict:
    return read_json(Path(folder) / "summary.json")
