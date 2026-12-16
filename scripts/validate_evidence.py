"""Pass evidence checked by a script before the Verifier (brief section 8, gate 27; rule 2).

For every PASS the script decides what it can without a model and leaves the rest to the Verifier:

- agent execution: an accessibility tree of the case (`a11y/…json`) captured inside the case window on the scenario's
  platform (and build, when the tree names one), a screenshot next to it, no file that is a copy of another case's or an
  earlier run's evidence (sha256 against the run and the ledger), the tree holds at least one text or identifier the
  case's expected result quotes, and no valid tree holds a text the expected result says is absent; Mocked FE needs a
  flow handled by a `qa-` rule (gate 6);
- automation (Maestro, Playwright, API framework): a passing JUnit report of this run on the platform (rule 12);
- the tester: at least one device evidence file of the case on the platform (brief section 8).

Negative assertions: a quoted text is absent, not shown, when its clause says so (sentences split at . ! ? ; and
clauses at commas, and, but, while, whereas, though; a comma or `and` between two quoted texts is a list, not a new
clause). Cues before the text: no, without, neither, nor, none of, instead of, rather than, `not` or `never` right
before it, `not`/`never`/`no longer` + show, display, contain, include, list, render or have ("The list does not show
'B'"). Cues after it: `not`/`never`/`no longer` + appear, shown, visible, displayed, present, listed, rendered, seen,
there or on screen ("'B' is no longer shown", "'B' does not appear"), disappears, vanishes, goes away, is gone, is
hidden, absent. So "No dialog titled 'A' with 'B' appears" makes both absent and "'A' shows, but 'B' is hidden" only
'B'. A text the expected result both asserts and denies (steps) stays asserted. The case's `assert_texts` (shown) and
`assert_absent_texts` (absent) win over the wording. A text that should be absent and is in any valid tree (as whole
words) refuses the PASS; absence alone proves nothing, so a case with only negative texts is `undecided` unless the
tree holds a text its positive clauses name. The row's notes list the texts treated as absent.

Results: `ok`, `fail` (the PASS is refused: INCONCLUSIVE/no_evidence), `undecided` (the expected result asserts nothing
visible the script can confirm, so the Verifier judges the screenshot; gate 7) or `not_applicable` (not a PASS). A FAIL
from execution is checked for its collector summary (gate 9). The result is written to `evidence-check.json` in the run
folder for the Verifier's order; `qa.py state` runs the same check again when a Verifier proposal merges, so a PASS the
script refuses can never become final.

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
# An apostrophe inside a word (doesn't, user's, 'Don't allow') neither opens nor closes a single-quoted text.
QUOTED = re.compile(r"(?<!\w)'((?:[^'\n]|(?<=\w)'(?=\w)){2,120})'(?!\w)|\"([^\"\n]{2,120})\"|"
                    r"‘((?:[^’\n]|(?<=\w)’(?=\w)){2,120})’(?!\w)|“([^”\n]{2,120})”")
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


def _in_tree(text: str, texts: set[str], whole: bool = False) -> bool:
    """The literal text first; a text with a count placeholder also matches the same text with any number in its place.
    `whole`: only as whole words (an absent 'Error' is not found in "No errors")."""
    norm = _norm(text)
    if whole:
        bounded = re.compile(rf"(?<!\w){re.escape(norm)}(?!\w)")
        if any(bounded.search(node) for node in texts):
            return True
    elif any(norm in node for node in texts):
        return True
    pattern = _placeholder_pattern(text)
    if pattern and whole:
        pattern = re.compile(rf"(?<!\w)(?:{pattern.pattern})(?!\w)")
    return bool(pattern) and any(pattern.search(node) for node in texts)


# Negative assertions (module docstring). Quoted texts are replaced by a token first, so their words are never cues.
TOKEN = re.compile(r"\x00(\d+)\x00")
SENTENCE_END = re.compile(r"(?<=[.!?;])\s+")
CLAUSE_SEP = re.compile(r",\s*(?:(and|but|while|whereas|although|though)\s+)?|\s+(and|but|while|whereas|although|though)\s+",
                        re.I)
CONTRACTION = re.compile(r"n[’']t\b|(?<=\bcan)not\b", re.I)  # doesn't, isn't, cannot: "not" for the cues
PRESENCE = r"(?:be\s+)?(?:appear(?:s|ed|ing)?|shown|visible|displayed|present|listed|rendered|seen|there|on\s+screen)\b"
VERBS = r"(?:show|shows|display|displays|contain|contains|include|includes|list|lists|render|renders|have|has)\b"
# the texts after the cue in its clause are absent
CUE_BEFORE = re.compile(r"\bno\b(?!\s+longer)|\b(?:without|neither|nor|none\s+of|instead\s+of|rather\s+than)\b|"
                        r"\b(?:not|never)\s*(?=\x00)", re.I)
# the texts before the cue in its clause are absent
CUE_AFTER = re.compile(rf"\b(?:not|never|no\s+longer)\s+{PRESENCE}|\bdisappear(?:s|ed|ing)?\b|\bvanish(?:es|ed|ing)?\b|"
                       r"\bgo(?:es)?\s+away\b|\b(?:is|are|was|were|be|been|stays?|remains?|becomes?|gets?)\s+(?:gone|hidden)\b|"
                       r"\babsent\b", re.I)
# a negated transitive verb: its object (the texts after it) is absent, else its subject (the texts before it)
CUE_VERB = re.compile(rf"\b(?:not|never|no\s+longer)\s+{VERBS}", re.I)


def _clauses(marked: str) -> list[tuple[int, int]]:
    """Spans of the clauses of a text whose quotes are tokens; a comma or `and` between two tokens joins a list."""
    cuts = sorted([(m.start(), m.end(), False) for m in SENTENCE_END.finditer(marked)]
                  + [(m.start(), m.end(), (m.group(1) or m.group(2) or "and").lower() == "and")
                     for m in CLAUSE_SEP.finditer(marked)])
    spans, start = [], 0
    for begin, end, joins in cuts:
        if begin < start or (joins and marked[:begin].endswith("\x00") and marked[end:].startswith("\x00")):
            continue
        spans.append((start, begin))
        start = end
    return spans + [(start, len(marked))]


def polarity(expected: str) -> tuple[list[tuple[str, bool]], str]:
    """The quoted texts of the expected result in order, each with True when its clause says it is absent, and the
    expected result without its negative clauses (where the tree texts it names are looked for)."""
    quoted = []

    def hold(match):
        quoted.append(next(g for g in match.groups() if g))
        return f"\x00{len(quoted) - 1}\x00"
    marked = QUOTED.sub(hold, expected or "")
    negative, positive, last = set(), [], 0
    for start, end in _clauses(marked):
        positive.append(marked[last:start])  # the separator: a tree text may span "Save and continue"
        last = end
        clause = CONTRACTION.sub(" not", marked[start:end])
        tokens = [(m.start(), int(m.group(1))) for m in TOKEN.finditer(clause)]
        cued = False
        for cue in CUE_BEFORE.finditer(clause):
            cued = True
            negative |= {i for at, i in tokens if at > cue.start()}
        for cue in CUE_AFTER.finditer(clause):
            cued = True
            negative |= {i for at, i in tokens if at < cue.start()}
        for cue in CUE_VERB.finditer(clause):
            cued = True
            negative |= {i for at, i in tokens if at > cue.start()} or {i for at, i in tokens if at < cue.start()}
        positive.append(" | " if cued else marked[start:end])
    prose = TOKEN.sub(lambda m: quoted[int(m.group(1))], "".join(positive))
    return [(text, i in negative) for i, text in enumerate(quoted)], prose


def classify_texts(case: dict) -> tuple[list[str], list[str]]:
    """(texts the tree must hold, texts it must not hold): the case's `assert_texts` and `assert_absent_texts` first, then
    the quoted texts of the expected result by their wording; a listed text keeps its list."""
    def listed(key):
        return [t for t in case.get(key) or [] if isinstance(t, str) and t.strip()]
    shown = listed("assert_texts")
    hidden = [t for t in listed("assert_absent_texts") if _norm(t) not in {_norm(s) for s in shown}]
    explicit = {_norm(t) for t in shown + hidden}
    quoted, _ = polarity(case.get("expected") or "")
    asserted = {_norm(t) for t, negative in quoted if not negative}
    for text, negative in quoted:
        if not text.strip() or _norm(text) in explicit:
            continue
        target = hidden if negative and _norm(text) not in asserted else shown
        if text not in target:
            target.append(text)
    return shown, hidden


def assertion_texts(case: dict) -> list[str]:
    """Texts the expected result asserts are shown (visible texts and identifiers); case `assert_texts` first."""
    return classify_texts(case)[0]


def absent_texts(case: dict) -> list[str]:
    """Texts the expected result says are absent; case `assert_absent_texts` first."""
    return classify_texts(case)[1]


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


def _flaky_run(run_dir: Path, junit: Path) -> bool:
    """maestro_run writes result.json next to the debug output of the report's run; flaky or quarantined is no evidence."""
    for result in Path(run_dir).glob("artifacts/*/*/maestro-*/result.json"):
        try:
            data = read_json(result)
        except HarnessError:
            continue
        if data.get("junit") == junit.relative_to(run_dir).as_posix():
            return bool(data.get("flaky") or data.get("quarantine"))
    return False


MOCK_PROOF_KINDS = {"map", "patch", "status", "once"}


def _mock_proof(run_dir: Path, scenario: dict) -> bool:
    """Gate 6 (build step 8): a rule proof in the evidence (`python3 qa.py proxy rule proof`) of a mock for this case and
    platform, with flows the qa- rule handled and its effect seen (the status it answers, or the script's mark and the
    new value read back from the recorded body). A network condition proves no mocked data (its data mode is Live), and
    a file that only names a rule is no proof."""
    for rel in scenario.get("evidence") or []:
        path = Path(run_dir) / rel
        if not (rel.startswith("proxy/") and rel.endswith("-rule-proof.json") and path.is_file()):
            continue
        try:
            proof = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        mode = proof.get("data_mode") or ("Mocked FE" if proof.get("kind") in MOCK_PROOF_KINDS else "Live")
        if (mode == "Mocked FE" and str(proof.get("rule", "")).startswith("qa-") and proof.get("case") == scenario["id"]
                and proof.get("platform") == scenario["platform"] and proof.get("flows") and proof.get("effect_seen")):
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
            if path.stem.endswith("-rerun") or _flaky_run(run_dir, path):
                problems.append(f"{path.name}: the automation passed only on the immediate re-run or is in quarantine, so "
                                "its result is not evidence (rule 50); the agent runs the case")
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
    texts, valid_stems, by_tree = set(), set(), {}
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
            by_tree[path.relative_to(run_dir).as_posix()] = tree_texts(data.get("tree", data))
            texts |= by_tree[path.relative_to(run_dir).as_posix()]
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
    wanted, unwanted = classify_texts(case)
    if valid_stems:
        present = [t for t in wanted if _in_tree(t, texts)]
        absent = [t for t in wanted if t not in present]
        if absent:  # a message shown only briefly: OCR of the case recording's frames (frames.py, build step 6)
            seen = _frame_texts(run_dir, files, window, notes)
            briefly = [t for t in absent if _in_tree(t, set(seen))]
            if briefly:
                present += briefly
                absent = [t for t in absent if t not in briefly]
                notes.append("shown briefly, read by OCR in recording frames: " + "; ".join(
                    f"{t} (at {min(s for x, s in seen.items() if _in_tree(t, {x})):.1f} s)" for t in briefly[:4]))
        if wanted and not present:
            problems.append("no text the expected result asserts is in the tree: " + "; ".join(wanted[:4]))
        elif absent:
            notes.append("asserted texts not in the tree (the Verifier judges them): " + "; ".join(absent[:6]))
        listed = {_norm(t) for t in case.get("assert_absent_texts") or [] if isinstance(t, str)}
        for text in unwanted:  # a negative assertion: found in any valid tree refuses the PASS
            shown_in = [rel for rel, found in by_tree.items() if _in_tree(text, found, whole=True)]
            if shown_in:
                problems.append(f"'{text}' is in the tree {shown_in[0]}, but the expected result says it is absent"
                                + ("" if _norm(text) in listed else " (read from its wording; assert_texts of the case "
                                                                      "overrides)"))
        if unwanted:
            notes.append("texts treated as absent (negative assertion; their absence alone proves nothing): "
                         + "; ".join(unwanted[:6]))
        if not wanted:  # no positive quote: tree texts that the positive clauses of the expected result name
            expected = _norm(polarity(case.get("expected") or "")[1])
            named = sorted({t for t in texts if len(t) >= 4 and re.search(rf"(?<!\w){re.escape(t)}(?!\w)", expected)})
            if named:
                wanted = named
                notes.append("tree texts the expected result names: " + "; ".join(named[:6]))
            else:
                notes.append("the tree holds no text the expected result names: the Verifier views the screenshot (gate 7)")
    if scenario.get("data_mode") in {"Mocked FE", "Mixed"} and not _mock_proof(run_dir, scenario):
        problems.append("Mocked FE without a rule proof of this case and platform whose effect was seen (gate 6: python3 "
                        "qa.py proxy rule proof, skill qa-mocks)")
    out["result"] = "fail" if problems else ("ok" if wanted else "undecided")


def _frame_texts(run_dir: Path, files: list[Path], window, notes: list[str]) -> dict[str, float]:
    """Texts of the frames-ocr.json files the result lists, from recordings finished inside the case window."""
    from scripts import frames
    seen: dict[str, float] = {}
    for path in files:
        if path.name != "frames-ocr.json":
            continue
        try:
            data = read_json(path)
        except HarnessError:
            notes.append(f"{path.relative_to(run_dir).as_posix()}: unreadable")
            continue
        finished = data.get("recording_finished_at")
        if window and finished and not window[0] <= parse_iso(finished) <= window[1]:
            notes.append(f"{path.relative_to(run_dir).as_posix()}: the recording ended outside the case window")
            continue
        for text, offset in frames.texts_in(data).items():
            seen.setdefault(text, offset)
    return seen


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
