"""Requirements registry: the test oracle (rule 58), written only by `qa.py state` (rule 61).

Requirements proposes entries as `proposals/requirements-<KEY>.json` (kind `requirements`, payload = a
registry document). `qa.py state merge` validates it and keeps it pending in the run (`requirements-pending/`,
its sha256 recorded in run.json). The tester accepts the pending entries together with the plan (gate 4)
or after a review (`qa.py state accept-requirements`); only then `requirements/<KEY>.json` changes:
- IDs never change and entries never disappear: a removed or superseded entry gets a status;
- a changed text bumps `version`; `updated_at` is the date of the last change; git keeps the history;
- every status change lists the cases based on that ID with their latest results (`affected_by_requirement`),
  which go to the change list of the task (rule 35).
A generated Markdown view `requirements/<KEY>.md` is for the tester.
"""
from __future__ import annotations

import contextlib
import json
import re
import sqlite3
from pathlib import Path

from scripts import qa_db
from scripts.common import ROOT, HarnessError, iso, read_json, sha256_text, write_text_atomic, dumps
from scripts.jsonschema_lite import validate

SCHEMA = "config/requirements.schema.json"
FOLDER = "requirements"
REQ_ID = re.compile(r"^([A-Z][A-Z0-9_]*-[1-9][0-9]*-AC[1-9][0-9]*|[A-Z0-9][A-Z0-9_-]*-R[1-9][0-9]*)$")


def check(document: dict, root: Path = ROOT, label: str = "requirements") -> None:
    errors = validate(document, read_json(Path(root) / SCHEMA))
    ids = [r.get("id") for r in document.get("requirements", [])]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        errors.append(f"duplicate IDs: {', '.join(duplicates)}")
    key = document.get("source_key", "")
    for req in document.get("requirements", []):
        if document.get("source_type") == "ticket" and not str(req.get("id", "")).startswith(f"{key}-AC"):
            errors.append(f"{req.get('id')}: ticket requirements are named {key}-AC<n>")
        if req.get("superseded_by") and not REQ_ID.match(req["superseded_by"]):
            errors.append(f"{req.get('id')}: superseded_by {req['superseded_by']!r} is not a requirement ID")
    errors += reference_errors(document, root)
    if errors:
        raise HarnessError(f"{label} is invalid:\n  " + "\n  ".join(errors[:20]))


def reference_errors(document: dict, root: Path = ROOT) -> list[str]:
    """Rule 58, reference behaviour: the referring requirement exists and is accepted, and every code citation resolves
    in the application repository (when there is one)."""
    from scripts import validate_citations
    errors, here = [], {r.get("id"): r for r in document.get("requirements", [])}
    referenced = [r for r in document.get("requirements", []) if r.get("reference")]
    if not referenced:
        return []
    known = {**all_requirements(root), **here}
    app_repo = validate_citations.default_app_repo(root)
    for req in referenced:
        ref = req["reference"]
        basis = known.get(ref.get("requirement"))
        if ref.get("requirement") == req.get("id"):
            errors.append(f"{req['id']}: a requirement cannot be its own reference")
        elif basis is None or basis.get("status") != "accepted":
            errors.append(f"{req['id']}: reference {ref.get('requirement')} is not an accepted requirement")
        if app_repo is None:
            continue
        for citation in ref.get("code", []):
            match = validate_citations.CODE_REF.fullmatch(citation)
            problem = validate_citations.check_code_ref(match.group(1), int(match.group(2)), match.group(3), match.group(4),
                                                        app_repo) if match else f"{citation}: not path:line@commit (Symbol)"
            if problem:
                errors.append(f"{req['id']}: {problem}")
    return errors


def path_for(root: Path, key: str) -> Path:
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]*", key):
        raise HarnessError(f"Bad registry key {key!r}")
    return Path(root) / FOLDER / f"{key}.json"


def load(root: Path, key: str) -> dict | None:
    path = path_for(root, key)
    return read_json(path) if path.is_file() else None


def all_requirements(root: Path) -> dict[str, dict]:
    found = {}
    for path in sorted((Path(root) / FOLDER).glob("*.json")):
        for req in read_json(path).get("requirements", []):
            found[req["id"]] = req
    return found


def merge_documents(current: dict | None, proposed: dict, today: str) -> tuple[dict, list[dict]]:
    """Apply a proposed document to the current registry file. Returns the new document and the changes."""
    if current is None:
        current = {"schema_version": 1, "source_key": proposed["source_key"], "source_type": proposed["source_type"], "requirements": []}
    by_id = {r["id"]: r for r in current["requirements"]}
    changes = []
    for new in proposed["requirements"]:
        old = by_id.get(new["id"])
        entry = dict(new, updated_at=today)
        if old is None:
            entry.setdefault("version", 1)
            current["requirements"].append(entry)
            changes.append({"id": new["id"], "change": "added", "status": entry["status"]})
            continue
        previous = dict(old)
        text_changed = previous.get("text") != new.get("text")
        status_changed = previous.get("status") != new.get("status")
        if not text_changed and not status_changed and previous.get("approved_by") == new.get("approved_by"):
            continue
        entry["version"] = previous.get("version", 1) + (1 if text_changed else 0)
        old.clear()
        old.update(entry)
        changes.append({"id": new["id"], "change": "text" if text_changed else "status" if status_changed else "approval",
                        "status": entry["status"], "previous_status": previous.get("status")})
    current["requirements"].sort(key=lambda r: [int(n) if n.isdigit() else n for n in re.split(r"(\d+)", r["id"])])
    return current, changes


def render(document: dict) -> str:
    lines = [f"# Requirements: {document['source_key']}", "", "Generated from the registry by qa.py; do not edit. "
             "The registry is the test oracle (rule 58).", "",
             "| ID | Status | Requirement | Source | Approved by | Updated |", "| --- | --- | --- | --- | --- | --- |"]
    for req in document["requirements"]:
        approved = req.get("approved_by") or {}
        status = req["status"] + (f" → {req['superseded_by']}" if req.get("superseded_by") else "")
        if req.get("question"):
            status += f" (question to {req['question']['addressee']}: {req['question']['text']})"
        if req.get("reference"):
            status += f" (as {req['reference']['requirement']}: {'; '.join(req['reference']['code'])})"
        text = req["text"].replace("|", "\\|").replace("\n", " ")
        source = f"\"{req['source']['quote'][:80]}\" ({req['source']['location']})".replace("|", "\\|")
        lines.append(f"| {req['id']} v{req.get('version', 1)} | {status} | {text} | {source} | "
                     f"{approved.get('person', '-')} {approved.get('link', '')} | {req['updated_at']} |")
    return "\n".join(lines) + "\n"


def write(root: Path, document: dict) -> Path:
    check(document, root, f"requirements/{document['source_key']}.json")
    path = path_for(root, document["source_key"])
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, dumps(document), 0o644)
    write_text_atomic(path.with_suffix(".md"), render(document), 0o644)
    return path


def affected(root: Path, requirement_id: str) -> list[dict]:
    """Cases based on a requirement with their latest results: the database index, project case files, run plans."""
    from scripts import testcase_files
    found: dict[str, dict] = {}
    db = qa_db.db_path(root)
    if db.is_file():
        with contextlib.closing(sqlite3.connect(db)) as conn:
            text, _ = qa_db.load_query(root, "affected_by_requirement")
            for row in conn.execute(qa_db.check_sql(text), {"requirement_id": requirement_id}).fetchall():
                found.setdefault(row[0], {"case_id": row[0], "title": row[1], "results": []})
                if row[2]:
                    found[row[0]]["results"].append({"platform": row[2], "status": row[3], "build": row[4], "at": row[5]})
    for case in testcase_files.load_all(root).values():
        if case.get("basis") == requirement_id:
            found.setdefault(case["id"], {"case_id": case["id"], "title": case["title"], "results": []})
    return sorted(found.values(), key=lambda c: c["case_id"])


def apply_pending(root: Path, pending: list[Path], today: str | None = None) -> dict:
    """Write accepted pending documents to the registry; return changes with the affected cases."""
    today = today or iso()[:10]
    report = {"files": [], "changes": []}
    for path in pending:
        proposed = read_json(path)
        check(proposed, root, path.name)
        merged, changes = merge_documents(load(root, proposed["source_key"]), proposed, today)
        report["files"].append(str(write(root, merged)))
        for change in changes:
            if change["change"] != "added":
                change["affected_cases"] = affected(root, change["id"])
            report["changes"].append(change)
    return report


def pending_sha(path: Path) -> str:
    return sha256_text(Path(path).read_text(encoding="utf-8"))


def changes_markdown(report: dict) -> str:
    lines = ["# Requirements registry changes", ""]
    for change in report["changes"]:
        lines.append(f"- {change['id']}: {change['change']} ({change.get('previous_status', '-')} -> {change['status']})")
        for case in change.get("affected_cases", []):
            results = "; ".join(f"{r['platform']} {r['status']} on {r['build']}" for r in case["results"]) or "no results yet"
            lines.append(f"  - affected case {case['case_id']} {case['title']}: {results}")
    return "\n".join(lines) + "\n"
