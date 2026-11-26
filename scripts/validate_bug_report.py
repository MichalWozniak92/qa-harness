"""Validate a defect draft before the tester reproduces it and copies it to Jira (rules 18, 37 and 58).

The draft is `defect-handoff/bug-draft.md` in the run folder. Headings in this order; optional ones may be
left out, nothing else is allowed (rule 20, fixed format):

    # <screen or feature>: <symptom> after|when|on <action or condition>
    ## Preconditions          optional: account type and full identifier, data state, flags; no passwords
    ## Environment            build from build-provenance.json, device, OS, backend environment
    ## Steps to reproduce     numbered, one action per step, data written out
    ## Expected result        with a source (registry ID, spec section or Figma frame, never file:line)
                              and "Classification: Requirement" or "Classification: Extended"
    ## Actual result          what happens and how often: "always" or "X of Y attempts"; "Mocked FE" when a mock was used
    ## User impact            who, what is blocked, workaround; a number without a source is marked ASSUMPTION
    ## Logs                   optional: sanitized excerpt with the cited line
    ## Attachments            at least one evidence file, path relative to the run folder
    ## Priority               optional proposal; the tester decides
    ## Related                optional: possible duplicates (qa.py stats possible_duplicates)

Further checks: the title is specific (no "not working", "broken", "issue"); every error code and HTTP status
has an evidence reference (`logs/app.log:120` or an attachment name) on its line or appears in Logs with one
(rule 18); referenced evidence exists in the run folder; no code references outside Logs (hypotheses about
code go to dev-notes.md); nothing that scripts/sanitize.py would redact (secrets, personal data).

Usage: python3 scripts/validate_bug_report.py --file <run>/defect-handoff/bug-draft.md [--run <run dir>] [--json]
       python3 qa.py validate bug <run>/defect-handoff/bug-draft.md [--run <run dir>]
Exit codes: 0 valid, 1 errors found, 2 the file cannot be read.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path, PurePosixPath

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import sanitize  # noqa: E402
from scripts.common import ROOT, HarnessError  # noqa: E402

SECTIONS = [("Preconditions", False), ("Environment", True), ("Steps to reproduce", True), ("Expected result", True),
            ("Actual result", True), ("User impact", True), ("Logs", False), ("Attachments", True), ("Priority", False),
            ("Related", False)]
ORDER = {name.lower(): index for index, (name, _) in enumerate(SECTIONS)}
RESERVED_DOMAINS = ("example.com", "example.net", "example.org")  # synthetic accounts (scripts/test_data.py)
MAX_TITLE = 255  # Jira summary limit

TITLE = re.compile(r"^(?P<feature>[^:]{2,}):\s+(?P<symptom>\S.*?)\s+(?:after|when|on)\s+(?P<condition>\S.*)$", re.I)
VAGUE = re.compile(r"\b(not working|doesn['’]?t work|does not work|broken|issues?)\b", re.I)
STEP = re.compile(r"^(\d+)\.\s+\S")
MULTI_ACTION = re.compile(
    r"\b(?:and then|then|afterwards)\b|;|->|→|\band (?:tap|click|open|enter|type|select|swipe|scroll|go|press|wait|"
    r"close|submit|log in|sign in|choose|add|remove|confirm)\b", re.I)
REQ_ID = re.compile(r"\b(?:[A-Z][A-Z0-9_]*-[1-9][0-9]*-AC[1-9][0-9]*|[A-Z0-9][A-Z0-9_-]*-R[1-9][0-9]*)\b")
SPEC = re.compile(r"docs/source/[\w./-]+\.md|\b(?:specification|spec)\s+(?:section|§)\s*\S+|§\s*\d", re.I)
FIGMA = re.compile(r"figma\.com/|\bFigma frame\b", re.I)
HEURISTIC = re.compile(r"^\s*(?:[-*]\s*)?(?:\*\*)?Heuristic(?:\*\*)?\s*:(?:\*\*)?\s*\S", re.I | re.M)
CLASSIFICATION = re.compile(r"\bClassification(?:\*\*)?\s*:\s*(?:\*\*)?\s*(Requirement|Extended)\b", re.I)
FILE_LINE = re.compile(r"[\w/.-]*[A-Za-z0-9_]\.[A-Za-z0-9]+:\d+")
CODE_REF = re.compile(r"(?<![\w/.-])[\w./-]+\.(?:dart|kt|kts|java|swift|m|mm|ts|tsx|js|jsx|py|rb|go|rs|cs|c|cpp|h|gradle|plist)"
                      r":\d+(?:@[0-9a-f]{7,40})?")
FREQUENCY = re.compile(r"\balways\b|\b(\d+)\s+(?:of|out of)\s+(\d+)\s+attempts?\b", re.I)
MOCK_HINT = re.compile(r"\bmock(?:ed|s)?\b|payloads/mocked/|\bProxyman rule\b", re.I)
NUMBER_CLAIM = re.compile(r"\d+(?:[.,]\d+)?\s*%|\b\d[\d,.]*\s*(?:k|thousand|million)?\s+(?:users|customers|people|orders|"
                          r"sessions|transactions|accounts|installs|requests)\b", re.I)
REASON = (r"(?:Bad Request|Unauthorized|Forbidden|Not Found|Method Not Allowed|Conflict|Gone|Unprocessable Entity|"
          r"Too Many Requests|Internal Server Error|Bad Gateway|Service Unavailable|Gateway Timeout)")
CODES = [
    re.compile(r"\bHTTP(?:/\d(?:\.\d)?)?\s*[1-5]\d{2}\b", re.I),
    re.compile(r"\bstatus(?:\s+code)?\s*[:=]?\s*[1-5]\d{2}\b", re.I),
    re.compile(rf"\b[45]\d{{2}}\s+{REASON}\b", re.I),
    re.compile(r"\berror\s+code\s*[:=]?\s*[`'\"]?[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*", re.I),
    re.compile(r"\b[A-Z]{2,}(?:_[A-Z0-9]+)+\b"),
]
EVIDENCE = re.compile(r"(?<![\w/.-])([\w./-]+\.(?:log|txt|json|har|png|jpe?g|gif|webp|mp4|mov|xml|zip|trace|ips|crash|"
                      r"tsv|csv))(?::(\d+))?(?![\w-])", re.I)
URL = re.compile(r"https?://\S+")
ITEM = re.compile(r"^\s*(?:[-*]|\d+\.)\s+(.*)$")


def _sections(text: str) -> tuple[str | None, list[dict], list[str]]:
    """Title, sections [{name, start, lines: [(number, text)]}] and structural errors."""
    errors, sections, title = [], [], None
    lines = text.splitlines()
    index = 0
    while index < len(lines) and not lines[index].strip():
        index += 1
    if index < len(lines) and re.match(r"^#\s+\S", lines[index]):
        title = lines[index][1:].strip()
        index += 1
    else:
        errors.append("the draft must start with '# <title>'")
    for number, line in enumerate(lines[index:], index + 1):
        heading = re.match(r"^(#{1,2})\s+(.*?)\s*$", line)
        if heading and heading.group(1) == "#":
            errors.append(f"line {number}: a second '# ' title; sections use '## '")
        elif heading:
            sections.append({"name": heading.group(2), "start": number, "lines": []})
        elif sections:
            sections[-1]["lines"].append((number, line))
        elif line.strip():
            errors.append(f"line {number}: text between the title and the first section")
    return title, sections, errors


def _body(section: dict | None) -> str:
    return "\n".join(text for _, text in section["lines"]).strip() if section else ""


def _check_order(sections: list[dict]) -> tuple[dict[str, dict], list[str]]:
    errors, found, last = [], {}, -1
    for section in sections:
        key = section["name"].lower()
        if key not in ORDER:
            errors.append(f"line {section['start']}: unknown section '## {section['name']}' "
                          f"(allowed: {', '.join(name for name, _ in SECTIONS)})")
            continue
        if key in found:
            errors.append(f"line {section['start']}: section '## {section['name']}' appears twice")
            continue
        if ORDER[key] < last:
            errors.append(f"line {section['start']}: section '## {section['name']}' is out of order")
        last = max(last, ORDER[key])
        found[key] = section
    for name, required in SECTIONS:
        if required and name.lower() not in found:
            errors.append(f"missing section '## {name}'")
        elif required and not _body(found[name.lower()]):
            errors.append(f"section '## {name}' is empty")
    return found, errors


def _check_title(title: str | None) -> list[str]:
    if not title:
        return []
    errors = []
    if len(title) > MAX_TITLE:
        errors.append(f"title is longer than {MAX_TITLE} characters")
    if not TITLE.match(title):
        errors.append("title must read '<screen or feature>: <symptom> after|when|on <action or condition>'")
    vague = VAGUE.search(title)
    if vague:
        errors.append(f"title is vague ('{vague.group(1)}'): name the concrete symptom")
    return errors


def _check_steps(section: dict | None) -> list[str]:
    if not section:
        return []
    errors, expected = [], 1
    for number, line in section["lines"]:
        if not line.strip():
            continue
        match = STEP.match(line.strip())
        if not match:
            errors.append(f"line {number}: every step is a numbered line '1. <one action>'")
            continue
        if int(match.group(1)) != expected:
            errors.append(f"line {number}: step number {match.group(1)}, expected {expected}")
        expected = int(match.group(1)) + 1
        if MULTI_ACTION.search(line):
            errors.append(f"line {number}: one action per step; split it into separate numbered steps")
    return errors


def _check_expected(section: dict | None) -> list[str]:
    body = _body(section)
    if not body:
        return []
    errors = []
    if FILE_LINE.search(body):
        errors.append("expected result cites code (file:line); its source is a registry requirement, a spec section or a "
                      "Figma frame, never code (rule 58)")
    classification = CLASSIFICATION.search(body)
    if not classification:
        errors.append("expected result needs 'Classification: Requirement' or 'Classification: Extended' (rule 3)")
    sourced = REQ_ID.search(body) or SPEC.search(body) or FIGMA.search(body)
    extended = classification and classification.group(1).lower() == "extended"
    if not sourced and not (extended and HEURISTIC.search(body)):
        errors.append("expected result needs a source: a requirement ID such as SHOP-12-AC1, a spec section "
                      "(docs/source/<file>.md, p. N) or a Figma frame; an Extended finding may name 'Heuristic: <name>'")
    return errors


def _check_actual(section: dict | None, text: str) -> list[str]:
    body = _body(section)
    if not body:
        return []
    errors = []
    frequency = FREQUENCY.search(body)
    if not frequency:
        errors.append("actual result must say how often: 'always' or 'X of Y attempts'")
    elif frequency.group(1):
        seen, tried = int(frequency.group(1)), int(frequency.group(2))
        if seen < 1 or tried < seen:
            errors.append(f"frequency '{frequency.group(0)}' is impossible or not a reproduction")
    if MOCK_HINT.search(text) and "mocked fe" not in body.lower():
        errors.append("the draft mentions a mock: mark the actual result 'Mocked FE' and say what the backend did not prove (rule 4)")
    return errors


def _check_impact(section: dict | None) -> list[str]:
    body = _body(section)
    if not body:
        return []
    errors = []
    if not re.search(r"\bworkaround\b", body, re.I):
        errors.append("user impact must say whether there is a workaround ('Workaround: none' is fine)")
    for number, line in section["lines"]:
        if NUMBER_CLAIM.search(line) and "ASSUMPTION" not in line and not re.search(r"\bsource\s*:", line, re.I):
            errors.append(f"line {number}: a number without a source; add 'Source: ...' or mark it ASSUMPTION (rule 19)")
    return errors


def _attachments(section: dict | None) -> list[tuple[int, str | None]]:
    items = []
    for number, line in section["lines"] if section else []:
        item = ITEM.match(line)
        if not item:
            continue
        ticked = re.search(r"`([^`]+)`", item.group(1))
        path = ticked.group(1).strip() if ticked else None
        if path is None:
            found = re.search(r"(?<![\w/.-])([\w./-]+\.\w+)", URL.sub("", item.group(1)))
            path = found.group(1) if found else None
        items.append((number, path))
    return items


def _inside(run_dir: Path, relative: str) -> Path | None:
    pure = PurePosixPath(relative)
    if pure.is_absolute() or ".." in pure.parts:
        return None
    return run_dir / relative


def _check_attachments(section: dict | None, run_dir: Path | None) -> tuple[set[str], list[str]]:
    if not section:
        return set(), []
    errors, names, existing = [], set(), 0
    items = _attachments(section)
    if not items:
        errors.append("attachments need at least one evidence file as a list item: '- screenshots/<file>.png'")
    for number, path in items:
        if not path:
            errors.append(f"line {number}: attachment without a file path")
            continue
        names.add(PurePosixPath(path).name)
        target = _inside(run_dir, path) if run_dir else None
        if run_dir and target is None:
            errors.append(f"line {number}: attachment {path} must be a path relative to the run folder")
        elif run_dir and not target.is_file():
            errors.append(f"line {number}: attachment {path} does not exist in the run folder")
        elif run_dir:
            existing += 1
    if run_dir is None:
        errors.append("attachments not checked: pass --run <run dir> (or keep the draft in <run>/defect-handoff/)")
    elif items and not existing and not errors:
        errors.append("attachments need at least one evidence file that exists")
    return names, errors


def _check_evidence_refs(found: dict[str, dict], run_dir: Path | None, attachment_names: set[str]) -> list[str]:
    """Referenced evidence exists (path relative to the run folder, line within the file) or is an attachment name."""
    if run_dir is None:
        return []
    errors = []
    for key, section in found.items():
        if key == "attachments":
            continue
        for number, line in section["lines"]:
            for match in EVIDENCE.finditer(URL.sub("", line)):
                path, line_no = match.group(1), match.group(2)
                if "/" not in path and path in attachment_names:
                    continue
                target = _inside(run_dir, path)
                if target is None or not target.is_file():
                    errors.append(f"line {number}: evidence {path} is neither in the run folder nor an attachment")
                    continue
                if line_no:
                    with target.open(encoding="utf-8", errors="replace") as handle:
                        count = sum(1 for _ in handle)
                    if not 1 <= int(line_no) <= count:
                        errors.append(f"line {number}: {path}:{line_no} is beyond the end of the file ({count} lines)")
    return errors


def _core(code: str) -> str:
    """The part of a code that a log excerpt repeats: the HTTP status number or the code token."""
    status = re.search(r"\b[1-5]\d{2}\b", code)
    return status.group(0) if status else re.findall(r"[A-Za-z0-9_.-]+", code)[-1]


def _check_codes(found: dict[str, dict]) -> list[str]:
    """Rule 18: an error code or HTTP status needs an evidence reference on its line or in Logs."""
    logs = found.get("logs")
    logs_text = _body(logs)
    logs_cited = bool(EVIDENCE.search(URL.sub("", logs_text)))
    errors = []
    for key, section in found.items():
        for number, line in section["lines"]:
            codes = list({_core(m.group(0)): m.group(0) for pattern in reversed(CODES) for m in pattern.finditer(line)}.values())
            if not codes:
                continue
            if key == "logs":
                if not logs_cited:
                    errors.append(f"line {number}: Logs quote '{codes[0]}' without a reference such as logs/app.log:120")
                continue
            if EVIDENCE.search(URL.sub("", line)):
                continue
            for code in codes:
                if not (logs_cited and re.search(rf"(?<![\w-]){re.escape(_core(code))}(?![\w-])", logs_text)):
                    errors.append(f"line {number}: '{code}' has no evidence reference on its line or in Logs (rule 18); "
                                  f"cite e.g. logs/app.log:120 or leave the code out")
    return errors


def _check_code_refs(found: dict[str, dict]) -> list[str]:
    errors = []
    for key, section in found.items():
        if key in ("logs", "expected result"):
            continue
        for number, line in section["lines"]:
            ref = CODE_REF.search(line)
            if ref:
                errors.append(f"line {number}: code reference {ref.group(0)} outside Logs; hypotheses about code go to "
                              f"dev-notes.md with a confidence 0-10, never into the draft")
    return errors


def _rules(root: Path) -> dict:
    try:
        from scripts import profile
        rules = sanitize.rules_from_profile(profile.load(root, require_project=False))
    except (HarnessError, OSError, ValueError):
        rules = {}
    rules["keep_email_domains"] = sorted(set(rules.get("keep_email_domains", [])) | set(RESERVED_DOMAINS))
    return rules


def _check_secrets(text: str, rules: dict) -> list[str]:
    report = sanitize.Report()
    if sanitize.sanitize(text, rules, report) != text:
        return [f"possible secret or personal data ({', '.join(sorted(report.counts))}): remove it; accounts are named by "
                f"their full identifier from the test account registry, commits by their short form"]
    return []


def validate_text(text: str, run_dir: Path | None = None, rules: dict | None = None) -> list[str]:
    """All errors of one draft; an empty list means it is ready for the tester to reproduce (rule 22)."""
    title, sections, errors = _sections(text)
    found, order_errors = _check_order(sections)
    errors += order_errors
    errors += _check_title(title)
    errors += _check_steps(found.get("steps to reproduce"))
    errors += _check_expected(found.get("expected result"))
    errors += _check_actual(found.get("actual result"), text)
    errors += _check_impact(found.get("user impact"))
    names, attachment_errors = _check_attachments(found.get("attachments"), run_dir)
    errors += attachment_errors
    errors += _check_evidence_refs(found, run_dir, names)
    errors += _check_codes(found)
    errors += _check_code_refs(found)
    errors += _check_secrets(text, rules if rules is not None else {"keep_email_domains": list(RESERVED_DOMAINS)})
    return errors


def default_run(path: Path) -> Path | None:
    path = Path(path).resolve()
    return path.parent.parent if path.parent.name == "defect-handoff" else None


def validate(path: Path, run_dir: Path | None = None, root: Path = ROOT) -> list[str]:
    path = Path(path)
    if not path.is_file():
        raise HarnessError(f"{path} does not exist")
    run = Path(run_dir).resolve() if run_dir else default_run(path)
    return validate_text(path.read_text(encoding="utf-8"), run, _rules(root))


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("draft", nargs="?", type=Path, help="The draft (same as --file; qa.py validate bug <file> passes it so)")
    parser.add_argument("--file", type=Path, help="The draft, usually <run>/defect-handoff/bug-draft.md")
    parser.add_argument("--run", type=Path, help="Run folder for attachment and evidence paths (default: inferred)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    args.file = args.file or args.draft
    if args.file is None:
        parser.error("name the draft: --file <md> (or as the first argument)")
    try:
        errors = validate(args.file, args.run, root)
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"file": str(args.file), "passed": not errors, "errors": errors}))
    elif errors:
        print(f"FAIL: {len(errors)} problem(s) in {args.file}")
        print("\n".join(f"ERROR {e}" for e in errors))
    else:
        print(f"PASS: {args.file}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
