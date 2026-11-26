"""Gate 15: every quote occurs verbatim in its source, every code reference names a revision and a symbol.

Applies to requirements reviews, static analysis, the code map, log triage and defect drafts. Formats
(the role skills use them):
- quote with a location in the same table cell: `"exact text" (source/ticket.md, AC)`,
  `"..." (source/ticket.md, C3)`, `"..." (docs/source/spec.md, p. 4)`, `"..." (logs/app.log:120)`;
- code reference: `lib/feature/file.dart:42@<commit> (SymbolName)`; a bare `file:line` is refused because it
  stops pointing at the same code after the first change.
Quotes are compared whitespace- and typography-normalised (docs_ingest.find_quote); a page qualifier must
match the page marker. Figma, Miro, Lucid and web locations cannot be checked by a script and are reported
as warnings. Raw tracker JSON is never a valid location (rule 51).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from scripts.common import ROOT, HarnessError
from scripts.docs_ingest import find_quote

QUOTE = re.compile(r"[\"“]([^\"”\n]{4,}?)[\"”]\s*\(([^()\n]+)\)")
CODE_REF = re.compile(r"(?<![\w/.-])([\w./-]+\.[A-Za-z][A-Za-z0-9]{0,9}):(\d+)@([0-9a-f]{7,40})\s*\(([^()\n]+)\)")
CODE_EXT = r"(?:dart|kt|kts|java|swift|m|mm|ts|tsx|js|jsx|py|gradle|xml|plist|yaml|yml|json|rb|go|rs|cs|c|cpp|h)"
BARE_CODE = re.compile(rf"(?<![\w/.-])([\w./-]+\.{CODE_EXT}):(\d+)(?![\d@])")
UNVERIFIABLE = re.compile(r"^(figma|miro|lucid|https?|design|frame|recording|video|screenshot)\b", re.I)
SYMBOL_WINDOW = 15


def _section(text: str, qualifier: str) -> str | None:
    """Part of ticket.md a qualifier points at: AC section or one comment (C3)."""
    q = qualifier.strip()
    if re.fullmatch(r"C\d+", q, re.I):
        match = re.search(rf"^### {q.upper()}:.*?(?=^### C\d+:|^## |\Z)", text, re.M | re.S)
        return match.group(0) if match else None
    if q.upper() in {"AC", "ACCEPTANCE CRITERIA"}:
        match = re.search(r"^## Acceptance criteria\n.*?(?=^## |\Z)", text, re.M | re.S)
        return match.group(0) if match else None
    if q.lower() in {"description", "title"}:
        match = re.search(r"^## Description\n.*?(?=^## |\Z)", text, re.M | re.S) if q.lower() == "description" else None
        return match.group(0) if match else text.splitlines()[0] if text else None
    return text


def _resolve(location: str, run_dir: Path | None, root: Path, app_repo: Path | None) -> Path | None:
    for base in [run_dir, root, app_repo]:
        if base is not None and (Path(base) / location).is_file():
            return Path(base) / location
    return None


def check_quote(quote: str, location: str, run_dir: Path | None, root: Path, app_repo: Path | None) -> tuple[str | None, str | None]:
    """Returns (error, warning) for one quote."""
    location = location.strip()
    if UNVERIFIABLE.match(location):
        return None, f'"{quote[:40]}" cites {location!r}: not checkable by a script; the tester checks it'
    parts = [p.strip() for p in location.split(",")]
    path_text, qualifiers = parts[0], parts[1:]
    line_match = re.fullmatch(r"(.+?):(\d+)", path_text)
    line_no = int(line_match.group(2)) if line_match else None
    path_text = line_match.group(1) if line_match else path_text
    if re.search(r"(^|/)source/raw(/|$)", path_text):
        return f'"{quote[:40]}" cites raw tracker JSON; cite source/ticket.md (rule 51)', None
    path = _resolve(path_text, run_dir, root, app_repo)
    if path is None:
        return f'"{quote[:40]}": source file {path_text} not found', None
    text = path.read_text(encoding="utf-8", errors="replace")
    if line_no is not None:
        lines = text.splitlines()
        if not 1 <= line_no <= len(lines) or not find_quote(lines[line_no - 1], quote):
            return f'"{quote[:40]}" is not on line {line_no} of {path_text}', None
        return None, None
    page = None
    for qualifier in qualifiers:
        page_match = re.fullmatch(r"(?:p\.?|page|slide)\s*(\d+)", qualifier, re.I)
        if page_match:
            page = int(page_match.group(1))
            continue
        section = _section(text, qualifier)
        if section is None:
            return f'"{quote[:40]}": section {qualifier!r} not found in {path_text}', None
        text = section
    hits = find_quote(text, quote)
    if not hits:
        return f'"{quote[:60]}" does not occur verbatim in {location}', None
    if page is not None and page not in {h["page"] for h in hits}:
        found = sorted({h["page"] for h in hits if h["page"] is not None})
        return f'"{quote[:40]}" is not on page {page} of {path_text} (found on {found or "no page"})', None
    return None, None


def _git_show(app_repo: Path, commit: str, path: str) -> str | None:
    proc = subprocess.run(["git", "-C", str(app_repo), "show", f"{commit}:{path}"], capture_output=True, text=True)
    return proc.stdout if proc.returncode == 0 else None


def check_code_ref(path: str, line: int, commit: str, symbol: str, app_repo: Path | None) -> str | None:
    if app_repo is None:
        return f"{path}:{line}@{commit}: no application repository to check against"
    content = _git_show(app_repo, commit, path)
    if content is None:
        return f"{path}:{line}@{commit}: file or commit not found in the application repository"
    lines = content.splitlines()
    if not 1 <= line <= len(lines):
        return f"{path}:{line}@{commit}: line out of range ({len(lines)} lines)"
    name = re.split(r"[\s(.<:]", symbol.strip().split(".")[-1].strip("`"), maxsplit=1)[0]
    window = "\n".join(lines[max(0, line - 1 - SYMBOL_WINDOW): line + SYMBOL_WINDOW])
    if not name or not re.search(rf"\b{re.escape(name)}\b", window):
        return f"{path}:{line}@{commit}: symbol {symbol.strip()!r} not found near that line in this revision"
    return None


def default_app_repo(root: Path) -> Path | None:
    parent = Path(root).resolve().parent
    return parent if (parent / ".git").exists() and (Path(root) / "config/project.json").is_file() else None


def validate(path: Path, run_dir: Path | None = None, root: Path = ROOT, app_repo: Path | None = None) -> dict:
    path = Path(path)
    if not path.is_file():
        raise HarnessError(f"{path} does not exist")
    text = path.read_text(encoding="utf-8")
    app_repo = app_repo if app_repo is not None else default_app_repo(root)
    run_dir = Path(run_dir) if run_dir else None
    errors, warnings, quotes, refs = [], [], 0, 0
    for match in CODE_REF.finditer(text):
        refs += 1
        error = check_code_ref(match.group(1), int(match.group(2)), match.group(3), match.group(4), app_repo)
        if error:
            errors.append(error)
    for match in BARE_CODE.finditer(text):
        errors.append(f"{match.group(0)}: a code reference needs a revision and a symbol, e.g. {match.group(0)}@<commit> (Symbol)")
    header = None
    for number, line in enumerate(text.splitlines(), 1):
        if not line.lstrip().startswith("|"):
            header = None
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if header is None:
            header = [c.lower() for c in cells]
            continue
        if all(re.fullmatch(r":?-{3,}:?", c) for c in cells if c):
            continue
        row_quotes = list(QUOTE.finditer(line))
        for match in row_quotes:
            quotes += 1
            error, warning = check_quote(match.group(1), match.group(2), run_dir, root, app_repo)
            if error:
                errors.append(f"line {number}: {error}")
            if warning:
                warnings.append(f"line {number}: {warning}")
        cites = any("quote" in h or "citation" in h for h in header)
        if cites and not row_quotes and not CODE_REF.search(line):
            errors.append(f"line {number}: finding without a quote and location or a code reference (gate 15)")
    return {"file": str(path), "errors": errors, "warnings": warnings, "quotes_checked": quotes, "code_refs_checked": refs,
            "passed": not errors}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file")
    parser.add_argument("--run", help="Run folder for relative locations such as source/ticket.md")
    parser.add_argument("--app-repo", help="Application repository for code references (default: the parent repository)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = validate(Path(args.file), Path(args.run) if args.run else None, ROOT,
                          Path(args.app_repo) if args.app_repo else None)
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result))
    else:
        print(f"{'PASS' if result['passed'] else 'FAIL'}: {result['quotes_checked']} quotes, {result['code_refs_checked']} code references")
        print("\n".join([f"ERROR {e}" for e in result["errors"]] + [f"WARN {w}" for w in result["warnings"]]))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
