"""Assertion guard (rule 63, gates 14 and 17).

Compares changes of expected results in test cases and of assertions in automation with changes in
the requirements registry. An expected-result or assertion change whose requirement IDs did not change
in the same diff goes to the tester as a separate decision; any assertion change by the healer
(self-healing may touch locators, waits and input data only) is rejected.

Refinement of 2026-12-05 (rule 63): an assertion change whose expected values stay the same (the literals of the
matchers, `toHaveText('Free')`, or of Maestro's assertions, `assertVisible: "Free"`) only changes where or how the check
looks (a locator, a matcher, a timeout): `form_only`, allowed for the healer too. A changed, added or removed expected
value is the tester's decision or follows a registry change.

Usage: python3 scripts/assertion_guard.py [--base REV] [--head REV] [--author healer|agent|tester] [--json]
Exit codes: 0 all changes covered, 1 changes need the tester's decision, 2 rejected (healer).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.common import ROOT  # noqa: E402

REQ_ID = re.compile(r"\b([A-Z][A-Z0-9_]*-[1-9][0-9]*-AC[1-9][0-9]*|[A-Z0-9][A-Z0-9_-]*-R[1-9][0-9]*)\b")
CASE_ID = re.compile(r"\bL-[0-9a-f]{6,12}\b")
EXPECTED_LINE = re.compile(r"^\s*(?:[-*]\s*)?(?:\*\*)?(expected( result)?|pass/fail|pass|fail)(?:\*\*)?\s*[:|]", re.I)
ASSERTION_LINE = re.compile(
    r"(\bassert(Visible|NotVisible|True|WithAI|Screenshot)?\b|\bexpect\s*\(|\.to(Have|Be|Equal|Contain|Match)\w*\s*\(|"
    r"^\s*assert\s|\bassertThat\b|\bshould\s*\()")
TESTCASE = re.compile(r"(^|/)testcases/.+\.test\.md$")
AUTOMATION = re.compile(r"(^|/)automation/.+\.(ya?ml|ts|js|py)$")
REGISTRY = re.compile(r"(^|/)requirements/[^/]+\.json$")


def parse_diff(diff: str) -> dict[str, list[tuple[str, str]]]:
    """Map file -> list of (sign, text) for added and removed lines of a unified diff."""
    files: dict[str, list[tuple[str, str]]] = {}
    current = None
    for line in diff.splitlines():
        if line.startswith("--- "):
            name = line[4:].strip()
            current = None if name == "/dev/null" else re.sub(r"^a/", "", name)
        elif line.startswith("+++ "):
            name = line[4:].strip()
            if name != "/dev/null":
                current = re.sub(r"^b/", "", name)
            if current:
                files.setdefault(current, [])
        elif current and line[:1] in "+-" and not line.startswith(("+++", "---")):
            files[current].append((line[0], line[1:]))
    return files


def _in_expected_block(lines: list[str], index: int) -> bool:
    for previous in reversed(lines[:index + 1]):
        if re.match(r"^\s*#{1,6}\s", previous):
            return bool(re.search(r"expected|pass/fail", previous, re.I))
    return False


def findings(diff: str, file_text=lambda path: "", case_basis=lambda case_id: set(), author: str = "agent") -> list[dict]:
    files = parse_diff(diff)
    changed_requirements = set()
    for path, lines in files.items():
        if REGISTRY.search(path):
            for _, text in lines:
                changed_requirements |= set(REQ_ID.findall(text))
    results = []
    for path, lines in files.items():
        if TESTCASE.search(path):
            kind = "expected"
            content = file_text(path).splitlines()
            hits, in_block = [], False
            for sign, text in lines:
                heading = re.match(r"^\s*#{1,6}\s", text)
                if heading:
                    in_block = bool(re.search(r"expected|pass/fail", text, re.I))
                if EXPECTED_LINE.search(text) or (in_block and not heading) or \
                        (text in content and _in_expected_block(content, content.index(text))):
                    hits.append((sign, text))
            linked = set(REQ_ID.findall(file_text(path)))
        elif AUTOMATION.search(path):
            kind = "assertion"
            hits = [(s, t) for s, t in lines if ASSERTION_LINE.search(t)]
            linked = set(REQ_ID.findall(file_text(path)))
            for case_id in set(CASE_ID.findall(file_text(path))):
                linked |= case_basis(case_id)
        else:
            continue
        if not hits:
            continue
        covered = bool(linked & changed_requirements)
        if kind == "assertion" and same_expected_values(path, hits):
            results.append({"file": path, "kind": kind, "changed_lines": [f"{s}{t.strip()}" for s, t in hits][:10],
                            "linked_requirements": sorted(linked), "changed_requirements": [], "verdict": "form_only"})
            continue
        verdict = "rejected" if author == "healer" and kind == "assertion" else ("covered" if covered else "needs_decision")
        if author == "healer" and kind == "expected":
            verdict = "rejected"
        results.append({"file": path, "kind": kind, "changed_lines": [f"{s}{t.strip()}" for s, t in hits][:10],
                        "linked_requirements": sorted(linked), "changed_requirements": sorted(linked & changed_requirements),
                        "verdict": verdict})
    return results


MAESTRO_VALUE = re.compile(r"""(?:assert(?:Visible|NotVisible|True)|text)\s*:\s*["']?([^"'\n]+?)["']?\s*$""")


def expected_values(path: str, lines: list[str]) -> list[str]:
    """Expected literals of assertion lines: matcher arguments in TypeScript, asserted texts in Maestro (rule 63)."""
    if path.endswith((".ts", ".js")):
        from scripts.automation_lint import assertion_literals
        return sorted(value for _, value in assertion_literals("\n".join(lines)))
    values = []
    for line in lines:
        match = MAESTRO_VALUE.search(line.strip().lstrip("-").strip())
        if match:
            values.append(match.group(1).strip())
    return sorted(values)


def same_expected_values(path: str, hits: list[tuple[str, str]]) -> bool:
    removed = [t for s, t in hits if s == "-"]
    added = [t for s, t in hits if s == "+"]
    if not removed or not added:
        return False
    return expected_values(path, removed) == expected_values(path, added)


def exit_code(items: list[dict]) -> int:
    if any(i["verdict"] == "rejected" for i in items):
        return 2
    return 1 if any(i["verdict"] == "needs_decision" for i in items) else 0


def _case_basis(root: Path):
    def lookup(case_id: str) -> set[str]:
        for path in (root / "testcases").glob("**/*.test.md") if (root / "testcases").is_dir() else []:
            text = path.read_text(encoding="utf-8")
            if case_id in text:
                return set(REQ_ID.findall(text))
        return set()
    return lookup


def main(argv=None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="HEAD")
    parser.add_argument("--head", default=None, help="Revision to compare; default is the working tree")
    parser.add_argument("--author", choices=["healer", "agent", "tester"], default="agent")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    revs = [args.base] + ([args.head] if args.head else [])
    diff = subprocess.run(["git", "diff", "--unified=0", *revs, "--", "testcases", "automation", "requirements"],
                          cwd=root, capture_output=True, text=True).stdout

    def read(path: str) -> str:
        file = root / path
        return file.read_text(encoding="utf-8") if file.is_file() else ""

    items = findings(diff, read, _case_basis(root), args.author)
    if args.json:
        print(json.dumps(items, indent=2))
    else:
        for item in items:
            print(f"{item['verdict'].upper()} {item['kind']} change in {item['file']}: requirements {item['linked_requirements'] or 'none linked'}")
        if not items:
            print("No expected-result or assertion changes.")
    return exit_code(items)


if __name__ == "__main__":
    raise SystemExit(main())
