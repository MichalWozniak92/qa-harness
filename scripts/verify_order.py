"""The Verifier's order (brief section 4: the Verifier sees the plan, the evidence and the collector summaries, never the
executor's transcript; section 8: the script decides what it can first).

`build` runs `validate_evidence.py` (gate 27), then writes `orders/verifier-<n>.md` with every row that has an executor
status but no final status yet: the case (priority, basis, expected result, assertion scope, state check), the
executor's claim (status, observed, attempts, build), the script's evidence check with its problems and notes, a short
digest of each valid accessibility tree (labels and states, so most states are judged from text), the collector summary
of a FAIL and the earlier results of the row. The Verifier answers with `proposals/status-verifier-<n>.json` written
against `base_revision`, and with request files for an independent end-state check (gate 8) or log triage.

Usage: python3 qa.py verify order <run> [--case L-x:platform ...]
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from scripts import evidence_names, image_prep, validate_evidence
from scripts.common import ROOT, HarnessError, read_json, write_json_atomic, write_text_atomic


def _next_number(run_dir: Path) -> int:
    found = [int(p.stem.rsplit("-", 1)[-1]) for p in (Path(run_dir) / "orders").glob("verifier-*.md")
             if p.stem.rsplit("-", 1)[-1].isdigit()]
    return max(found, default=0) + 1


def rows_to_verify(results: dict, only: set[tuple[str, str]] | None = None) -> list[dict]:
    """Rows without a final status; a design comparison row waiting for the design review is decided by
    `python3 qa.py figma verdict` after the tester's decisions (rule 41), never by the Verifier."""
    return [s for s in results["scenarios"] if not s.get("final") and not s.get("imported_from") and s.get("status")
            and s.get("subtype") != "design_review_pending" and (only is None or (s["id"], s["platform"]) in only)]


IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg"}


def _prepare_images(run_dir: Path, scenario: dict, check: dict, runner) -> tuple[list[str], list[str]]:
    """Images of a row the Verifier must look at (the script could not decide it, or it is a FAIL: gates 7 and 9),
    prepared here because the superagent's plain `python3 qa.py` call runs outside the sandbox and the Verifier's
    shell may not (sips writes to the system temp folder)."""
    if check.get("result") != "undecided" and scenario.get("status") != "FAIL":
        return [], []
    prepared, failed = [], []
    for relative in scenario.get("evidence") or []:
        source = Path(run_dir) / relative
        if source.suffix.lower() not in IMAGE_SUFFIXES or not source.is_file():
            continue
        try:
            prepared.append(image_prep.prep(run_dir, source, runner=runner).relative_to(Path(run_dir).resolve()).as_posix())
        except HarnessError as exc:
            failed.append(f"{relative}: {exc}")
    return prepared, failed


def _row_block(run_dir: Path, scenario: dict, case: dict, check: dict, images: tuple[list[str], list[str]] = ([], []),
               run_id: str = "") -> list[str]:
    key = f"{scenario['id']} {scenario['platform']}"
    lines = [f"### {key}: {scenario.get('title', case.get('title', ''))}", "",
             f"- Priority {case.get('priority', '?')}, {scenario.get('classification', case.get('classification'))}, basis "
             f"{case.get('basis', '-')}, assertion scope {scenario.get('assertion_scope')}, data mode {scenario.get('data_mode')}",
             f"- Expected (oracle, rule 58): {case.get('expected') or scenario.get('expected', '')}"]
    if case.get("state_check"):
        lines.append(f"- State check planned: {case['state_check']}")
    if case.get("any_of"):
        from scripts import exec_queue
        pick = exec_queue.any_pick(run_id, case, scenario["platform"])
        lines.append(f"- Any {pick['name']}: the order named **{pick['option']}** for this run")
    timing = scenario.get("timing") or {}
    lines.append(f"- Executor claim: {scenario['status']}{'/' + scenario['subtype'] if scenario.get('subtype') else ''} by "
                 f"{scenario.get('executed_by')} on build {scenario.get('build', '?')}, attempts {timing.get('attempts', '?')}, "
                 f"window {timing.get('start', '?')} - {timing.get('end', '?')}")
    if scenario.get("observed"):
        lines.append(f"- Observed (the executor's words, not proof): {scenario['observed'][:700]}")
    if scenario.get("reason"):
        lines.append(f"- Reason given: {scenario['reason'][:400]}")
    if scenario.get("state_check"):
        sc = scenario["state_check"]
        lines.append(f"- State check through the API: {sc.get('status')} ({sc.get('record', '-')})")
    record = Path(run_dir) / "state-checks" / f"{scenario['id']}-{scenario['platform']}-state.json"
    if record.is_file():  # the newest check, also one run after the row merged (gate 8; first project 2026-12-05)
        rc = read_json(record)
        counts = f", {rc['tests']} tests, {rc.get('failures', 0)} failures" if rc.get("tests") is not None else ""
        lines.append(f"- State check record `{record.relative_to(run_dir).as_posix()}`: {rc.get('status')}{counts}, test "
                     f"`{rc.get('test', '-')}`, checked at {rc.get('checked_at', '?')}"
                     + (f"; {rc['reason'][:200]}" if rc.get("reason") else ""))
    if scenario.get("retest_of") or scenario.get("retest_parent"):
        lines.append(f"- Retest of {scenario.get('retest_of') or scenario.get('retest_parent')}")
    lines.append(f"- Evidence check (script, gate 27): {check.get('result')}")
    lines += [f"  - problem: {p}" for p in check.get("problems", [])[:6]]
    lines += [f"  - note: {n}" for n in check.get("notes", [])[:6]]
    for tree, digest in (check.get("digest") or {}).items():
        lines.append(f"- Tree digest of `{tree}` (labels and states):")
        lines += [f"  - {line}" for line in digest[:20]]
    lines.append("- Evidence files: " + (", ".join(f"`{e}`" for e in scenario.get("evidence") or []) or "none"))
    prepared, failed = images
    if prepared:
        lines.append("- Prepared images (view these): " + ", ".join(f"`{p}`" for p in prepared))
    lines += [f"- Image not prepared: {f[:200]}" for f in failed]
    if scenario["status"] in {"FAIL", "INCONCLUSIVE"} or scenario.get("executed_by") in {"maestro", "playwright"}:
        summary = evidence_names.summary_path(run_dir, scenario["id"], scenario["platform"])
        lines.append(f"- Collector summary: `{summary.relative_to(run_dir).as_posix()}`" if summary.is_file()
                     else "- Collector summary: none for this platform (gate 9)")
    for earlier in (scenario.get("previous") or [])[-3:]:
        lines.append(f"- Earlier in this run: {earlier.get('status')} (batch {earlier.get('batch', '?')}, "
                     f"{earlier.get('status_source', 'executor')}){': ' + earlier['reason'][:160] if earlier.get('reason') else ''}")
    return lines + [""]


def build(run_dir: Path, root: Path = ROOT, only: set[tuple[str, str]] | None = None, runner=subprocess.run) -> dict:
    run_dir = Path(run_dir).resolve()
    results = read_json(run_dir / "run-results.json")
    plan = read_json(run_dir / "plan.json")
    run = read_json(run_dir / "run.json")
    rows = rows_to_verify(results, only)
    if not rows:
        raise HarnessError("Nothing to verify: every row with a status is final or imported")
    report = validate_evidence.check_run(run_dir, root, write=only is None)
    checks = {(r["id"], r["platform"]): r for r in report["scenarios"]}
    cases = {c["id"]: c for c in plan["cases"]}
    number = _next_number(run_dir)
    name = f"verifier-{number}"
    proposal = f"proposals/status-verifier-{number}.json"
    lines = [f"# Verifier order {number}: run {run['run_id']}, {run.get('issue') or 'no ticket'}", "",
             "Your procedure is `.claude/skills/qa-verify/SKILL.md`; read it first. This order is all you know: no "
             "conversation, no executor transcript (brief section 4).", "",
             "## Inputs", "",
             f"- `run-results.json` revision {results['revision']} (write your proposal with `base_revision` "
             f"{results['revision']})", "- `evidence-check.json` (the script's checks, summarised per row below)",
             "- `plan.json` cases and `requirements/` entries named as basis; collector summaries of failures",
             "- Images: the prepared images listed under a row (rows the script could not decide and FAIL rows). Any "
             "other image only through `python3 qa.py image prep <run> <file> [--crop x,y,w,h]` run as a command of "
             "its own from the project root (no `cd`, pipe or `&&`: only that form runs outside the sandbox), and only "
             "when the assertion is about appearance (gate 7)", "",
             f"## Rows to verify ({len(rows)})", ""]
    prepared = 0
    for scenario in rows:
        key = (scenario["id"], scenario["platform"])
        images = _prepare_images(run_dir, scenario, checks.get(key, {}), runner)
        prepared += len(images[0])
        lines += _row_block(run_dir, scenario, cases.get(scenario["id"], {}), checks.get(key, {}), images, run["run_id"])
    lines += ["## Outputs", "",
              f"- `{proposal}`: kind `status`, role `verifier`, one update per row above (config/proposal.schema.json).",
              "- `requests/<name>.json` (config/request.schema.json): `exec-api` for an independent end-state check of a P0 "
              "PASS (gate 8), `log-triage` for a FAIL with crash or error lines, `exec-<platform>` for a row that needs "
              "a repeat; the superagent runs them.", "- A reply of at most 15 lines: counts per status, refused PASS rows, "
              "requests written.", ""]
    md = run_dir / "orders" / f"{name}.md"
    write_text_atomic(md, "\n".join(lines))
    write_json_atomic(run_dir / "orders" / f"{name}.json", {"schema_version": 1, "run_id": run["run_id"], "number": number,
                                                            "base_revision": results["revision"], "proposal": proposal,
                                                            "rows": [{"id": s["id"], "platform": s["platform"]} for s in rows]})
    return {"order": f"orders/{name}.md", "proposal": proposal, "rows": len(rows), "evidence": report["summary"],
            "base_revision": results["revision"], "images_prepared": prepared}
