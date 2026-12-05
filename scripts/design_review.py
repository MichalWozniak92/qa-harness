"""design_review.py: the Figma comparison of a run (brief section 8, rule 41, gate 22; build step 7).

`python3 qa.py figma ...` covers the whole path after the tester's manual export:

1. `request`, `import`, `decline`, `map`: frames into `design/figma/` (scripts/figma_import.py).
2. The executor saves the same state of the app as `design/app/<case>__<screen>__<state>__<platform>.png`
   (`python3 qa.py device shot ... --design <screen>__<state>`), on a device whose width is closest to the frame.
3. `compare`: scripts/ui_compare.py for every app shot with its frame (the platform's own frame, else `any`): side by
   side, overlay, diff map and the regions with the largest difference, each with a crop from both images under
   `prepped/`, and the dominant colours with CIEDE2000. The pixel diff points at places; it never gives a verdict.
4. `order`: `orders/figma-compare-<n>.md` for the `figma-compare` subagent (Sonnet, background), which views the region
   crops only, never whole screens in the superagent's or an executor's context, and writes
   `proposals/design-review-<n>.json`.
5. `review`: validates that proposal (every difference has crops from both images, a colour difference has a
   CIEDE2000 above the limit, a requirement failure names its basis) and renders `design-review.md`.
6. `decide`: the tester confirms or rejects each difference before any defect draft (rule 41). A screen the subagent
   judged `not_comparable` (another state, other data, a frame the script could not place) gets the tester's own
   decision from its side by side instead: `decide --pair <pair> --decision pass|fail --note "<what was compared>"`.
7. `verdict`: once every difference and every not comparable screen is decided, the status of each design comparison
   case (plan cases with `design_frames`) as a tester proposal merged by `qa.py state`: PASS when nothing was
   confirmed, FAIL with the classification of the confirmed differences (requirement failure when an acceptance
   criterion refers to the design, otherwise extended; rule 3). A not comparable screen is never a PASS by itself
   (build step 7 demo: the verdict turned one into a PASS without any comparison).
8. `gate`: gate 22, every screen and state in scope has a side by side, a diff map and a design-review.md entry, or a
   recorded reason.

Without a Dev seat the harness knows no exact sizes or tokens from Figma, so spacing and sizes are judged relative to
the frame and colours by number (brief section 8).
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
from pathlib import Path

from scripts import figma_import
from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic, write_text_atomic
from scripts.jsonschema_lite import validate

CASE = r"L-[0-9a-f]{6,12}"
APP_SHOT = re.compile(rf"^(?P<case>{CASE})__(?P<screen>{figma_import.SLUG})__(?P<state>{figma_import.SLUG})__"
                      r"(?P<platform>ios|android|web)$")
SCHEMA = "config/design-review.schema.json"
CATEGORIES = ("layout", "spacing", "typography", "colour", "icons-images", "text", "states", "components")
OVERVIEW_SIDE = 1280
PENDING_SUBTYPE = "design_review_pending"


def _rel(run_dir: Path, path: Path) -> str:
    return Path(path).relative_to(run_dir).as_posix()


def app_shots(run_dir: Path, cases: set[str] | None = None) -> list[dict]:
    shots = []
    for path in sorted((Path(run_dir) / "design/app").glob("*.png")):
        match = APP_SHOT.match(path.stem)
        if match and (not cases or match["case"] in cases):
            shots.append({"pair": path.stem, "file": f"design/app/{path.name}", **match.groupdict()})
    return shots


def design_cases(run_dir: Path, root: Path = ROOT) -> dict[str, dict]:
    from scripts import state
    plan = state.load(run_dir, "plan.json", root)
    return {c["id"]: c for c in plan["cases"] if c.get("design_frames")}


def _overview(source: Path, target: Path, runner=subprocess.run) -> Path | None:
    """A shrunk side by side for orientation (the guard lets roles view run images only under prepped/)."""
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        proc = runner(["sips", "-Z", str(OVERVIEW_SIDE), str(source), "--out", str(target)], capture_output=True,
                      text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return target if proc.returncode == 0 and target.is_file() else None


def compare(run_dir: Path, root: Path = ROOT, cases: list[str] | None = None, runner=subprocess.run,
            engine=None) -> dict:
    """Every app shot against its frame; the summary lists pairs, app shots without a frame and frames without a shot."""
    from scripts import ui_compare
    run_dir = Path(run_dir).resolve()
    engine = engine or ui_compare.compare
    profile_design = _design_settings(root)
    pairs, missing_frames = [], []
    for shot in app_shots(run_dir, set(cases or [])):
        frame = figma_import.frame_for(run_dir, shot["screen"], shot["state"], shot["platform"])
        if frame is None:
            missing_frames.append({"pair": shot["pair"], "reason": f"no frame {shot['screen']}__{shot['state']}__"
                                   f"{shot['platform']} (or __any) in design/figma/"})
            continue
        out = run_dir / "design/compare" / shot["pair"]
        if out.exists():
            shutil.rmtree(out)
        crop = (profile_design.get("crop") or {}).get(shot["platform"])
        result = engine(run_dir / frame["file"], run_dir / shot["file"], out, shot["platform"], crop=crop,
                        delta_e_limit=float(profile_design.get("delta_e_limit", 5.0)), root=root)
        overview = _overview(out / result["files"]["side_by_side"], out / "prepped/side-by-side.png", runner)
        pairs.append({**shot, "frame": frame["file"], "frame_accuracy": frame.get("accuracy", "export"),
                      "frame_link": frame.get("link"), "compare_dir": _rel(run_dir, out),
                      "side_by_side": _rel(run_dir, out / result["files"]["side_by_side"]),
                      "diff": _rel(run_dir, out / result["files"]["diff"]),
                      "overlay": _rel(run_dir, out / result["files"]["overlay"]),
                      "overview": _rel(run_dir, overview) if overview else None,
                      "height_mismatch_px": result.get("height_mismatch_px", 0), "diff_ratio": result.get("diff_ratio"),
                      "located": result.get("located"),
                      "regions": [{**r, "crops": {k: _rel(run_dir, out / v) for k, v in r["crops"].items()}}
                                  for r in result.get("regions", [])]})
    shot_frames = {(s["screen"], s["state"]) for s in app_shots(run_dir)}
    requests = figma_import.load_requests(run_dir)["frames"]
    without_shot = [f["name"] for f in requests if f.get("status") in {"imported", "screenshot"}
                    and (f["screen"], f["state"]) not in shot_frames]
    summary = {"schema_version": 1, "compared_at": iso(), "pairs": pairs, "missing_frames": missing_frames,
               "frames_without_app_shot": without_shot}
    write_json_atomic(run_dir / "design/compare/summary.json", summary)
    return summary


def _design_settings(root: Path) -> dict:
    from scripts import profile as profile_mod
    try:
        data = profile_mod.load(root, require_project=False)
    except HarnessError:
        return {}
    return data.get("design") or {}


def _requirements(root: Path, ids: list[str]) -> list[str]:
    from scripts import requirements_registry
    known = requirements_registry.all_requirements(root)
    lines = []
    for rid in ids:
        req = known.get(rid)
        if req:
            lines.append(f"- {rid}: {req.get('text') or req.get('statement') or req.get('title') or ''}".rstrip())
    return lines


def _basis_ids(case: dict) -> list[str]:
    basis = case.get("basis")
    items = basis if isinstance(basis, list) else [basis] if basis else []
    found = []
    for item in items:
        found += re.findall(r"\b[A-Z][A-Z0-9]*-(?:REQ|R|AC|BR|D)-?[0-9]+\b|\bR-[0-9]+\b", json.dumps(item))
    return sorted(set(found))


def write_order(run_dir: Path, root: Path = ROOT) -> dict:
    run_dir = Path(run_dir).resolve()
    summary_path = run_dir / "design/compare/summary.json"
    if not summary_path.is_file():
        raise HarnessError("No comparison yet: python3 qa.py figma compare <run>")
    summary = read_json(summary_path)
    if not summary["pairs"]:
        raise HarnessError("The comparison has no pair: the executor saves design/app/<case>__<screen>__<state>__"
                           "<platform>.png and the frame is in design/figma/")
    try:
        cases = design_cases(run_dir, root)
    except HarnessError:
        cases = {}
    existing = sorted(int(m.group(1)) for p in (run_dir / "orders").glob("figma-compare-*.md")
                      if (m := re.fullmatch(r"figma-compare-(\d+)\.md", p.name)))
    number = (existing[-1] if existing else 0) + 1
    lines = [f"# Figma comparison {number}", "",
             "Your procedure: `.claude/skills/qa-design-compare/SKILL.md`. Read only the files below: the region crops and "
             "the shrunk overview under `prepped/`, never the full-size images.", ""]
    for pair in summary["pairs"]:
        case = cases.get(pair["case"], {})
        lines += [f"## {pair['pair']}", "",
                  f"- Case {pair['case']}: {case.get('title', '(not a design case of the plan)')}",
                  f"- Screen `{pair['screen']}`, state `{pair['state']}`, platform {pair['platform']}",
                  f"- Frame: `{pair['frame']}` ({'a screenshot of the frame: less accurate' if pair['frame_accuracy'] == 'screenshot' else 'exported'})"
                  + (f", link {pair['frame_link']}" if pair.get("frame_link") else ""),
                  f"- App: `{pair['file']}`",
                  f"- Overview (design, app, diff map): `{pair['overview']}`" if pair.get("overview") else "- Overview: none",
                  f"- Height difference after the crop and scaling: {pair['height_mismatch_px']} px",
                  f"- Placement: {placement(pair.get('located'))}", "",
                  "| Region | Box x,y,w,h | Diff | Design colour | App colour | ΔE00 | Crops |", "| --- | --- | --- | --- | --- | --- | --- |"]
        for region in pair["regions"]:
            lines.append(f"| {region['id']} | {','.join(str(v) for v in region['box'])} | {region['diff_ratio']:.0%} | "
                         f"{_hex(region.get('design_color'))} | {_hex(region.get('app_color'))} | "
                         f"{region.get('delta_e00') if region.get('delta_e00') is not None else '-'} | "
                         f"`{region['crops']['design']}`, `{region['crops']['app']}` |")
        if not pair["regions"]:
            lines.append("| - | - | - | - | - | - | no region above the threshold |")
        requirements = _requirements(root, _basis_ids(case)) if case else []
        lines += ["", "Requirements of the case (a difference is a requirement failure only when one of them refers "
                  "to the design):", *(requirements or ["- none named: differences are extended (rule 3)"]), ""]
    lines += ["## Output", "",
              f"- `proposals/design-review-{number}.json` following `config/design-review.schema.json`: one entry per pair "
              "above, every difference with both crops, a category, weight, confidence 0-10 and classification.",
              f"- Reply in one line: `figma-compare-{number}: <pairs> pairs, <differences> differences`.", ""]
    path = run_dir / "orders" / f"figma-compare-{number}.md"
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_text_atomic(path, "\n".join(lines))
    return {"order": _rel(run_dir, path), "pairs": len(summary["pairs"]), "proposal": f"proposals/design-review-{number}.json"}


def placement(located: dict | None) -> str:
    """How the frame was laid over the app shot, in words for the order and design-review.md."""
    if not located:
        return "whole screens, top aligned after the status bar crop"
    outside = located.get("design_rows_outside") or located.get("app_rows_outside") or [0, 0]
    rows = f"; {outside[0]} rows above and {outside[1]} below lie outside the other image and were not compared" \
        if any(outside) else ""
    if located.get("mode") == "text":
        anchors = ", ".join(located.get("anchors", []))
        return (f"the frame is part of the screen, placed by the labels both show ({anchors}) at scale "
                f"{located.get('scale')}{rows}")
    score = located.get("score")
    weak = " (low: the frame is probably not on this shot, say not_comparable unless the crops show the same state)" \
        if score is not None and score < 0.5 else ""
    what = "a whole scrolling page; the shot was located in it" if located.get("mode") == "page" else \
        "part of the screen, located in the shot"
    return f"the frame is {what} by pixel correlation, score {score}{weak}{rows}"


def _hex(rgb) -> str:
    return "#%02x%02x%02x" % tuple(int(v) for v in rgb) if rgb else "-"


# --- review -------------------------------------------------------------------------------------

def check_proposal(run_dir: Path, proposal: dict, root: Path = ROOT) -> list[str]:
    run_dir = Path(run_dir).resolve()
    problems = [f"schema: {e}" for e in validate(proposal, read_json(Path(root) / SCHEMA))[:10]]
    if problems:
        return problems
    summary = read_json(run_dir / "design/compare/summary.json")
    pairs = {p["pair"]: p for p in summary["pairs"]}
    seen_ids, seen_pairs = set(), set()
    limit = float(_design_settings(root).get("delta_e_limit", 5.0))
    for screen in proposal["screens"]:
        pair = pairs.get(screen["pair"])
        if pair is None:
            problems.append(f"{screen['pair']} is not a compared pair (design/compare/summary.json)")
            continue
        seen_pairs.add(screen["pair"])
        regions = {r["id"]: r for r in pair["regions"]}
        if screen["verdict"] == "differences" and not screen["differences"]:
            problems.append(f"{screen['pair']}: verdict differences without a difference")
        if screen["verdict"] != "differences" and screen["differences"]:
            problems.append(f"{screen['pair']}: verdict {screen['verdict']} with differences")
        for diff in screen["differences"]:
            key = f"{screen['pair']} {diff['id']}"
            if diff["id"] in seen_ids:
                problems.append(f"{diff['id']} is used twice")
            seen_ids.add(diff["id"])
            for side in ("design_crop", "app_crop"):
                crop = diff.get(side) or ""
                if not crop.startswith(pair["compare_dir"] + "/prepped/") or not (run_dir / crop).is_file():
                    problems.append(f"{key}: {side} {crop!r} is not a crop of this pair under {pair['compare_dir']}/prepped/ "
                                    "(gate 22: every difference has crops from both images)")
            region = regions.get(diff.get("region") or "")
            if diff.get("region") and region is None:
                problems.append(f"{key}: region {diff['region']} is not a region of this pair")
            if diff["category"] == "colour":
                delta = diff.get("delta_e00")
                measured = region.get("delta_e00") if region else None
                if delta is None or delta <= limit:
                    problems.append(f"{key}: a colour difference needs a CIEDE2000 above {limit:g} (brief section 8)")
                elif measured is not None and abs(float(measured) - float(delta)) > 0.5:
                    problems.append(f"{key}: delta_e00 {delta} differs from the script's {measured} for {diff['region']}")
            if diff["classification"] == "requirement_failure" and not diff.get("basis"):
                problems.append(f"{key}: a requirement failure names the requirement that refers to the design (rule 3)")
    for name in sorted(set(pairs) - seen_pairs):
        problems.append(f"{name} has no entry in the proposal")
    return problems


def review(run_dir: Path, proposal_path: Path, root: Path = ROOT) -> dict:
    run_dir = Path(run_dir).resolve()
    path = Path(proposal_path)
    path = path if path.is_absolute() else run_dir / path
    if not path.resolve().is_relative_to(run_dir / "proposals"):
        raise HarnessError("The design review proposal lives in the run's proposals/ folder")
    proposal = read_json(path)
    problems = check_proposal(run_dir, proposal, root)
    if problems:
        raise HarnessError("Design review proposal refused:\n  " + "\n  ".join(problems))
    previous = load_review(run_dir)
    decisions = {d["id"]: d.get("decision") for s in previous.get("screens", []) for d in s.get("differences", [])}
    visual = {s["pair"]: s["tester"] for s in previous.get("screens", []) if s.get("tester")}
    compared_at = read_json(run_dir / "design/compare/summary.json").get("compared_at")
    for screen in proposal["screens"]:
        for diff in screen["differences"]:
            diff["decision"] = decisions.get(diff["id"]) or {"status": "pending"}
        kept = visual.get(screen["pair"])
        if screen["verdict"] == "not_comparable" and kept and kept.get("compared_at") == compared_at:
            screen["tester"] = kept
    data = {"schema_version": 1, "reviewed_at": iso(), "proposal": _rel(run_dir, path), "screens": proposal["screens"]}
    write_json_atomic(run_dir / "design/review.json", data)
    render(run_dir)
    return {"design_review": "design-review.md", "screens": len(data["screens"]),
            "differences": sum(len(s["differences"]) for s in data["screens"])}


def load_review(run_dir: Path) -> dict:
    path = Path(run_dir) / "design/review.json"
    return read_json(path) if path.is_file() else {}


def decide_screen(run_dir: Path, pair: str, decision: str, by: str, note: str | None, basis: str | None = None) -> dict:
    """The tester's own decision on a screen the subagent judged not_comparable, from its side by side."""
    run_dir = Path(run_dir).resolve()
    data = load_review(run_dir)
    if decision not in {"pass", "fail"}:
        raise HarnessError("a screen decision is pass or fail")
    if not (note or "").strip():
        raise HarnessError("Say in --note what the tester compared on the side by side (and what differs for fail)")
    summary = read_json(run_dir / "design/compare/summary.json")
    for screen in data.get("screens", []):
        if screen["pair"] == pair:
            if screen["verdict"] != "not_comparable":
                raise HarnessError(f"{pair} was compared ({screen['verdict']}): decide its differences with --diff")
            screen["tester"] = {"status": decision, "by": by, "at": iso(), "note": note.strip(),
                                "compared_at": summary.get("compared_at"), **({"basis": basis} if basis else {})}
            write_json_atomic(run_dir / "design/review.json", data)
            render(run_dir)
            return {"pair": pair, **screen["tester"]}
    raise HarnessError(f"{pair} is not a screen of design-review.md")


def decide(run_dir: Path, diff_id: str, decision: str, by: str, note: str | None = None) -> dict:
    run_dir = Path(run_dir).resolve()
    data = load_review(run_dir)
    if decision not in {"confirmed", "rejected"}:
        raise HarnessError("decision is confirmed or rejected")
    for screen in data.get("screens", []):
        for diff in screen["differences"]:
            if diff["id"] == diff_id:
                diff["decision"] = {"status": decision, "by": by, "at": iso(), **({"note": note} if note else {})}
                write_json_atomic(run_dir / "design/review.json", data)
                render(run_dir)
                return {"id": diff_id, **diff["decision"]}
    raise HarnessError(f"{diff_id} is not a difference of design-review.md")


def render(run_dir: Path) -> Path:
    run_dir = Path(run_dir)
    data = load_review(run_dir)
    summary = read_json(run_dir / "design/compare/summary.json") if (run_dir / "design/compare/summary.json").is_file() else {}
    pairs = {p["pair"]: p for p in summary.get("pairs", [])}
    lines = ["# Design review", "",
             "Comparison of the implementation with the Figma frames from the tester's manual export (brief section 8). "
             "The pixel diff only points at regions; each difference below was judged on crops from both images. "
             "Without a Dev seat spacing and sizes are relative to the frame, colours are measured (CIEDE2000). "
             "The tester confirms each difference before a defect draft (rule 41).", "",
             "| ID | Screen | State | Platform | Case | Category | Difference | Crops (design, app) | ΔE00 | Weight | "
             "Confidence | Classification | Tester |",
             "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    matches = []
    for screen in data.get("screens", []):
        pair = pairs.get(screen["pair"], {})
        for diff in screen["differences"]:
            decision = (diff.get("decision") or {}).get("status", "pending")
            classification = "Requirement failure" + (f" ({diff['basis']})" if diff.get("basis") else "") \
                if diff["classification"] == "requirement_failure" else "Extended"
            lines.append(" | ".join([f"| {diff['id']}", pair.get("screen", ""), pair.get("state", ""), pair.get("platform", ""),
                                     pair.get("case", ""), diff["category"], _cell(diff["description"]),
                                     f"`{diff['design_crop']}`, `{diff['app_crop']}`",
                                     f"{diff['delta_e00']:.1f}" if diff.get("delta_e00") is not None else "-",
                                     diff["weight"], str(diff["confidence"]), classification, decision]) + " |")
        if not screen["differences"]:
            line = f"- {screen['pair']}: {screen['verdict']}" + (f" ({_cell(screen['note'])})" if screen.get("note") else "")
            if screen["verdict"] == "not_comparable":
                tester = screen.get("tester")
                line += (f". Tester: {tester['status']} ({tester['by']}: {_cell(tester['note'])})" if tester else
                         ". Tester: pending, decides from the side by side (python3 qa.py figma decide <run> --pair "
                         f"{screen['pair']} --decision pass|fail --by <tester> --note \"<what was compared>\")")
            matches.append(line)
    lines += ["", "## Screens without differences", "", *(matches or ["- none"]), "", "## Images per screen", ""]
    for name, pair in sorted(pairs.items()):
        lines.append(f"- {name}: side by side `{pair['side_by_side']}`, diff map `{pair['diff']}`, overlay `{pair['overlay']}`; "
                     f"{placement(pair.get('located'))}")
    gaps = gate_problems(run_dir, data, summary)
    lines += ["", "## Not compared", "", *(f"- {g}" for g in gaps["reasons"]), *([] if gaps["reasons"] else ["- none"]), ""]
    path = run_dir / "design-review.md"
    write_text_atomic(path, "\n".join(lines))
    return path


def _cell(text: str) -> str:
    return " ".join(str(text).replace("|", "/").split())


# --- gate 22 and the verdict ----------------------------------------------------------------------

def gate_problems(run_dir: Path, data: dict | None = None, summary: dict | None = None) -> dict:
    """Gate 22: problems (blocking) and recorded reasons (a screen not compared with its reason)."""
    run_dir = Path(run_dir)
    data = load_review(run_dir) if data is None else data
    if summary is None:
        path = run_dir / "design/compare/summary.json"
        summary = read_json(path) if path.is_file() else {"pairs": [], "missing_frames": [], "frames_without_app_shot": []}
    problems, reasons = [], []
    reviewed = {s["pair"] for s in data.get("screens", [])}
    for pair in summary.get("pairs", []):
        for key in ("side_by_side", "diff"):
            if not (run_dir / pair[key]).is_file():
                problems.append(f"{pair['pair']}: {key.replace('_', ' ')} is missing")
        if pair["pair"] not in reviewed:
            problems.append(f"{pair['pair']}: no entry in design-review.md (python3 qa.py figma order, then review)")
    for screen in data.get("screens", []):
        for diff in screen.get("differences", []):
            for side in ("design_crop", "app_crop"):
                if not (run_dir / diff[side]).is_file():
                    problems.append(f"{diff['id']}: {side} is missing")
    for missing in summary.get("missing_frames", []):
        problems.append(f"{missing['pair']}: {missing['reason']}")
    requests = figma_import.load_requests(run_dir)["frames"]
    for frame in requests:
        if frame.get("status") == "declined":
            reasons.append(f"{frame['name']}: {frame['reason']}")
        elif frame.get("status") == "requested":
            problems.append(f"{frame['name']}: requested but not in the inbox yet (python3 qa.py figma import, or decline "
                            "with a reason)")
    for name in summary.get("frames_without_app_shot", []):
        problems.append(f"{name}: no app screenshot of this screen and state (the executor saves design/app/...)")
    return {"problems": problems, "reasons": reasons}


def gate(run_dir: Path, root: Path = ROOT) -> dict:
    run_dir = Path(run_dir).resolve()
    found = gate_problems(run_dir)
    data = load_review(run_dir)
    pending = [d["id"] for s in data.get("screens", []) for d in s["differences"]
               if (d.get("decision") or {}).get("status", "pending") == "pending"]
    pending += [f"{s['pair']} (not_comparable: the tester decides from the side by side)" for s in data.get("screens", [])
                if s["verdict"] == "not_comparable" and not s.get("tester")]
    try:
        cases = design_cases(run_dir, root)
    except HarnessError:
        cases = {}
    shots = {s["case"] for s in app_shots(run_dir)}
    declined = {f"{f['screen']}__{f['state']}" for f in figma_import.load_requests(run_dir)["frames"]
                if f.get("status") == "declined"}
    for case_id in sorted(cases):
        if case_id in shots:
            continue
        if set(cases[case_id]["design_frames"]) <= declined:  # nothing to compare against: the reason stands (gate 22)
            found["reasons"].append(f"{case_id}: every frame of the case was declined")
        else:
            found["problems"].append(f"{case_id} is a design comparison case without an app screenshot in design/app/")
    return {"gate": 22, "passed": not found["problems"], "problems": found["problems"], "reasons": found["reasons"],
            "pending_decisions": pending}


def verdict(run_dir: Path, by: str, root: Path = ROOT) -> dict:
    """Statuses of the design comparison cases from the decided review, merged as the tester's proposal."""
    from scripts import state
    run_dir = Path(run_dir).resolve()
    result = gate(run_dir, root)
    if not result["passed"]:
        raise HarnessError("Gate 22 is not met:\n  " + "\n  ".join(result["problems"]))
    if result["pending_decisions"]:
        raise HarnessError("The tester decides every difference first (rule 41): " + ", ".join(result["pending_decisions"]))
    cases = design_cases(run_dir, root)
    data = load_review(run_dir)
    summary = read_json(run_dir / "design/compare/summary.json")
    pairs = {p["pair"]: p for p in summary["pairs"]}
    results = state.load(run_dir, "run-results.json", root)
    updates = []
    for scenario in results["scenarios"]:
        case = cases.get(scenario["id"])
        if not case or scenario.get("final"):
            continue
        screens = [s for s in data["screens"] if pairs.get(s["pair"], {}).get("case") == scenario["id"]
                   and pairs[s["pair"]]["platform"] == scenario["platform"]]
        if not screens:
            continue
        confirmed = [d for s in screens for d in s["differences"] if d["decision"]["status"] == "confirmed"]
        visual = [s for s in screens if s["verdict"] == "not_comparable"]
        failed_visual = [s for s in visual if s["tester"]["status"] == "fail"]
        crops = [x for s in screens for d in s["differences"] for x in (d["design_crop"], d["app_crop"])]
        images = [pairs[s["pair"]][k] for s in screens for k in ("side_by_side", "diff")]
        notes = "design-review.md: " + ", ".join(s["pair"] for s in screens)
        if visual:
            notes += "; not comparable for the script, decided by the tester from the side by side: " + "; ".join(
                f"{s['pair']} {s['tester']['status']} ({s['tester']['note']})" for s in visual)
        update = {"id": scenario["id"], "platform": scenario["platform"], "final": True,
                  "evidence_add": images + crops + ["design-review.md"],
                  "verification": {"notes": notes, "layers": ["Figma comparison script and the figma-compare subagent, "
                                                              "differences decided by the tester (rule 41)"],
                                   "independent_check": {"status": "PASS", "by": "tester", "record": "design-review.md decisions"}}}
        if failed_visual and not confirmed:
            first = failed_visual[0]["tester"]
            update.update(status="FAIL", classification="requirement" if first.get("basis") else "extended")
            update["verification"]["failure_interpretation"] = {
                "assertion_target": f"the screen against the frame, judged by the tester: {first['note']}",
                "requirement_source": first.get("basis") or "Figma frame " + (pairs[failed_visual[0]['pair']].get("frame_link")
                                                                             or pairs[failed_visual[0]['pair']]['frame']),
                "evidence_boundary": f"side by side {pairs[failed_visual[0]['pair']]['side_by_side']}",
                "contradiction_check": f"decided by {first['by']} from the side by side (not comparable for the script)"}
        elif confirmed:
            required = [d for d in confirmed if d["classification"] == "requirement_failure"]
            first = (required or confirmed)[0]
            update.update(status="FAIL", classification="requirement" if required else "extended")
            update["verification"]["failure_interpretation"] = {
                "assertion_target": f"{first['category']} of {first.get('region') or 'the screen'}: {first['description']}",
                "requirement_source": first.get("basis") or "Figma frame " + (pairs[screens[0]['pair']].get("frame_link") or
                                                                             pairs[screens[0]['pair']]['frame']),
                "evidence_boundary": f"crops {first['design_crop']} and {first['app_crop']}",
                "contradiction_check": f"confirmed by {first['decision'].get('by')} ({', '.join(d['id'] for d in confirmed)})"}
        else:
            update["status"] = "PASS"
        updates.append(update)
    if not updates:
        return {"updates": 0, "note": "no design comparison case waits for a verdict"}
    return {"updates": len(updates), "rows": [{"id": u["id"], "platform": u["platform"], "status": u["status"]} for u in updates],
            **state.merge_design_verdict(run_dir, updates, by, root)}


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    from scripts import run_folder
    argv = list(sys_argv() if argv is None else argv)
    if argv[:1] and argv[0] in {"request", "import", "decline", "map", "library"}:
        return figma_import.main(argv, root)
    if argv[:1] and argv[0] in {"login", "export"}:
        from scripts import figma_export
        return figma_export.main(argv, root)
    parser = argparse.ArgumentParser(prog="qa.py figma", description="Figma frames and the UI comparison of a run "
                                     "(request | import | decline | map | compare | order | review | decide | verdict | gate)")
    sub = parser.add_subparsers(dest="op", required=True)
    o = sub.add_parser("compare"); o.add_argument("run"); o.add_argument("--case", action="append")
    o = sub.add_parser("order"); o.add_argument("run")
    o = sub.add_parser("review"); o.add_argument("run"); o.add_argument("proposal")
    o = sub.add_parser("decide"); o.add_argument("run")
    which = o.add_mutually_exclusive_group(required=True)
    which.add_argument("--diff", help="a difference of design-review.md: confirmed or rejected")
    which.add_argument("--pair", help="a not_comparable screen: the tester's pass or fail from its side by side")
    o.add_argument("--decision", required=True, choices=["confirmed", "rejected", "pass", "fail"])
    o.add_argument("--by", required=True); o.add_argument("--note"); o.add_argument("--basis")
    o = sub.add_parser("verdict"); o.add_argument("run"); o.add_argument("--by", required=True)
    o = sub.add_parser("gate"); o.add_argument("run")
    for name in ("request", "import", "decline", "map", "library"):
        sub.add_parser(name, help="see scripts/figma_import.py")
    for name in ("login", "export"):
        sub.add_parser(name, help="see scripts/figma_export.py (figma_export: automated only)")
    args = parser.parse_args(argv)
    run_dir = run_folder.resolve_run(root, args.run)
    if args.op == "compare":
        out = compare(run_dir, root, args.case)
        out = {"pairs": [{"pair": p["pair"], "regions": len(p["regions"]), "side_by_side": p["side_by_side"]} for p in out["pairs"]],
               "missing_frames": out["missing_frames"], "frames_without_app_shot": out["frames_without_app_shot"]}
    elif args.op == "order":
        out = write_order(run_dir, root)
    elif args.op == "review":
        out = review(run_dir, Path(args.proposal), root)
    elif args.op == "decide" and args.pair:
        out = decide_screen(run_dir, args.pair, args.decision, args.by, args.note, args.basis)
    elif args.op == "decide":
        out = decide(run_dir, args.diff, args.decision, args.by, args.note)
    elif args.op == "verdict":
        out = verdict(run_dir, args.by, root)
    else:
        out = gate(run_dir, root)
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0 if out["passed"] else 1
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def sys_argv() -> list[str]:
    import sys
    return sys.argv[1:]
