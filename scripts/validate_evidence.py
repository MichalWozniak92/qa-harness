"""Pass evidence checked by a script before the Verifier (brief section 8, gate 27; rule 2).

For every PASS the script decides what it can without a model and leaves the rest to the Verifier:

- agent execution: an accessibility tree of the case (`a11y/…json`) captured inside the case window on the scenario's
  platform (and build, when the tree names one), a screenshot next to it, no file that is a copy of another case's or an
  earlier run's evidence (sha256 against the run and the ledger), and the tree holds at least one text or identifier the
  case's expected result quotes; Mocked FE needs a flow handled by a `qa-` rule (gate 6);
- automation (Maestro, Playwright, API framework): a passing JUnit report of this run on the platform (rule 12);
- the tester: at least one device evidence file of the case on the platform (brief section 8).

Results: `ok`, `fail` (the PASS is refused: INCONCLUSIVE/no_evidence), `undecided` (the expected result quotes nothing
the script can look for, so the Verifier judges the screenshot; gate 7) or `not_applicable` (not a PASS). A FAIL from
execution is checked for its collector summary (gate 9). The result is written to `evidence-check.json` in the run folder
for the Verifier's order; `qa.py state` runs the same check again when a Verifier proposal merges, so a PASS the script
refuses can never become final.

Usage: python3 qa.py verify check <run>
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from xml.etree import ElementTree as ET

from scripts import evidence_names
from scripts.common import ROOT, HarnessError, iso, parse_iso, read_json, write_json_atomic

OUTPUT = "evidence-check.json"
TOLERANCE = timedelta(seconds=5)
TREE_KEYS = ("label", "value", "text", "identifier", "name", "content-desc", "contentDescription", "resource-id",
             "resourceId", "hint", "title", "placeholder", "id")
QUOTED = re.compile(r"'([^'\n]{2,120})'|\"([^\"\n]{2,120})\"|‘([^’\n]{2,120})’|“([^”\n]{2,120})”")
RUNNERS = {"maestro", "playwright", "api-framework"}
MEDIA_DIRS = ("screenshots/", "a11y/", "recordings/")
IOS_MARKERS = ("UIApplication", "XCUIElementType", "FlutterSemanticsObject", "AXApplication")
ANDROID_MARKERS = ("android.widget.", "android.view.", "resource-id", "com.android.")


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def _fold(text: str) -> str:
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", text.replace("&amp;", "&")).lower()


def _norm(text: str) -> str:
    return _fold(text).strip()


# A count placeholder in a quoted text ('Show results (N)', 'N1 items'): planners write N, M, N1, N2 for a number the
# executor reads at run time, so the tree holds a digit there, never the letter.
PLACEHOLDER = re.compile(r"(?<![A-Za-z0-9])[NM][0-9]?(?![A-Za-z0-9])")
NUMBER = r"\d+(?:[.,  ]\d{3})*(?:[.,]\d+)?"


def _placeholder_pattern(text: str) -> re.Pattern | None:
    """The quoted text as a pattern in which every count placeholder matches a number; None without a placeholder."""
    text = text.strip()
    if not PLACEHOLDER.search(text):
        return None
    parts, last = [], 0
    for match in PLACEHOLDER.finditer(text):
        parts += [re.escape(_fold(text[last:match.start()])), NUMBER]
        last = match.end()
    parts.append(re.escape(_fold(text[last:])))
    return re.compile("".join(parts))


def _in_tree(text: str, texts: set[str]) -> bool:
    """The literal text first; a text with a count placeholder also matches the same text with any number in its place."""
    norm = _norm(text)
    if any(norm in node for node in texts):
        return True
    pattern = _placeholder_pattern(text)
    return bool(pattern) and any(pattern.search(node) for node in texts)


def assertion_texts(case: dict) -> list[str]:
    """Texts the expected result quotes (the assertion's visible texts and identifiers); case `assert_texts` first."""
    found = [t for t in case.get("assert_texts") or [] if isinstance(t, str) and t.strip()]
    for match in QUOTED.finditer(case.get("expected") or ""):
        text = next(g for g in match.groups() if g)
        if text.strip() and text not in found:
            found.append(text)
    return found


def tree_texts(node, out: set[str] | None = None) -> set[str]:
    out = set() if out is None else out
    if isinstance(node, dict):
        for key, value in node.items():
            if key in TREE_KEYS and isinstance(value, str) and value.strip():
                out.add(_norm(value))
                out.update(_norm(line) for line in value.splitlines() if line.strip())  # "Title\nDescription" labels
            elif isinstance(value, (dict, list)):
                tree_texts(value, out)
    elif isinstance(node, list):
        for item in node:
            tree_texts(item, out)
    return out


def tree_platform(data: dict, name: str) -> str | None:
    """The platform the tree was captured on: its own field, else the file name, else the node vocabulary."""
    if data.get("platform") in evidence_names.PLATFORMS:
        return data["platform"]
    named = evidence_names.platform_of(name)
    if named:
        return named
    types = [n.get("type") for n in _nodes(data) if isinstance(n.get("type"), str)]
    if types:  # agent-device: Android nodes carry class names, iOS nodes XCUIElement types
        return "android" if any(t.startswith("android.") for t in types) else "ios"
    text = json.dumps(data.get("tree", data))[:200000]
    ios, android = any(m in text for m in IOS_MARKERS), any(m in text for m in ANDROID_MARKERS)
    return "ios" if ios and not android else "android" if android and not ios else None


def _nodes(data: dict) -> list[dict]:
    tree = data.get("tree", data)
    nodes = ((tree.get("data") or {}).get("nodes") if isinstance(tree, dict) else None) or \
        (tree.get("nodes") if isinstance(tree, dict) else None) or []
    return [n for n in nodes if isinstance(n, dict)]


def digest(data: dict, expected: str, limit: int = 30) -> list[str]:
    """Compact lines of the tree for the Verifier: labelled nodes with their state, nodes named by the expected result
    first, so it judges states from text instead of the image (brief section 8)."""
    norm_expected = _norm(expected or "")
    lines, named = [], []
    for node in _nodes(data):
        label = next((node.get(k) for k in ("label", "text", "value", "contentDescription", "identifier") if
                      isinstance(node.get(k), str) and node.get(k).strip()), None)
        if not label:
            continue
        state = [f"{k}={node[k]}" for k in ("checked", "selected", "value", "enabled") if k in node and node[k] not in ("", None)
                 and not (k == "value" and node[k] == label) and not (k == "enabled" and node[k] is True)]
        line = f"{node.get('type', '?')} '{label.strip()[:80]}'" + (f" [{', '.join(state)}]" if state else "")
        (named if _norm(label) in norm_expected and len(label.strip()) >= 3 else lines).append(line)
    return (named + lines)[:limit]


def _window(scenario: dict):
    timing = scenario.get("timing") or {}
    if not timing.get("start") or not timing.get("end"):
        return None
    return parse_iso(timing["start"]) - TOLERANCE, parse_iso(timing["end"]) + TOLERANCE


def ledger_hashes(root: Path, run_id: str, case_id: str) -> dict[str, str]:
    """sha256 prefixes of earlier runs' evidence and other cases' evidence (rows written since build step 5)."""
    from scripts import execution_ledger
    hashes = {}
    for row in execution_ledger.read(root):
        if row["run_id"] == run_id and row["case_id"] == case_id:
            continue
        for digest in row.get("evidence_hashes") or []:
            hashes.setdefault(digest, f"{row['case_id']} in run {row['run_id']}")
    return hashes


def run_hashes(run_dir: Path, results: dict, skip: tuple[str, str]) -> dict[str, tuple[str, str]]:
    """sha256 prefix -> (path, owner) of the media evidence of every other scenario row in this run. The same path named
    by two rows is not a copy (old runs named files without the platform); a different file with the same content is."""
    hashes, seen = {}, {}
    for other in results["scenarios"]:
        if (other["id"], other["platform"]) == skip:
            continue
        for rel in other.get("evidence") or []:
            path = Path(run_dir) / rel
            if rel.startswith(MEDIA_DIRS) and path.is_file():
                digest = seen.get(rel) or sha(path)
                seen[rel] = digest
                hashes.setdefault(digest, (rel, f"{other['id']} on {other['platform']}"))
    return hashes


def shared_paths(run_dir: Path, results: dict, scenario: dict) -> dict[str, str]:
    """Evidence paths this row shares with the same case on another platform (a file without the platform in its name),
    except a file last written inside this row's case window, which is this row's own capture."""
    mine = set(scenario.get("evidence") or [])
    window = _window(scenario)
    out = {}
    for other in results["scenarios"]:
        if other["id"] == scenario["id"] and other["platform"] != scenario["platform"]:
            for rel in mine & set(other.get("evidence") or []):
                path = Path(run_dir) / rel
                if not rel.startswith(MEDIA_DIRS):
                    continue
                if window and path.is_file():
                    written = datetime.fromtimestamp(path.stat().st_mtime).astimezone()
                    if window[0] <= written <= window[1] + timedelta(minutes=2):
                        continue
                out[rel] = other["platform"]
    return out


def _junit_ok(path: Path, window) -> list[str]:
    problems = []
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError) as exc:
        return [f"{path.name}: JUnit report unreadable ({exc})"]
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    tests = sum(int(s.get("tests") or 0) for s in suites)
    bad = sum(int(s.get("failures") or 0) + int(s.get("errors") or 0) for s in suites)
    skipped = sum(int(s.get("skipped") or 0) for s in suites) + len(list(root.iter("skipped")))
    if tests == 0:
        problems.append(f"{path.name}: the JUnit report has no test")
    if bad or list(root.iter("failure")) or list(root.iter("error")):
        problems.append(f"{path.name}: the JUnit report has failures")
    if skipped:
        problems.append(f"{path.name}: the JUnit report has skipped tests")
    stamps = [s.get("timestamp") for s in suites if s.get("timestamp")]
    if window and stamps:
        try:  # Maestro writes local time without an offset
            moment = datetime.fromisoformat(stamps[0].replace("Z", "+00:00"))
            moment = moment if moment.tzinfo else moment.astimezone()
            if not window[0] - timedelta(minutes=2) <= moment <= window[1]:
                problems.append(f"{path.name}: the JUnit report is from {stamps[0]}, outside the case window")
        except ValueError:
            pass
    return problems


def _mock_proof(run_dir: Path, scenario: dict) -> bool:
    """Gate 6: a Proxyman export in the evidence that names a qa- rule."""
    for rel in scenario.get("evidence") or []:
        path = Path(run_dir) / rel
        if rel.startswith("proxy/") and path.is_file() and re.search(r"\bqa-[A-Za-z0-9_-]+", path.read_text(errors="replace")):
            return True
    return False


def check_scenario(run_dir: Path, scenario: dict, case: dict, run_id: str, other_hashes: dict,
                   shared: dict[str, str] | None = None) -> dict:
    run_dir = Path(run_dir)
    shared = shared or {}
    status, by, platform = scenario.get("status"), scenario.get("executed_by"), scenario["platform"]
    out = {"id": scenario["id"], "platform": platform, "status": status, "executed_by": by, "result": "not_applicable",
           "problems": [], "notes": [], "hashes": []}
    evidence = list(scenario.get("evidence") or [])
    window = _window(scenario)
    missing = [e for e in evidence if not (run_dir / e).exists()]
    if status == "FAIL":
        if by in {"agent"} | RUNNERS and not evidence_names.summary_path(run_dir, scenario["id"], platform).is_file():
            out["problems"].append(f"no collector summary for {scenario['id']} on {platform} "
                                   "(gate 9: a FAIL from execution has collector-summary.json)")
        if missing:
            out["problems"].append("evidence files missing: " + ", ".join(missing[:5]))
        out["result"] = "fail" if out["problems"] else "ok"
        return out
    if status != "PASS":
        return out
    problems, notes = out["problems"], out["notes"]
    if missing:
        problems.append("evidence files missing: " + ", ".join(missing[:5]))
    files = [run_dir / e for e in evidence if (run_dir / e).is_file()]
    for path in files:
        rel = path.relative_to(run_dir).as_posix()
        if not rel.startswith(MEDIA_DIRS):
            continue
        digest = sha(path)
        out["hashes"].append(digest)
        owner = other_hashes.get(digest)
        if owner and owner[0] != rel:
            problems.append(f"{rel} is a copy of the evidence of {owner[1]} ({owner[0]})")
        named = evidence_names.platform_of(path.name)
        if named and named != platform:
            problems.append(f"{rel} is evidence of {named}, not {platform}")
    if by == "agent":
        _check_agent(run_dir, scenario, case, files, window, shared, problems, notes, out)
    elif by in RUNNERS:
        reports = [p for p in files if p.suffix == ".xml" and p.relative_to(run_dir).as_posix().startswith("junit/")
                   and evidence_names.platform_of(p.name) in (None, platform) and "-api-" not in p.name]
        if by == "api-framework":
            reports = [p for p in files if p.suffix == ".xml" and p.relative_to(run_dir).as_posix().startswith("junit/")]
        if not reports:
            problems.append("no JUnit report of the automation in the evidence (rule 12)")
        for path in reports:
            if run_id not in path.name:
                problems.append(f"{path.name} is not a report of this run (rule 12)")
            problems.extend(_junit_ok(path, window))
        out["result"] = "fail" if problems else "ok"
    else:  # the tester
        device = [p for p in files if p.relative_to(run_dir).as_posix().startswith(("screenshots/", "recordings/"))]
        own = [p for p in device if p.relative_to(run_dir).as_posix() not in shared]
        for rel, other in shared.items():
            notes.append(f"{rel} is also named by the {other} row and may hold that platform's capture")
        if not own:
            problems.append("the tester's PASS has no screenshot or recording of this platform (rule 2)")
        out["result"] = "fail" if problems else "ok"
    if scenario.get("assertion_scope") == "ui+state" and (scenario.get("state_check") or {}).get("status") != "PASS":
        notes.append("ui+state without a passed state check: the PASS covers the UI only (rule 59)")
    return out


def _check_agent(run_dir: Path, scenario: dict, case: dict, files: list[Path], window, shared: dict[str, str],
                 problems: list[str], notes: list[str], out: dict) -> None:
    platform = scenario["platform"]
    trees = [p for p in files if p.relative_to(run_dir).as_posix().startswith("a11y/") and p.suffix == ".json"]
    shots = [p for p in files if p.relative_to(run_dir).as_posix().startswith("screenshots/")]
    if not trees:
        problems.append("no accessibility tree in the evidence (gate 27)")
    texts, valid_stems = set(), set()
    for path in trees:
        try:
            data = read_json(path)
        except HarnessError as exc:
            problems.append(f"{path.name}: unreadable tree ({exc})")
            continue
        tree_problems = []
        if data.get("case_id") not in (None, scenario["id"]):
            tree_problems.append(f"{path.name} belongs to {data.get('case_id')}")
        found = tree_platform(data, path.name)
        if found and found != platform:
            tree_problems.append(f"{path.name} was captured on {found}, not {platform}")
        captured = data.get("captured_at")
        if not captured:
            tree_problems.append(f"{path.name} has no capture time")
        elif window and not window[0] <= parse_iso(captured) <= window[1]:
            tree_problems.append(f"{path.name} was captured at {captured}, outside the case window "
                                 f"{scenario['timing']['start']} - {scenario['timing']['end']}")
        if data.get("build") and scenario.get("build") and data["build"] != scenario["build"]:
            tree_problems.append(f"{path.name} comes from build {data['build']}, the result is on {scenario['build']}")
        if not found and not tree_problems:
            notes.append(f"{path.name}: the platform could not be told from the tree")
        if tree_problems:
            problems.extend(tree_problems)
        else:
            valid_stems.add(path.stem)
            texts |= tree_texts(data.get("tree", data))
            out.setdefault("digest", {})[path.relative_to(run_dir).as_posix()] = digest(data, case.get("expected") or "")
    if trees and not valid_stems:
        problems.append("no accessibility tree of this case window and platform (gate 27)")
    # a screenshot counts when it pairs with a valid tree or only this row names it
    own_shots = [p for p in shots if p.stem in valid_stems or p.relative_to(run_dir).as_posix() not in shared]
    if not shots:
        problems.append("no screenshot in the evidence (gate 27)")
    elif not own_shots:
        problems.append("every screenshot is shared with the other platform's row and none pairs with a valid tree")
    if not window:
        problems.append("the result has no start and end time, so the capture time cannot be checked")
    wanted = assertion_texts(case)
    if valid_stems:
        present = [t for t in wanted if _in_tree(t, texts)]
        absent = [t for t in wanted if t not in present]
        if wanted and not present:
            problems.append("no text the expected result asserts is in the tree: " + "; ".join(wanted[:4]))
        elif absent:
            notes.append("asserted texts not in the tree (the Verifier judges them): " + "; ".join(absent[:6]))
        if not wanted:  # no quotes: texts of the tree that the expected result names
            expected = _norm(case.get("expected") or "")
            named = sorted({t for t in texts if len(t) >= 4 and re.search(rf"(?<!\w){re.escape(t)}(?!\w)", expected)})
            if named:
                wanted = named
                notes.append("tree texts the expected result names: " + "; ".join(named[:6]))
            else:
                notes.append("the tree holds no text the expected result names: the Verifier views the screenshot (gate 7)")
    if scenario.get("data_mode") in {"Mocked FE", "Mixed"} and not _mock_proof(run_dir, scenario):
        problems.append("Mocked FE without a flow handled by a qa- rule in the evidence (gate 6)")
    out["result"] = "fail" if problems else ("ok" if wanted else "undecided")


def check_run(run_dir: Path, root: Path = ROOT, only: set[tuple[str, str]] | None = None, write: bool = True) -> dict:
    run_dir = Path(run_dir)
    results = read_json(run_dir / "run-results.json")
    plan = read_json(run_dir / "plan.json")
    cases = {c["id"]: c for c in plan["cases"]}
    run_id = results["run_id"]
    rows = []
    for scenario in results["scenarios"]:
        key = (scenario["id"], scenario["platform"])
        if only is not None and key not in only:
            continue
        if scenario.get("imported_from"):
            rows.append({"id": key[0], "platform": key[1], "status": scenario.get("status"), "result": "not_applicable",
                         "problems": [], "notes": [f"imported from run {scenario['imported_from']}"], "hashes": []})
            continue
        others = run_hashes(run_dir, results, key)
        others.update({h: ("", o) for h, o in ledger_hashes(root, run_id, key[0]).items() if h not in others})
        rows.append(check_scenario(run_dir, scenario, cases.get(key[0], {}), run_id, others, shared_paths(run_dir, results, scenario)))
    summary = {r: sum(1 for x in rows if x["result"] == r) for r in ("ok", "fail", "undecided", "not_applicable")}
    report = {"schema_version": 1, "run_id": run_id, "checked_at": iso(), "summary": summary, "scenarios": rows}
    if write and only is None:
        write_json_atomic(run_dir / OUTPUT, report)
    return report


def render(report: dict) -> str:
    s = report["summary"]
    lines = [f"Evidence check {report['run_id']}: ok {s['ok']}, fail {s['fail']}, undecided {s['undecided']}, "
             f"not applicable {s['not_applicable']}"]
    for row in report["scenarios"]:
        if row["result"] in {"fail", "undecided"}:
            lines.append(f"- {row['id']} {row['platform']} {row['status']}: {row['result']}"
                         + (": " + "; ".join(row["problems"][:3]) if row["problems"] else ""))
    return "\n".join(lines)
