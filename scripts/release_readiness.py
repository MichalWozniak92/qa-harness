"""release_readiness.py: the release readiness report at the end of a regression run (brief section 12), no model.

`release-readiness.md` and `release-readiness.html` in the run folder:

- every critical path of the profile with the results of its cases (the cases of its areas' suites): PASS, FAIL or not
  executed, with build and executor, from this run's rows and the automated part (`qa.py suite --run <run>`);
- the regression plan's results against the exit criteria of `docs/test-plan/test-plan.json` (the facts next to each
  criterion; whether a criterion is met is the tester's call);
- open defects by priority and by area (counting queries on the database, with the data date: rule 52, gate 29);
- areas not executed or covered only by quarantined automation, the change impact (`impact.json`) when it exists;
- the run's open risks word for word and the risk acceptances of `risk-acceptance.json` (who, when, scope).

It gives facts and never recommends a release: the decision belongs to the tester and the team (rules 22 and 29).
`--summary` adds a short business summary written by Haiku from the facts only (`claude -p`, budget capped).

Usage: python3 qa.py release-readiness <run> [--summary]
"""
from __future__ import annotations

import html
import json
from pathlib import Path

from scripts import automation_index, profile as profile_mod
from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic, write_text_atomic

SUMMARY_BUDGET_USD = 0.05
SUMMARY_PROMPT = ("You write a short business summary of a release readiness report for non-technical readers. Use only the "
                  "facts in the JSON input; never add facts, numbers or a recommendation to release or not. At most five "
                  "sentences in plain English: what was tested, what failed or was not tested on critical paths, open "
                  "defects, accepted risks. No harness jargon (no run IDs, gate numbers, case IDs).")


def suite_results(run_dir: Path) -> list[dict]:
    path = Path(run_dir) / "suite-runs.json"
    out = []
    for folder in (read_json(path).get("suites") or []) if path.is_file() else []:
        summary = Path(folder) / "summary.json"
        if summary.is_file():
            data = read_json(summary)
            for item in data["results"]:
                if item["group"] == "main":
                    out.append({"id": item["case_id"], "platform": data["platform"], "status": "PASS" if item["status"] == "PASS"
                                and not item["flaky"] else ("FLAKY" if item["flaky"] else item["status"]),
                                "build": data.get("build"), "executed_by": "maestro", "suite": data["suite"]})
    return out


def collect(run_dir: Path, root: Path = ROOT) -> dict:
    from scripts import impact, qa_db, testcase_files
    run_dir, root = Path(run_dir).resolve(), Path(root)
    data = profile_mod.load(root)
    run = read_json(run_dir / "run.json")
    results = read_json(run_dir / "run-results.json")
    rows = [{"id": s["id"], "platform": s["platform"], "status": s.get("status") or "NOT_RUN", "build": s.get("build"),
             "executed_by": s.get("executed_by") or "-", "final": s.get("final")} for s in results.get("scenarios", [])]
    rows += suite_results(run_dir)
    cases = testcase_files.load_all(root)
    plan = read_json(run_dir / "plan.json")
    for case in plan.get("cases", []):
        cases.setdefault(case["id"], case)
    area_map = impact.areas(root)
    index = automation_index.load(root, missing_ok=True).get("entries") or {}
    paths = []
    for path in data.get("critical_paths") or []:
        suites = {(area_map.get(a) or {}).get("suite", "").lower() for a in path.get("areas") or []}
        mine = sorted(c for c, case in cases.items() if (case.get("suite") or "").lower() in suites)
        found = [r for r in rows if r["id"] in mine]
        quarantined = [c for c in mine if (index.get(c) or {}).get("quarantine")]
        covered = {r["id"] for r in found}
        status = ("FAIL" if any(r["status"] == "FAIL" for r in found) else
                  "NOT_EXECUTED" if not found else
                  "PASS" if covered == set(mine) and all(r["status"] in {"PASS", "NOT_APPLICABLE"} for r in found) else
                  "INCOMPLETE")  # a case of the path without a result, or a result that is not PASS
        paths.append({"path": path["path"], "weight": path.get("weight"), "status": status, "cases": len(mine),
                      "results": found, "quarantined": quarantined})
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    plan_path = root / "docs/test-plan/test-plan.json"
    model = read_json(plan_path) if plan_path.is_file() else {}
    model = model.get("model") or model
    bugs = {}
    for name in ("open_bugs_by_priority", "bugs_by_area"):
        try:
            bugs[name] = qa_db.stats(root, data, name)
        except HarnessError as exc:
            bugs[name] = {"query": name, "error": str(exc)[:200]}
    risks = read_json(run_dir / "risk-acceptance.json").get("acceptances", []) if (run_dir / "risk-acceptance.json").is_file() else []
    executed = {r["id"] for r in rows if r["status"] not in {"NOT_RUN"}}
    areas_not_run = sorted({p["path"] for p in paths if p["status"] == "NOT_EXECUTED"})
    impact_data = read_json(run_dir / "impact.json") if (run_dir / "impact.json").is_file() else None
    return {"schema_version": 1, "generated_at": iso(), "run_id": run["run_id"], "issue": run.get("issue"),
            "mode": run.get("mode"), "release": run.get("release"), "critical_paths": paths, "counts": counts,
            "rows": len(rows), "executed_cases": len(executed),
            "exit_criteria": model.get("exitCriteria") or [], "open_bugs": bugs, "areas_not_executed": areas_not_run,
            "quarantine": sorted(c for c, e in index.items() if e.get("quarantine")),
            "impact": {"base": impact_data["base"], "head": impact_data["head"], "areas": [a["area"] for a in impact_data["areas"]],
                       "subset": len(impact_data["regression_subset"])} if impact_data else None,
            "open_risks": results.get("open_risks") or [], "risk_acceptances": risks,
            "verdict": (results.get("verdict") or {}).get("status")}


def _bug_table(result: dict) -> list[str]:
    if result.get("error"):
        return [f"- {result['query']}: not available ({result['error']})"]
    if result.get("rows") is None:
        return [f"- {result['query']}: {result.get('message')}"]
    lines = [f"Data as of {result.get('as_of') or 'never synced'}" + (" (stale)" if result.get("stale") else ""), "",
             "| " + " | ".join(result["columns"]) + " |", "|" + " --- |" * len(result["columns"])]
    lines += ["| " + " | ".join(str(v) for v in row) + " |" for row in result["rows"]]
    return lines


def render(facts: dict) -> str:
    lines = [f"# Release readiness: {facts.get('issue') or facts['run_id']}", "",
             "Facts for the release decision; the decision belongs to the tester and the team (rules 22 and 29).", "",
             f"Results: {facts['rows']} rows ({', '.join(f'{k} {v}' for k, v in sorted(facts['counts'].items())) or 'none'}); "
             f"run verdict {facts.get('verdict') or 'not computed'}.", "", "## Critical paths", "",
             "| Path | Weight | Status | Cases | Results (case platform status build executor) |",
             "| --- | --- | --- | --- | --- |"]
    for p in facts["critical_paths"]:
        detail = "; ".join(f"{r['id']} {r['platform']} {r['status']} {r.get('build') or '-'} {r['executed_by']}" for r in p["results"][:6])
        lines.append(f"| {p['path']} | {p['weight'] or '-'} | {p['status']} | {p['cases']} | {detail or '-'} |")
    lines += ["", "## Exit criteria", ""]
    lines += [f"- {c if isinstance(c, str) else json.dumps(c, ensure_ascii=False)} (tester's assessment)" for c in facts["exit_criteria"]] \
        or ["- No exit criteria in docs/test-plan/test-plan.json."]
    lines += ["", "## Open defects by priority", ""] + _bug_table(facts["open_bugs"].get("open_bugs_by_priority", {}))
    lines += ["", "## Open defects by area", ""] + _bug_table(facts["open_bugs"].get("bugs_by_area", {}))
    lines += ["", "## Not executed or in quarantine", ""]
    lines += [f"- Critical path not executed: {a}" for a in facts["areas_not_executed"]]
    lines += [f"- Automation in quarantine (its result is not evidence): {c}" for c in facts["quarantine"]]
    if not facts["areas_not_executed"] and not facts["quarantine"]:
        lines.append("- None.")
    if facts.get("impact"):
        i = facts["impact"]
        lines += ["", "## Change impact", "", f"{i['base'][:12]}..{i['head'][:12]}: areas {', '.join(i['areas']) or 'none'}; "
                  f"regression subset of {i['subset']} cases (impact.md)."]
    lines += ["", "## Open risks", ""] + ([f"- {r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)}"
                                           for r in facts["open_risks"]] or ["- None recorded."])
    lines += ["", "## Risk acceptances", ""] + ([f"- {a.get('risk')} (scope {a.get('scope')}): accepted by {a.get('accepted_by')} "
                                                 f"on {a.get('accepted_at')}" + (f", {a['link']}" if a.get("link") else "")
                                                 for a in facts["risk_acceptances"]] or ["- None."])
    if facts.get("business_summary"):
        lines += ["", "## Business summary", "", facts["business_summary"]]
    return "\n".join(lines) + "\n"


def to_html(markdown: str) -> str:
    """A plain HTML page of the report (tables and lists), no external assets."""
    body, in_table, in_list = [], False, False
    for line in markdown.splitlines():
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip("|").split("|")]
            if set("".join(cells)) <= set("- "):
                continue
            tag = "td"
            if not in_table:
                body.append("<table>")
                in_table, tag = True, "th"
            body.append("<tr>" + "".join(f"<{tag}>{html.escape(c)}</{tag}>" for c in cells) + "</tr>")
            continue
        if in_table:
            body.append("</table>")
            in_table = False
        if line.startswith("- "):
            if not in_list:
                body.append("<ul>")
                in_list = True
            body.append(f"<li>{html.escape(line[2:])}</li>")
            continue
        if in_list:
            body.append("</ul>")
            in_list = False
        if line.startswith("## "):
            body.append(f"<h2>{html.escape(line[3:])}</h2>")
        elif line.startswith("# "):
            body.append(f"<h1>{html.escape(line[2:])}</h1>")
        elif line.strip():
            body.append(f"<p>{html.escape(line)}</p>")
    body += ["</table>"] if in_table else []
    body += ["</ul>"] if in_list else []
    style = ("body{font-family:-apple-system,Helvetica,sans-serif;margin:2em;max-width:70em}table{border-collapse:collapse}"
             "td,th{border:1px solid #bbb;padding:4px 8px;text-align:left;vertical-align:top}th{background:#eee}")
    return f"<!doctype html><html><head><meta charset='utf-8'><title>Release readiness</title><style>{style}</style></head><body>" \
           + "\n".join(body) + "</body></html>\n"


def build(run_dir: Path, root: Path = ROOT, summary: bool = False, runner=None) -> dict:
    run_dir = Path(run_dir).resolve()
    facts = collect(run_dir, root)
    if summary:
        from scripts import claude_print
        kwargs = {"runner": runner} if runner else {}
        result = claude_print.run("haiku", SUMMARY_PROMPT, json.dumps({k: v for k, v in facts.items() if k != "open_bugs"},
                                                                      ensure_ascii=False)[:20000], None, SUMMARY_BUDGET_USD, **kwargs)
        facts["business_summary"] = result.text.strip()
        facts["summary_cost_usd"] = result.cost_usd
    text = render(facts)
    write_json_atomic(run_dir / "release-readiness.json", facts)
    write_text_atomic(run_dir / "release-readiness.md", text)
    write_text_atomic(run_dir / "release-readiness.html", to_html(text))
    return {"markdown": "release-readiness.md", "html": "release-readiness.html", "critical_paths": len(facts["critical_paths"]),
            "not_executed": facts["areas_not_executed"], "quarantine": facts["quarantine"],
            "summary_cost_usd": facts.get("summary_cost_usd")}
