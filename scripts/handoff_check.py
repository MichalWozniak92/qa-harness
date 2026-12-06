"""Handoff check (gate 11, brief section 12): the HTML run report, the defect drafts and the Jira comment draft.

A port of the original validate_handoff.mjs to Python, with configurable labels. `check` validates one report
version of a run folder (the latest by default) and returns its problems; an empty list is green:

- the version has exactly the four pages; every scenario row of run-results.json (case and platform) has a row on
  results.html; every evidence link and media source resolves to an existing file inside the run folder and is in
  the manifest; every evidence file of a non-imported row exists; links between the pages and to a parent run's
  report resolve;
- pages and manifest contain no possible secret, local absolute path or test account identifier;
- the "Open risks" section of open.html holds every `open_risks` item verbatim ("None recorded" when empty,
  rule 21); when risk-acceptance.json has entries the "Risk acceptance" section lists each of them, and the rejected
  findings of the issue are listed under their own heading;
- every manifest entry names an existing file inside the run folder with `sanitized: true` and an unchanged
  SHA-256, and the inputs of the report are unchanged (otherwise the report is stale: generate it again);
- every defect draft in defect-handoff/*.md passes scripts/validate_bug_report.py and names no rejected finding;
- the comment draft tracker-handoff/comment.md, when present, has the `##` headings of the comment shape in
  config/qa-comment-template.md in that order, "Open risks" verbatim, a "Task tags:" line and one coverage line per
  platform (matching the platform verdict), estimated and actual time (rule 16), the four failure interpretation
  lines when a row failed, only attachments from the manifest, no rejected finding (rule 17), no placeholder,
  secret, local path, local-only or conversational wording, and no pass, validated, verified or complete claim
  unless the verdict is PASS (rule 15; status values in capitals such as "iOS: PASS" are data, except in the first
  section, which states the outcome).

Page titles and section headings come from scripts.handoff_gallery.load_labels (config/report-labels.json with the
profile's overrides), the labels the generator used.

Usage: python3 scripts/handoff_check.py <run folder> [--generate] [--version vNN] [--rejected FILE] [--json]
Exit codes: 0 green, 1 problems found or generation refused, 2 not a run folder or an unknown version.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import account_mask, handoff_gallery as gallery, profile as profile_mod, state, validate_bug_report  # noqa: E402
from scripts.common import ROOT, HarnessError, read_json  # noqa: E402

TEMPLATE = "config/qa-comment-template.md"
COMMENT = "tracker-handoff/comment.md"
COMMENT_OPEN_RISKS = "Open risks"  # the comment is English (brief section 12); the heading is literal (rule 21)
COMMENT_NONE = "None recorded"
STATUS_WORDS = "|".join(gallery.STATUS_ORDER)
HEADINGS = {"markdown": re.compile(r"^##\s+(.+?)\s*#*\s*$"), "jira-wiki": re.compile(r"^h2\.\s+(.+?)\s*$")}
CLAIM = re.compile(r"\b(?:pass(?:ed|es)?|validated|verified|complete(?:d)?)\b", re.I)
PLATFORM_LINE = re.compile(rf"^\s*(?:[-*]\s*)?(?:\*\*)?(iOS|Android|Web|API)(?:\*\*)?\s*:\s*(?:\*\*)?\s*({STATUS_WORDS})\b", re.M)
TAGS_LINE = re.compile(r"^\s*(?:[-*]\s*)?(?:\*\*)?Task tags?(?:\*\*)?\s*:\s*(?:\*\*)?\s*(.+)$", re.I | re.M)
TIMES = ("Estimated execution time", "Actual execution time")
INTERPRETATION = ("Assertion target", "Requirement source", "Evidence boundary", "Contradiction check")
PLACEHOLDERS = [re.compile(p, re.I) for p in (
    r"\bTBD\b", r"\bPLACEHOLDER\b", r"\bREPLACE_ME\b", r"\bREPLACE THIS\b", r"\bFILL THIS\b",
    r"\[(?:TODO|FIXME|TBD|PLACEHOLDER)\]", r"\b(?:TODO|FIXME)\b")] + [re.compile(r"<(?!https?://|mailto:)[^<>\n]{1,120}>")]
LOCAL_ONLY = [re.compile(p, re.I) for p in (
    r"\b(?:screenshots?|evidence|files?)\s+(?:was\s+|were\s+)?(?:captured|saved)\s+locally\b", r"\b(?:captured|saved)\s+locally\b",
    r"\blocally\s+(?:captured|saved)\s+(?:screenshots?|evidence|files?)\b",
    r"\blocal\s+(?:screenshots?|evidence(?: files?)?|files?)\b", r"\bnot\s+attached\b")]
CONVERSATIONAL = [re.compile(p, re.I) for p in (
    r"\byou(?:'|’)re right\b", r"\byou were right\b", r"\bmy mistake\b", r"\bi missed\b", r"\bi corrected\b",
    r"\bi also verified\b", r"\bi scoped\b", r"\bi treated\b", r"\bi copied\b", r"\bi posted\b", r"\bsorry\b",
    r"\bapologi(?:se|ze|sed|zed|sing|zing)\b", r"\bchat transcript\b", r"\bconversation with\b", r"\bthe requester\b")]
FILE_TOKEN = re.compile(r"`([^`\n]+)`|(?<![\w/.-])((?:[\w.-]+/)*[A-Za-z0-9][\w.-]*\.[A-Za-z0-9]{2,5})(?![\w-])")
ATTACHABLE = gallery.IMAGE | gallery.VIDEO | gallery.TEXT | {".zip", ".mitm"}


class Page(HTMLParser):
    """Links, element IDs, result rows, title and the text of every <section> under its first <h2>."""

    def __init__(self, text: str):
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str, str, dict]] = []
        self.ids: set[str] = set()
        self.rows: set[tuple[str, str | None]] = set()
        self.sections: list[dict] = []
        self.title = ""
        self._open: list[dict] = []
        self._heading: list[str] | None = None
        self._in_title = False
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id"):
            self.ids.add(attrs["id"])
        for key in ("href", "src"):
            if attrs.get(key) is not None:
                self.links.append((tag, key, attrs[key], attrs))
        if tag == "tr" and attrs.get("data-case"):
            self.rows.add((attrs["data-case"], attrs.get("data-platform")))
        elif tag == "section":
            self._open.append({"id": attrs.get("id"), "heading": None, "text": []})
        elif tag == "h2" and self._open and self._open[-1]["heading"] is None:
            self._heading = []
        elif tag == "title":
            self._in_title = True

    def handle_endtag(self, tag):
        if tag == "h2" and self._heading is not None and self._open:
            self._open[-1]["heading"] = "".join(self._heading).strip()
            self._heading = None
        elif tag == "section" and self._open:
            section = self._open.pop()
            section["text"] = "".join(section["text"])
            self.sections.append(section)
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data):
        for section in self._open:
            section["text"].append(data)
        if self._heading is not None:
            self._heading.append(data)
        if self._in_title:
            self.title += data

    def section(self, heading: str) -> dict | None:
        return next((s for s in self.sections if s["heading"] == heading), None)


# --- report ----------------------------------------------------------------------------------------

def _pages(report: Path, labels: dict, problems: list[str]) -> dict[str, Page]:
    pages = {}
    for name, key in gallery.PAGES:
        path = report / name
        if not path.is_file():
            problems.append(f"{report.name}: page {name} ({labels[key]}) is missing")
            continue
        pages[name] = Page(path.read_text(encoding="utf-8"))
        if labels[key] not in pages[name].title:
            problems.append(f"{report.name}/{name}: the title does not name the page '{labels[key]}' (labels changed? "
                            "generate the report again)")
    extra = sorted(p.name for p in report.glob("*.html") if p.name not in dict(gallery.PAGES))
    if extra:
        problems.append(f"{report.name}: the report has exactly four pages; remove {', '.join(extra)}")
    return pages


def _manifest(report: Path, run_dir: Path, problems: list[str]) -> dict:
    path = report / gallery.MANIFEST
    if not path.is_file():
        problems.append(f"{report.name}: {gallery.MANIFEST} is missing")
        return {}
    try:
        manifest = read_json(path)
    except HarnessError as exc:
        problems.append(f"{report.name}: {exc}")
        return {}
    entries = manifest.get("attachments") if isinstance(manifest, dict) else None
    if not isinstance(entries, list):
        problems.append(f"{report.name}/{gallery.MANIFEST}: no attachments list")
        return {}
    seen = set()
    for index, entry in enumerate(entries, 1):
        relative = entry.get("localPath") if isinstance(entry, dict) else None
        label = f"{report.name}/{gallery.MANIFEST} entry {index}"
        try:
            target = gallery.evidence_path(run_dir, relative)
        except HarnessError as exc:
            problems.append(f"{label}: {exc}")
            continue
        if relative in seen:
            problems.append(f"{label}: {relative} is listed twice")
        seen.add(relative)
        if entry.get("filename") != PurePosixPath(relative).name:
            problems.append(f"{label}: filename does not match {relative}")
        if entry.get("sanitized") is not True:
            problems.append(f"{label}: {relative} is not marked sanitized: true")
        if not target.is_file():
            problems.append(f"{label}: {relative} does not exist in the run folder")
        elif entry.get("sha256") and gallery.file_sha256(target) != entry["sha256"]:
            problems.append(f"{label}: {relative} changed after the report was generated; generate it again")
    return manifest


def _links(pages: dict[str, Page], report: Path, run_dir: Path, manifest: dict, problems: list[str]) -> None:
    listed = {e.get("localPath") for e in manifest.get("attachments") or [] if isinstance(e, dict)}
    issue_folder = run_dir.parent
    for name, page in pages.items():
        for tag, key, value, attrs in page.links:
            if "data-external" in attrs:
                if not value.startswith("https://"):
                    problems.append(f"{report.name}/{name}: external link {value!r} is not https")
                continue
            target, _, fragment = value.partition("#")
            target = unquote(target)
            if "data-evidence" in attrs:
                resolved = (report / target).resolve()
                if not resolved.is_relative_to(run_dir):
                    problems.append(f"{report.name}/{name}: evidence link {target} leaves the run folder")
                elif not resolved.is_file():
                    problems.append(f"{report.name}/{name}: evidence link {target} does not resolve to a file")
                elif resolved.relative_to(run_dir).as_posix() not in listed:
                    problems.append(f"{report.name}/{name}: evidence {resolved.relative_to(run_dir).as_posix()} is "
                                    f"not in {gallery.MANIFEST}")
            elif "data-parent-report" in attrs:
                resolved = (report / target).resolve()
                if not resolved.is_relative_to(issue_folder) or not resolved.is_file():
                    problems.append(f"{report.name}/{name}: parent report link {target} does not resolve")
            elif not target:
                if fragment not in page.ids:
                    problems.append(f"{report.name}/{name}: link #{fragment} has no target")
            elif target in dict(gallery.PAGES):
                if target in pages and fragment and fragment not in pages[target].ids:  # a missing page is reported once
                    problems.append(f"{report.name}/{name}: link {target}#{fragment} has no target")
            elif target != gallery.MANIFEST:
                problems.append(f"{report.name}/{name}: unexpected link {target}")


def _scan(report: Path, extra: tuple[str, ...], accounts: list[dict], problems: list[str]) -> None:
    for path in sorted(report.iterdir()):
        if path.suffix not in {".html", ".json"} or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        found = gallery.scan_text(html.unescape(text) if path.suffix == ".html" else text, extra, accounts)
        if found:
            problems.append(f"{report.name}/{path.name} contains {' and '.join(found)}")


def _rows_and_evidence(results: dict, pages: dict[str, Page], run_dir: Path, report: Path, problems: list[str]) -> None:
    rows = pages["results.html"].rows if "results.html" in pages else set()
    for row in results["scenarios"]:
        label = f"{row['id']} ({row['platform']})"
        if "results.html" in pages and (row["id"], row["platform"]) not in rows:
            problems.append(f"{report.name}/results.html: no row for {label}")
        if row.get("imported_from"):
            continue
        for relative in row.get("evidence") or []:
            try:
                path = gallery.evidence_path(run_dir, relative)
            except HarnessError as exc:
                problems.append(f"{label}: {exc}")
                continue
            if path.is_dir():
                continue  # a tool's output folder: listed by name in the report, never attached
            if not path.is_file() or path.stat().st_size == 0:
                problems.append(f"{label}: evidence {relative} is missing or empty")


def _sections(results: dict, risk: list[dict], rejected: list[dict], pages: dict[str, Page], labels: dict,
              report: Path, problems: list[str]) -> None:
    page = pages.get("open.html")
    section = page.section(labels["open_risks"]) if page else None
    if page and section is None:
        problems.append(f"{report.name}/open.html: no section headed '{labels['open_risks']}' (rule 21)")
    elif section:
        risks = results["open_risks"]
        for item in risks:
            if item not in section["text"]:
                problems.append(f"{report.name}/open.html: '{labels['open_risks']}' does not contain verbatim: {item}")
        if not risks and labels["none_recorded"] not in section["text"]:
            problems.append(f"{report.name}/open.html: '{labels['open_risks']}' is empty without '{labels['none_recorded']}'")
    page = pages.get("accepted.html")
    if not page:
        return
    section = page.section(labels["risk_acceptance"])
    if risk and section is None:
        problems.append(f"{report.name}/accepted.html: no section headed '{labels['risk_acceptance']}'")
    elif section:
        for item in risk:
            missing = [item[k] for k in ("risk", "accepted_by", "accepted_at") if item[k] not in section["text"]]
            if missing:
                problems.append(f"{report.name}/accepted.html: '{labels['risk_acceptance']}' does not list the acceptance "
                                f"'{item['risk']}' ({', '.join(missing)} missing)")
    section = page.section(labels["rejected_findings"])
    for record in rejected:
        text = gallery.finding_text(record)
        if section is None or text not in section["text"]:
            problems.append(f"{report.name}/accepted.html: the rejected finding '{text}' is not under "
                            f"'{labels['rejected_findings']}' (rule 17)")


# --- drafts ----------------------------------------------------------------------------------------

def template_headings(root: Path = ROOT) -> list[str]:
    """The `##` headings of the comment shape: the first ```markdown block of config/qa-comment-template.md."""
    text = (Path(root) / TEMPLATE).read_text(encoding="utf-8")
    match = re.search(r"^```markdown\n(.*?)^```", text, re.M | re.S)
    if not match:
        raise HarnessError(f"{TEMPLATE} has no ```markdown block with the comment shape")
    return re.findall(r"^##\s+(.+?)\s*$", match.group(1), re.M)


def _comment_sections(text: str, comment_format: str) -> list[tuple[str | None, str]]:
    pattern = HEADINGS.get(comment_format, HEADINGS["markdown"])
    sections: list[tuple[str | None, list[str]]] = [(None, [])]
    for line in text.splitlines():
        match = pattern.match(line)
        if match:
            sections.append((match.group(1).strip().strip("*").strip(), []))
        else:
            sections[-1][1].append(line)
    return [(heading, "\n".join(lines)) for heading, lines in sections]


def _mentions(text: str, record: dict) -> bool:
    finding = gallery.finding_text(record)
    if len(finding) >= 8 and finding.lower() in text.lower():
        return True
    return any(isinstance(record.get(k), str) and len(record[k]) >= 6
               and re.search(rf"(?<![\w-]){re.escape(record[k])}(?![\w-])", text) for k in ("fingerprint", "id"))


def check_comment(text: str, results: dict, manifest: dict, rejected: list[dict], root: Path, comment_format: str,
                  extra: tuple[str, ...], accounts: list[dict]) -> list[str]:
    problems = []
    expected = template_headings(root)
    sections = _comment_sections(text, comment_format)
    found = [h for h, _ in sections if h is not None]
    body = {h: b for h, b in sections}
    for heading in sorted({h for h in found if found.count(h) > 1}):
        problems.append(f"heading '{heading}' appears more than once")
    for heading in found:
        if heading not in expected:
            problems.append(f"unknown heading '{heading}' (the template has: {', '.join(expected)})")
    for heading in expected:
        if heading not in found:
            problems.append(f"missing heading '{heading}'")
    present = list(dict.fromkeys(h for h in found if h in expected))
    if present != [h for h in expected if h in present]:
        problems.append(f"headings out of order: {', '.join(present)} (template order: {', '.join(expected)})")

    risks = results["open_risks"]
    if COMMENT_OPEN_RISKS in body:
        for item in risks:
            if item not in body[COMMENT_OPEN_RISKS]:
                problems.append(f"'{COMMENT_OPEN_RISKS}' does not contain verbatim: {item} (rule 21)")
        if not risks and COMMENT_NONE not in body[COMMENT_OPEN_RISKS]:
            problems.append(f"'{COMMENT_OPEN_RISKS}' is empty without '{COMMENT_NONE}'")

    found_kinds = gallery.scan_text(text, extra, accounts)
    if found_kinds:
        problems.append(f"contains {' and '.join(found_kinds)}")
    for record in rejected:
        if _mentions(text, record):
            problems.append(f"names the rejected finding '{gallery.finding_text(record)}': rejected findings appear only "
                            "in the HTML report (rule 17)")

    verdict = results.get("verdict") or {}
    if verdict.get("status") != "PASS":
        outcome = expected[0] if expected else None  # the first section states the outcome: no PASS there
        # File names and code spans are not claims: attachments keep their exact names (template), e.g. "x-ios-pass.png"
        # Open risks copied word for word (rule 21) are not claims either: their words are the risk's, not the run's
        # verdict ("...see the mission completed"); any other text in that section is still scanned.
        def claim_text(heading: str | None, part: str) -> str:
            if heading == COMMENT_OPEN_RISKS:
                for item in risks:
                    part = part.replace(item, " ")
            return FILE_TOKEN.sub(" ", part)

        words = {m.group(0) for heading, part in sections for m in CLAIM.finditer(claim_text(heading, part))
                 if m.group(0) != "PASS" or heading in (None, outcome)}
        if words:
            problems.append(f"says {', '.join(sorted(words))} but the verdict is {verdict.get('status') or 'not computed'}: "
                            "claim a pass only for a PASS verdict; use status values for rows (rule 15)")

    tags = TAGS_LINE.search(text)
    if not tags:
        problems.append("no 'Task tags:' line (use 'Task tags: none' when the issue has none)")
    stated = {m.group(1).lower(): m.group(2) for m in PLATFORM_LINE.finditer(text)}
    needed = {r["platform"] for r in results["scenarios"]}
    if tags:
        named = {t.strip().strip("`*").lower() for t in re.split(r"[;,|]", tags.group(1))}
        needed |= {p for p in gallery.PLATFORMS if p in named}
        if "mobile" in named and not {"ios", "android"} & set(stated):
            problems.append("the 'mobile' tag needs an 'iOS: <status> - ...' or 'Android: <status> - ...' line")
    for platform in sorted(needed):
        name = gallery.PLATFORMS[platform]
        if platform not in stated:
            problems.append(f"no coverage line '{name}: <status> - <evidence or reason>'")
        elif verdict.get("platforms", {}).get(platform) not in (None, stated[platform]):
            problems.append(f"'{name}: {stated[platform]}' differs from the platform verdict {verdict['platforms'][platform]}")
    for label in TIMES:
        if not re.search(rf"{label}(?:\*\*)?\s*:(?:\*\*)?\s*\S", text, re.I):
            problems.append(f"no '{label}:' line (rule 16)")
    if any(r["status"] == "FAIL" for r in results["scenarios"]):
        for label in INTERPRETATION:
            match = re.search(rf"^\s*(?:[-*]\s*)?(?:\*\*)?{label}(?:\*\*)?\s*:(?:\*\*)?\s*(\S.*)$", text, re.I | re.M)
            if not match:
                problems.append(f"a row failed: '{label}:' is missing (failure interpretation, gate 9)")
            elif re.fullmatch(r"(?:n/?a|none|-+)\.?", match.group(1).strip(), re.I):
                problems.append(f"'{label}:' needs a concrete value")

    for patterns, kind in ((PLACEHOLDERS, "an unresolved placeholder"), (LOCAL_ONLY, "local-only evidence wording"),
                           (CONVERSATIONAL, "conversational wording")):
        hits = sorted({m.group(0) for p in patterns for m in p.finditer(text)})
        if hits:
            problems.append(f"contains {kind}: {', '.join(hits)}")

    names = {e.get("filename") for e in manifest.get("attachments") or [] if isinstance(e, dict)}
    for match in FILE_TOKEN.finditer(body.get("Attachments", "")):
        token = (match.group(1) or match.group(2)).strip()
        if PurePosixPath(token).suffix.lower() not in ATTACHABLE:
            continue
        if "/" in token:
            problems.append(f"attachment {token}: name the attached file, not a path")
        elif token not in names:
            problems.append(f"attachment {token} is not in the report's {gallery.MANIFEST}")
    return problems


def _drafts(run_dir: Path, rejected: list[dict], root: Path, problems: list[str]) -> None:
    for path in sorted((run_dir / "defect-handoff").glob("*.md")):
        label = f"defect-handoff/{path.name}"
        problems += [f"{label}: {error}" for error in validate_bug_report.validate(path, run_dir, root)]
        text = path.read_text(encoding="utf-8")
        problems += [f"{label}: names the rejected finding '{gallery.finding_text(r)}' (rule 17)"
                     for r in rejected if _mentions(text, r)]


# --- check -----------------------------------------------------------------------------------------

def check(run_dir: Path, root: Path = ROOT, version: str | None = None, rejected: Path | None = None) -> list[str]:
    """Problems of one report version of the run (the latest when version is None); an empty list is green."""
    root = Path(root)
    run_dir = Path(run_dir).resolve()
    if not (run_dir / "run-results.json").is_file():
        raise HarnessError(f"{run_dir.name}: run-results.json is missing; this is not a run folder")
    results = state.load(run_dir, "run-results.json", root)
    data = profile_mod.load(root, require_project=False)
    labels = gallery.load_labels(root, data)
    records = gallery.rejected_findings(Path(rejected) if rejected else root / gallery.REJECTED,
                                        results.get("issue"), results["run_id"])
    risk = (state.load(run_dir, "risk-acceptance.json", root)["acceptances"]
            if (run_dir / "risk-acceptance.json").is_file() else [])
    report = gallery.version_dir(run_dir, version)
    if report is None:
        if version is not None:
            raise HarnessError(f"{run_dir.name} has no report {version}; versions: "
                               f"{', '.join(gallery.report_versions(run_dir)) or 'none'}")
        return [f"{run_dir.name} has no report yet: generate one (handoff-check --generate)"]
    problems: list[str] = []
    pages = _pages(report, labels, problems)
    manifest = _manifest(report, run_dir, problems)
    inputs = manifest.get("inputs") if isinstance(manifest.get("inputs"), dict) else None
    if manifest and inputs is not None:
        changed = [k for k, v in gallery.input_hashes(run_dir, records).items() if inputs.get(k) != v]
        if changed:
            problems.append(f"{report.name} is stale: {', '.join(changed)} changed after it was generated; "
                            "generate the report again (handoff-check --generate)")
    elif manifest:
        problems.append(f"{report.name}/{gallery.MANIFEST} has no input hashes; generate the report again")
    accounts = account_mask.load(root)
    extra = gallery.local_strings(root, run_dir)
    _links(pages, report, run_dir, manifest, problems)
    _scan(report, extra, accounts, problems)
    _rows_and_evidence(results, pages, run_dir, report, problems)
    _sections(results, risk, records, pages, labels, report, problems)
    _drafts(run_dir, records, root, problems)
    comment = run_dir / COMMENT
    if comment.is_file():
        comment_format = (data.get("tracker") or {}).get("comment_format") or "markdown"
        problems += [f"{COMMENT}: {p}" for p in check_comment(comment.read_text(encoding="utf-8"), results, manifest,
                                                               records, root, comment_format, extra, accounts)]
    return problems


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run", type=Path, help="Run folder (runs/task-<KEY>/<run_id>)")
    parser.add_argument("--generate", action="store_true", help="Generate the next report version first, then check it")
    parser.add_argument("--version", help="Report version to check, for example v02 (default: the latest)")
    parser.add_argument("--rejected", type=Path, help=f"Rejected findings JSONL (default: {gallery.REJECTED})")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.generate and args.version:
        parser.error("--generate checks the version it writes; leave out --version")
    version = args.version
    if args.generate:
        try:
            version = gallery.generate(args.run, root, args.rejected).name
        except HarnessError as exc:
            print(f"Error: report not generated: {exc}", file=sys.stderr)
            return 1
    try:
        problems = check(args.run, root, version, args.rejected)
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    report = gallery.version_dir(Path(args.run).resolve(), version)
    name = report.name if report else None
    if args.json:
        print(json.dumps({"run": Path(args.run).resolve().name, "report": name, "passed": not problems, "problems": problems}))
    elif problems:
        print(f"handoff-check: {len(problems)} problem(s) in {name or 'the run'}")
        print("\n".join(f"- {p}" for p in problems))
    else:
        print(f"handoff-check: {name} is green ({report / 'index.html'})")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
