"""Test case files in the check-tests Markdown format (brief section 7, testomat.io manual tests).

One file per case: `testcases/<suite>/<L-id>.test.md` (project) or the same path inside a run folder
(drafts). The local ID `L-<hex>` is the file name and the stable key in evidence names, the execution
ledger and the automation index; the testomat.io ID lives only in `testcases/id-map.json`. Layout:

    <!-- suite -->
    # <Suite>

    <!-- test
    priority: high
    tags: regression, smoke
    -->
    ## <Title>
    ...metadata lines, steps, expected result...

The file keeps every field the harness needs (technique, coverage item, state check, executor and the rest).
testomat.io and the test-case rubric see the published view (`public_text`): the title, the fields Basis,
Automation, Setup, Preconditions and Data, the steps and the expected result (tester's decision 2026-12-04,
calibration round 3). An assumption-based case says so in its published Basis. Files written before 0.5.9
end with a generic `**Pass:** ... **Fail:** ...` line; the published view drops it and new files no longer
carry it.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import re
import secrets
import sqlite3
from pathlib import Path

from scripts.common import HarnessError, write_text_atomic

PRIORITY = {"P0": "high", "P1": "normal", "P2": "low"}
PRIORITY_BACK = {v: k for k, v in PRIORITY.items()}
CASE_ID = re.compile(r"^L-[0-9a-f]{6,12}$")
FIELD = re.compile(r"^- \*\*(?P<label>[^*]+):\*\* ?(?P<value>.*)$")
FIELDS = [("group", "Group"), ("type", "Type"), ("technique", "Technique"), ("basis", "Basis"), ("coverage_item", "Coverage item"),
          ("classification", "Classification"), ("platforms", "Platforms"), ("executor", "Executor"),
          ("assertion_scope", "Assertion scope"), ("state_check", "State check"), ("automation", "Automation"),
          ("automation_ref", "Automation ref"), ("setup", "Setup"), ("preconditions", "Preconditions"), ("data", "Data"),
          ("computed_from", "Computed from"), ("assumption", "ASSUMPTION")]
LABEL_TO_KEY = {label.lower(): key for key, label in FIELDS}
PUBLIC_FIELDS = ("basis", "automation", "setup", "preconditions", "data")
PASS_LINE = re.compile(r"^\*\*Pass:\*\*")
ASSUMPTION_NOTE = " (assumption, not confirmed yet)"


def new_id(suite: str, title: str, taken: set[str] | None = None) -> str:
    taken = taken or set()
    while True:
        digest = hashlib.sha1(f"{suite}|{title}|{secrets.token_hex(8)}".encode()).hexdigest()[:6]
        case_id = f"L-{digest}"
        if case_id not in taken:
            return case_id


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "suite"


def render(case: dict) -> str:
    tags = sorted(set(case.get("labels", [])))
    meta = [f"priority: {PRIORITY.get(case['priority'], 'normal')}"]
    if tags:
        meta.append("tags: " + ", ".join(tags))
    lines = ["<!-- suite -->", f"# {case['suite']}", "", "<!-- test", *meta, "-->", f"## {case['title']}", ""]
    for key, label in FIELDS:
        value = case.get(key)
        if value in (None, "", [], False):
            continue
        if key == "assumption":
            lines.append("- **ASSUMPTION:** yes")
            continue
        lines.append(f"- **{label}:** {', '.join(value) if isinstance(value, list) else value}")
    lines += ["", "### Steps", ""]
    lines += [f"{n}. {step}" for n, step in enumerate(case["steps"], 1)]
    lines += ["", "### Expected result", "", case["expected"], ""]
    return "\n".join(lines)


def public_text(text: str) -> str:
    """The published view of one case file (testomat.io, rubric judge): harness-only field lines and the
    generic Pass/Fail line removed, the Basis marked when the case rests on an assumption. Anything else in
    the file (headings, tags, steps, expected result, tables) stays as written."""
    lines = str(text).splitlines()
    assumption = any((m := FIELD.match(line.strip())) and m.group("label").lower() == "assumption" for line in lines)
    out: list[str] = []
    for line in lines:
        match = FIELD.match(line.strip())
        key = LABEL_TO_KEY.get(match.group("label").lower()) if match else None
        if key and key not in PUBLIC_FIELDS:
            continue
        if key == "basis" and assumption and "assumption" not in line.lower():
            line = line.rstrip() + ASSUMPTION_NOTE
        if PASS_LINE.match(line.strip()):
            continue
        if not line.strip() and out and not out[-1].strip():
            continue
        out.append(line)
    while out and not out[-1].strip():
        out.pop()
    return "\n".join(out) + "\n"


def parse(text: str, case_id: str | None = None) -> dict:
    """Parse one case file back into plan-like fields (used for indexing and change detection)."""
    suite = re.search(r"^# (.+)$", text, re.M)
    title = re.search(r"^## (.+)$", text, re.M)
    if not suite or not title:
        raise HarnessError(f"{case_id or 'case'}: missing '# <suite>' or '## <title>' heading")
    meta_block = re.search(r"<!-- test\n(.*?)\n-->", text, re.S)
    meta = dict(re.findall(r"^(\w+):\s*(.*)$", meta_block.group(1), re.M)) if meta_block else {}
    case = {"id": case_id, "suite": suite.group(1).strip(), "title": title.group(1).strip(),
            "priority": PRIORITY_BACK.get(meta.get("priority", "normal"), "P1"),
            "labels": [t.strip() for t in meta.get("tags", "").split(",") if t.strip()]}
    for line in text.splitlines():
        match = FIELD.match(line.strip())
        if match and match.group("label").lower() in LABEL_TO_KEY:
            key = LABEL_TO_KEY[match.group("label").lower()]
            value = match.group("value").strip()
            case[key] = [v.strip() for v in value.split(",")] if key == "platforms" else (True if key == "assumption" else value)
    steps = re.search(r"^### Steps\n(.*?)(?=^### |\Z)", text, re.M | re.S)
    case["steps"] = [re.sub(r"^\d+\.\s*", "", s).strip() for s in (steps.group(1).strip().splitlines() if steps else []) if s.strip()]
    expected = re.search(r"^### Expected result\n(.*?)(?=^\*\*Pass:\*\*|^### |\Z)", text, re.M | re.S)
    case["expected"] = expected.group(1).strip() if expected else ""
    return case


def write_case(folder: Path, case: dict) -> Path:
    if not CASE_ID.match(case.get("id", "")):
        raise HarnessError(f"Case ID {case.get('id')!r} is not a local ID L-<hex>")
    target = Path(folder) / "testcases" / slug(case["suite"]) / f"{case['id']}.test.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(target, render(case), 0o644)
    return target


def load_all(folder: Path) -> dict[str, dict]:
    found = {}
    for path in sorted((Path(folder) / "testcases").glob("*/*.test.md")):
        case_id = path.name.removesuffix(".test.md")
        if CASE_ID.match(case_id):
            found[case_id] = dict(parse(path.read_text(encoding="utf-8"), case_id), path=str(path))
    return found


def index(root: Path, db: Path) -> int:
    """Load project case metadata into the database table testcases (counts and coverage queries)."""
    cases = load_all(root)
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("DELETE FROM testcases")
        conn.executemany(
            "INSERT INTO testcases(id, suite, title, priority, labels, platforms, automation_status, basis) VALUES (?,?,?,?,?,?,?,?)",
            [(c["id"], c["suite"], c["title"], c.get("priority"), json.dumps(c.get("labels", [])), json.dumps(c.get("platforms", [])),
              c.get("automation") or "none", c.get("basis")) for c in cases.values()])
    return len(cases)
