"""HTML run report ("handoff gallery"): four linked pages per report version (brief section 12, gate 11).

`generate` reads a run folder without a model and writes the next report version `report-vNN/` (v01, v02, ...)
next to the earlier ones, which it never changes:

- `index.html` (Coverage): the overall verdict of run-results.json ("not computed" without one), status by
  platform and by requirement, P0 status, estimated and actual time (rule 16), the "Executed by" share (labels from
  config/statuses.json; `tester` shows the profile's tester.name when set) and the context rows with their
  verification status;
- `results.html` (Requirement and extended results): requirement and extended results reported separately (rule 3),
  one row per case and platform with status, executor, checked scope (a ui+state case without a passed state check
  is "UI only", rule 59), data mode (Mocked FE marked, rule 4), build, retest and import lineage, defects and
  evidence (images as thumbnails, recordings as players, text as links);
- `open.html` (Open points): every FAIL, BLOCKED, INCONCLUSIVE and NOT_RUN row with its reason and what unblocks
  it, the "Open risks" of run-results.json verbatim (rule 21, "None recorded" when empty), limitations and the
  clarification questions of clarification-questions.md;
- `accepted.html` (Known and accepted): findings the tester rejected for this issue (docs/rejected-findings.jsonl;
  rule 17: never in the Jira comment) and the acceptances of risk-acceptance.json. Risk acceptance never changes a
  status: every page shows the statuses of run-results.json as they are.

Each version has its own `attachment-manifest.json`: every evidence file the report links (path relative to the run
folder, SHA-256, `sanitized: true`: text was scanned clean here, images and recordings were masked at capture and
are not scanned, so review them visually) and the hashes of the inputs, so the check sees a stale report.

Inputs are data, never HTML: every value is escaped and the pages carry a Content Security Policy without scripts.
Generation is refused (HarnessError) when delivered data or a text evidence file contains a possible secret, a local
absolute path or a test account identifier, when an evidence path leaves the run folder (absolute, "..", a symlink
out) or names a private file, and for evidence types the report cannot show. Missing evidence files do not stop
generation: they are marked on the page and the check fails. Imported rows (`imported_from`) link to the parent
run's report instead of copying its evidence. Labels: config/report-labels.json with the profile's overrides.

Usage: python3 scripts/handoff_gallery.py <run folder> [--rejected docs/rejected-findings.jsonl]
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path, PurePosixPath
from urllib.parse import quote

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import account_mask, profile as profile_mod, sanitize, state  # noqa: E402
from scripts.common import ROOT, HarnessError, dumps, iso, read_json, sha256_text, write_text_atomic  # noqa: E402

LABELS = "config/report-labels.json"
STATUSES = "config/statuses.json"
REJECTED = "docs/rejected-findings.jsonl"
CLARIFICATIONS = "clarification-questions.md"
MANIFEST = "attachment-manifest.json"
STYLES = Path(__file__).with_name("handoff_gallery.css")
PAGES = (("index.html", "coverage"), ("results.html", "results"), ("open.html", "open_points"),
         ("accepted.html", "known_and_accepted"))
VERSION_DIR = re.compile(r"^report-v(\d{2,})$")
STATUS_ORDER = ("PASS", "FAIL", "BLOCKED", "INCONCLUSIVE", "NOT_RUN", "NOT_APPLICABLE")
OPEN_STATUSES = ("FAIL", "BLOCKED", "INCONCLUSIVE", "NOT_RUN")
EXECUTED = {"PASS", "FAIL", "BLOCKED", "INCONCLUSIVE"}
PLATFORMS = {"ios": "iOS", "android": "Android", "web": "Web", "api": "API"}
# Keys a project may also set through the profile's validator_labels (the words other validators look for).
PROFILE_LABEL_KEYS = ("open_risks", "executed_by", "known_and_accepted", "requirement_failure", "extended_failure", "mocked_fe")
IMAGE = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
VIDEO = {".mp4", ".webm", ".mov"}
TEXT = {".json", ".jsonl", ".md", ".txt", ".csv", ".tsv", ".log", ".har", ".xml", ".ips", ".yaml", ".yml"}
MAX_SCAN_BYTES = 5_000_000
EVIDENCE_TYPES = {"screenshots": "Screenshot", "recordings": "Recording", "a11y": "Accessibility tree",
                  "junit": "JUnit report", "state-checks": "State check", "artifacts": "Collected artifact",
                  "logs": "Log", "payloads": "Payload", "traces": "Trace", "proxy": "Proxy export"}
PRIVATE_FILES = {"run.json", "run-results.json", "usage.json", "created-records.jsonl"}
UNSAFE_PATH = re.compile(r"[\\:?#%\x00-\x1f]")
RUN_ID = re.compile(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{4}")
# Secrets: the original handoff gate (header and JSON keys) plus the token shapes of scripts/sanitize.py.
SECRETS = [re.compile(r'authorization["\s]*:\s*"?(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]{16,}|set-cookie["\s]*:|'
                      r'client_secret["\s]*[=:]|\b(?:access|refresh|id)_token["\s]*[:=]\s*"?[A-Za-z0-9._~+/-]{20,}', re.I)]
SECRETS += [pattern for name, pattern in sanitize.PATTERNS if name in {"private_key", "jwt", "url_credentials", "known_token"}]
# private/ and tmp/ are also run folder names, so only a leading /private/ or /tmp/ counts; user and volume roots
# stay blocked anywhere in a path.
LOCAL = re.compile(r"file://|~/|/(?:Users|home|Volumes|var/folders)/|(?<![\w-])/(?:private|tmp)/|(?<![A-Za-z])[A-Za-z]:\\|\\\\")
CSP = ("default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'; base-uri 'none'; "
       "form-action 'none'")


# --- labels and configuration ----------------------------------------------------------------------

def load_labels(root: Path = ROOT, data: dict | None = None) -> dict[str, str]:
    """Report labels: config/report-labels.json, then the profile's validator_labels for the shared keys, then the
    profile's report_labels (unknown keys are refused: a typo would otherwise fail silently)."""
    root = Path(root)
    labels = dict(read_json(root / LABELS)["labels"])
    data = profile_mod.load(root, require_project=False) if data is None else data
    for key, value in (data.get("validator_labels") or {}).items():
        if key in PROFILE_LABEL_KEYS and isinstance(value, str) and value.strip():
            labels[key] = value
    overrides = data.get("report_labels") or {}
    if not isinstance(overrides, dict):
        raise HarnessError("report_labels in the profile must be an object of label: text")
    unknown = sorted(set(overrides) - set(labels))
    if unknown:
        raise HarnessError(f"report_labels: unknown label(s) {', '.join(unknown)}; the keys are listed in {LABELS}")
    for key, value in overrides.items():
        if not isinstance(value, str) or not value.strip():
            raise HarnessError(f"report_labels.{key} must be a non-empty string")
        labels[key] = value
    return labels


def executed_by_labels(root: Path, data: dict) -> dict[str, str]:
    labels = dict(read_json(Path(root) / STATUSES).get("executed_by_labels") or {})
    name = str((data.get("tester") or {}).get("name") or "").strip()
    labels["tester"] = name or re.sub(r"\s*\(.*\)\s*$", "", labels.get("tester") or "") or "Tester"
    return labels


def rejected_findings(path: Path, issue: str | None, run_id: str) -> list[dict]:
    """Records of docs/rejected-findings.jsonl for this run's issue (or run); a missing file means none."""
    path = Path(path)
    if not path.is_file():
        return []
    found = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise HarnessError(f"{path.name} line {number}: invalid JSON ({exc.msg})") from None
        if isinstance(record, dict) and ((issue and record.get("issue") == issue) or record.get("run_id") == run_id):
            found.append(record)
    return found


def finding_text(record: dict) -> str:
    for key in ("title", "finding", "summary", "description", "text"):
        if isinstance(record.get(key), str) and record[key].strip():
            return record[key].strip()
    return str(record.get("fingerprint") or record.get("id") or "")


# --- versions, paths and scanning ------------------------------------------------------------------

def report_versions(run_dir: Path) -> list[str]:
    """Report folders of a run, oldest first (symlinks are never report folders)."""
    run_dir = Path(run_dir)
    found = []
    for child in run_dir.iterdir() if run_dir.is_dir() else []:
        match = VERSION_DIR.match(child.name)
        if match and child.is_dir() and not child.is_symlink():
            found.append((int(match.group(1)), child.name))
    return [name for _, name in sorted(found)]


def version_dir(run_dir: Path, version: str | int | None = None) -> Path | None:
    """The folder of a report version ('v03', '3' or 'report-v03'); the latest when version is None."""
    run_dir = Path(run_dir)
    versions = report_versions(run_dir)
    if version is None:
        return run_dir / versions[-1] if versions else None
    match = re.fullmatch(r"(?:report-)?v?(\d+)", str(version).strip())
    if not match:
        raise HarnessError(f"Unknown report version {version!r}: use vNN, for example v02")
    name = f"report-v{int(match.group(1)):02d}"
    return run_dir / name if name in versions else None


def next_version(run_dir: Path) -> str:
    versions = report_versions(run_dir)
    number = int(VERSION_DIR.match(versions[-1]).group(1)) + 1 if versions else 1
    return f"report-v{number:02d}"


def evidence_path(run_dir: Path, relative) -> Path:
    """An evidence file inside the run folder: a plain relative path, no '..', not private, no symlink out."""
    if (not isinstance(relative, str) or not relative.strip() or UNSAFE_PATH.search(relative)
            or PurePosixPath(relative).is_absolute() or any(part in {"", ".", ".."} for part in relative.split("/"))):
        raise HarnessError(f"Evidence path {relative!r} must be a plain path relative to the run folder "
                           "(no '..', no absolute path, no ':', '?', '#', '%' or backslash)")
    parts = relative.split("/")
    if (parts[0] == "private" or "local-overrides" in parts or parts[:2] == ["source", "raw"] or relative in PRIVATE_FILES
            or any(p.startswith(".") for p in parts) or PurePosixPath(relative).suffix.lower() == ".mitm"):
        raise HarnessError(f"Evidence {relative} is a private run file and is never delivered")
    run_dir = Path(run_dir).resolve()
    path = run_dir / relative
    if not path.resolve().is_relative_to(run_dir):
        raise HarnessError(f"Evidence {relative} is a symlink that leaves the run folder")
    return path


def evidence_kind(relative: str) -> str:
    suffix = PurePosixPath(relative).suffix.lower()
    return "image" if suffix in IMAGE else "video" if suffix in VIDEO else "text" if suffix in TEXT else "other"


def evidence_type(relative: str) -> str:
    kind = evidence_kind(relative)
    return EVIDENCE_TYPES.get(relative.split("/")[0]) or {"image": "Image", "video": "Recording"}.get(kind, "Text")


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def local_strings(root: Path, run_dir: Path) -> tuple[str, ...]:
    """Absolute paths of this machine that must never reach delivered text (besides the LOCAL patterns)."""
    values = {str(Path(root).resolve()), str(Path(run_dir).resolve()), str(Path.home())}
    return tuple(sorted(v for v in values if len(v) > 4))


def scan_text(text: str, extra: tuple[str, ...] = (), accounts: list[dict] | None = None) -> list[str]:
    """What the text must not deliver, by kind (never the matched value)."""
    found = []
    if any(pattern.search(text) for pattern in SECRETS):
        found.append("a possible secret")
    if LOCAL.search(text) or any(value in text for value in extra):
        found.append("a local absolute path")
    if accounts and account_mask.contains(text, accounts):
        found.append("a test account identifier")
    return found


def _inside_run(run_dir: Path, name: str) -> Path | None:
    path = Path(run_dir) / name
    if not path.is_file():
        return None
    if not path.resolve().is_relative_to(Path(run_dir).resolve()):
        raise HarnessError(f"{name} is a symlink that leaves the run folder")
    return path


def input_hashes(run_dir: Path, rejected: list[dict]) -> dict[str, str | None]:
    """Hashes of what a report is generated from; the check compares them to see a stale report."""
    hashes = {}
    for name in ("run-results.json", "risk-acceptance.json", "plan.json", CLARIFICATIONS):
        path = Path(run_dir) / name
        hashes[name] = file_sha256(path) if path.is_file() else None
    hashes["rejected-findings"] = sha256_text(json.dumps(rejected, sort_keys=True, ensure_ascii=False))
    return hashes


# --- model -----------------------------------------------------------------------------------------

def row_key(row: dict) -> str:
    return f"{row['id']}:{row['platform']}"


def row_anchor(case_id: str, platform: str) -> str:
    return f"row-{case_id}-{platform}"


def _row_order(row: dict) -> tuple:
    return row["id"], list(PLATFORMS).index(row["platform"]) if row["platform"] in PLATFORMS else 9


def _check_file(path: Path, relative: str, kind: str, accounts: list[dict], extra: tuple[str, ...]) -> str:
    if kind != "text":
        return "binary: masked at capture (scripts/account_mask.py), not scanned here; review it visually before attaching"
    if path.stat().st_size > MAX_SCAN_BYTES:
        raise HarnessError(f"Evidence {relative} is larger than the 5 MB safety scan; keep a smaller sanitized export")
    found = scan_text(path.read_text(encoding="utf-8", errors="replace"), extra, accounts)
    if found:
        raise HarnessError(f"Evidence {relative} contains {' and '.join(found)}; sanitize it (qa.py mask-accounts for "
                           "account identifiers) and generate the report again")
    return "text scanned: no secret, local path or test account identifier"


def collect_evidence(run_dir: Path, rows: list[dict], accounts: list[dict], extra: tuple[str, ...]) -> dict[str, dict]:
    """Evidence of the non-imported rows by path: kind, presence, hash, sanitization note and the rows citing it."""
    entries: dict[str, dict] = {}
    for row in rows:
        if row.get("imported_from"):
            continue  # its evidence stays in the parent run (brief section 7)
        for relative in dict.fromkeys(row.get("evidence") or []):
            entry = entries.get(relative)
            if entry is None and evidence_path(run_dir, relative).is_dir():
                # a tool's output folder (Maestro debug output): listed by name, its files are never delivered
                entry = entries[relative] = {"path": relative, "kind": "folder", "exists": True, "rows": []}
            if entry is None:
                path = evidence_path(run_dir, relative)
                kind = evidence_kind(relative)
                if kind == "other":
                    raise HarnessError(f"Evidence {relative}: the report shows images ({', '.join(sorted(IMAGE))}), "
                                       f"recordings ({', '.join(sorted(VIDEO))}) and text ({', '.join(sorted(TEXT))}); "
                                       "export a supported format")
                entry = {"path": relative, "kind": kind, "exists": path.is_file() and path.stat().st_size > 0, "rows": []}
                if entry["exists"]:
                    entry.update(sha256=file_sha256(path), bytes=path.stat().st_size,
                                 sanitization=_check_file(path, relative, kind, accounts, extra))
                entries[relative] = entry
            entry["rows"].append(row)
    return entries


def exploration_sessions(run_dir: Path) -> list[dict]:
    """The merged charter sessions (exploration/CH-<n>-<platform>.json, build step 7), in file order."""
    folder = Path(run_dir) / "exploration"
    sessions = []
    for path in sorted(folder.glob("CH-*.json")) if folder.is_dir() else []:
        try:
            data = read_json(path)
        except (HarnessError, OSError):
            continue
        if isinstance(data, dict) and isinstance(data.get("id"), str) and data.get("platform") in PLATFORMS:
            sessions.append(data)
    return sessions


def exploration_rows(sessions: list[dict]) -> list[dict]:
    """A session's evidence as a row of the attachment manifest (CH-<n> on its platform): the step 7 demo's comment had
    no attachment because the manifest listed only case evidence. A file the report cannot show is left out here; the
    case rows still refuse one."""
    rows = []
    for session in sessions:
        items = [i for i in (session.get("hypotheses") or []) + (session.get("findings") or []) if isinstance(i, dict)]
        evidence = [str(x) for i in items for x in i.get("evidence") or [] if evidence_kind(str(x)) != "other"]
        rows.append({"id": session["id"], "platform": session["platform"], "evidence": list(dict.fromkeys(evidence))})
    return rows


def unblock_notes(run_dir: Path) -> dict[tuple[str, str], str]:
    """What unblocks a case, from the executor results (run-results.json does not keep `unblock`)."""
    found: list[tuple[int, str, dict]] = []
    for path in sorted((Path(run_dir) / "results").glob("*.json")):
        try:
            data = read_json(path)
        except (HarnessError, OSError):
            continue
        if isinstance(data, dict) and isinstance(data.get("cases"), list):
            batch = data.get("batch") if isinstance(data.get("batch"), int) else 0
            found.append((batch, path.name, data))
    notes = {}
    for _, _, data in sorted(found, key=lambda item: item[:2]):
        for case in data["cases"]:
            if isinstance(case, dict) and isinstance(case.get("unblock"), str) and case["unblock"].strip():
                notes[(case.get("id"), data.get("platform"))] = case["unblock"]
    return notes


def parent_report(run_dir: Path, parent_id: str) -> tuple[str, Path] | None:
    """(href from a report folder, file) of the latest results.html of a parent run in the same issue folder."""
    if not RUN_ID.fullmatch(parent_id or ""):
        return None
    run_dir = Path(run_dir).resolve()
    base = run_dir.parent
    for candidate in sorted(base.iterdir()):
        if candidate == run_dir or not candidate.is_dir() or not (candidate.name == parent_id or candidate.name.endswith("_" + parent_id)):
            continue
        if not candidate.resolve().is_relative_to(base):
            continue
        versions = report_versions(candidate)
        if versions:
            return f"../../{candidate.name}/{versions[-1]}/results.html", candidate / versions[-1] / "results.html"
    return None


def build_model(run_dir: Path, root: Path = ROOT, rejected: Path | None = None) -> dict:
    root = Path(root)
    run_dir = Path(run_dir).resolve()
    if not (run_dir / "run-results.json").is_file():
        raise HarnessError(f"{run_dir.name}: run-results.json is missing; this is not a run folder")
    results = state.load(run_dir, "run-results.json", root)
    risk = (state.load(run_dir, "risk-acceptance.json", root) if (run_dir / "risk-acceptance.json").is_file()
            else {"acceptances": []})
    plan_path = _inside_run(run_dir, "plan.json")
    plan = read_json(plan_path) if plan_path else {}
    data = profile_mod.load(root, require_project=False)
    records = rejected_findings(Path(rejected) if rejected else root / REJECTED, results.get("issue"), results["run_id"])
    clarification = _inside_run(run_dir, CLARIFICATIONS)
    accounts = account_mask.load(root)
    extra = local_strings(root, run_dir)
    rows = sorted(results["scenarios"], key=_row_order)
    sessions = exploration_sessions(run_dir)
    language = data.get("artifact_language") or "en"
    return {
        "root": root, "run_dir": run_dir, "results": results, "rows": rows, "risk": risk.get("acceptances") or [],
        "priorities": {c.get("id"): c.get("priority") for c in plan.get("cases") or [] if isinstance(c, dict)},
        "plan": plan, "labels": load_labels(root, data), "executors": executed_by_labels(root, data),
        "rejected": records, "clarifications": clarification.read_text(encoding="utf-8") if clarification else None,
        "accounts": accounts, "extra": extra, "evidence": collect_evidence(run_dir, rows + exploration_rows(sessions), accounts, extra),
        "exploration": sessions,
        "unblock": unblock_notes(run_dir), "inputs": input_hashes(run_dir, records), "version": next_version(run_dir),
        "generated_at": iso(), "lang": language if re.fullmatch(r"[a-z]{2}(-[A-Z]{2})?", language) else "en",
        "parents": {},
    }


# --- rendering helpers -----------------------------------------------------------------------------

def e(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def badge(status: str) -> str:
    return f'<span class="badge status-{e(status)}">{e(status)}</span>'


def table(headers: list[str], rows: list[str]) -> str:
    head = "".join(f'<th scope="col">{e(h)}</th>' for h in headers)
    return f'<div class="table-wrap"><table><thead><tr>{head}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'


def empty(text: str) -> str:
    return f'<p class="empty">{e(text)}</p>'


def priority(model: dict, row: dict) -> str | None:
    return row.get("priority") or model["priorities"].get(row["id"])


def platform_name(platform: str) -> str:
    return PLATFORMS.get(platform, platform)


def checked_scope(row: dict, labels: dict) -> tuple[str, bool]:
    """Rule 59: a ui+state case without a passed state check covers the UI only."""
    declared = row.get("assertion_scope")
    scope = row.get("checked_scope") or declared
    if declared == "ui+state" and (scope != "ui+state" or (row.get("state_check") or {}).get("status") != "PASS"):
        return labels["ui_only"], True
    return (labels["scope_ui_state"] if scope == "ui+state" else labels["scope_ui"]), False


def failure_kind(rows: list[dict], labels: dict) -> str:
    requirement = any(r["status"] == "FAIL" and r["classification"] == "requirement" for r in rows)
    extended = any(r["status"] == "FAIL" and r["classification"] == "extended" for r in rows)
    if requirement and extended:
        return labels["both_failures"]
    return labels["requirement_failure"] if requirement else labels["extended_failure"] if extended else ""


def _parent_link(model: dict, parent_id: str, case_id: str, platform: str) -> str:
    labels = model["labels"]
    if parent_id not in model["parents"]:
        model["parents"][parent_id] = parent_report(model["run_dir"], parent_id)
    found = model["parents"][parent_id]
    if not found:
        return f'<small class="muted">{e(labels["parent_report_missing"])}</small>'
    url = quote(found[0], safe="/") + "#" + quote(row_anchor(case_id, platform), safe="")
    return f'<a data-parent-report href="{e(url)}">{e(labels["parent_report"])}</a>'


def lineage(model: dict, row: dict) -> str:
    labels, parts = model["labels"], []
    if row.get("retest_of"):
        parts.append(f'{e(labels["retest_of"])} {e(row["retest_of"])}')
    if row.get("retest_parent"):
        parent, case_id, platform = row["retest_parent"].split(":")
        parts.append(f'{e(labels["retest_parent"])} {e(row["retest_parent"])} {_parent_link(model, parent, case_id, platform)}')
    if row.get("imported_from"):
        parts.append(f'{e(labels["imported_from"])} {e(row["imported_from"])} '
                     f'{_parent_link(model, row["imported_from"], row["id"], row["platform"])}')
    return "<br>".join(parts) or "—"


def evidence_cell(model: dict, row: dict) -> str:
    labels = model["labels"]
    if row.get("imported_from"):
        return f'<span class="muted">{e(labels["evidence_in_parent"])}</span>'
    items = []
    for relative in dict.fromkeys(row.get("evidence") or []):
        entry, name = model["evidence"][relative], PurePosixPath(relative).name
        if entry["kind"] == "folder":
            items.append(f'<span class="muted" data-folder-evidence="{e(relative)}">{e(name)}/ · '
                         f'{e(labels["folder_not_attached"])}</span>')
            continue
        if not entry["exists"]:
            items.append(f'<span class="missing" data-missing-evidence="{e(relative)}">{e(name)} · {e(labels["missing"])}</span>')
            continue
        url = e("../" + quote(relative, safe="/"))
        alt = e(f"{evidence_type(relative)} of {row['id']} on {platform_name(row['platform'])}")
        if entry["kind"] == "image":
            items.append(f'<a data-evidence href="{url}"><img data-evidence loading="lazy" src="{url}" alt="{alt}"></a>')
        elif entry["kind"] == "video":
            # The media fragment paints the opening frame; a paused clip otherwise looks like missing evidence.
            items.append(f'<video data-evidence controls preload="metadata" playsinline aria-label="{alt}" src="{url}#t=0.1">'
                         f'</video><a data-evidence class="file" href="{url}">{e(name)}</a>')
        else:
            items.append(f'<a data-evidence class="file" href="{url}">{e(name)}</a>')
    return f'<div class="evidence">{"".join(items)}</div>' if items else "—"


def row_details(labels: dict, row: dict) -> str:
    items = [(labels[key], row[key]) for key in ("source", "expected", "observed", "reason") if row.get(key)]
    check = row.get("state_check")
    if check:
        items.append((labels["state_check"], check["status"] + (f" · {check['reason']}" if check.get("reason") else "")))
    mock = row.get("mock")
    if isinstance(mock, dict) and mock:
        items.append((labels["mocked_fe"], "; ".join(f"{k}: {v}" for k, v in mock.items() if isinstance(v, (str, int, float)))))
    if not items:
        return ""
    body = "".join(f'<dt>{e(k)}</dt><dd class="verbatim">{e(v)}</dd>' for k, v in items)
    return f'<details><summary>{e(labels["details"])}</summary><dl>{body}</dl></details>'


# --- pages -----------------------------------------------------------------------------------------

def coverage_page(model: dict) -> str:
    labels, results, rows = model["labels"], model["results"], model["rows"]
    verdict = results.get("verdict")
    status = badge(verdict["status"]) if verdict else f'<span class="muted">{e(labels["not_computed"])}</span>'
    parts = [f'<section class="result" id="verdict"><h2>{e(labels["verdict"])}</h2><p class="verdict">{status}</p>']
    if verdict:
        parts.append(f'<p class="meta">{e(labels["computed_at"])} {e(verdict["computed_at"])}</p>')
        if verdict.get("reasons"):
            parts.append(f'<h3>{e(labels["reasons"])}</h3><ul>' + "".join(f"<li>{e(r)}</li>" for r in verdict["reasons"]) + "</ul>")
    failure = failure_kind(rows, labels)
    if failure:
        parts.append(f'<p><strong>{e(failure)}</strong> · <a href="open.html#open-rows">{e(labels["open_points"])}</a></p>')
    parts.append("</section>")

    platforms = [p for p in PLATFORMS if any(r["platform"] == p for r in rows) or p in (verdict or {}).get("platforms", {})]
    headers = [labels["platform"], *STATUS_ORDER] + ([labels["verdict"]] if verdict else [])
    body = []
    zero = '<span class="muted">0</span>'
    for platform in platforms:
        counts = Counter(r["status"] for r in rows if r["platform"] == platform)
        cells = "".join(f"<td>{counts.get(s, 0) or zero}</td>" for s in STATUS_ORDER)
        if verdict:
            found = verdict.get("platforms", {}).get(platform)
            cells += f"<td>{badge(found) if found else e(labels['not_computed'])}</td>"
        body.append(f'<tr><th scope="row">{e(platform_name(platform))}</th>{cells}</tr>')
    parts.append(f'<section id="status-by-platform"><h2>{e(labels["status_by_platform"])}</h2>'
                 + (table(headers, body) if body else empty(labels["none_recorded"])) + "</section>")

    declared = {r["id"]: r for r in results["requirements"]}
    requirement_rows = [r for r in rows if r["classification"] == "requirement"]
    ids = list(declared) + sorted({r["requirement_id"] for r in requirement_rows if r.get("requirement_id")} - set(declared))
    headers = [labels["requirement"], labels["title"], *(platform_name(p) for p in platforms)] + ([labels["verdict"]] if verdict else [])
    body = []
    for rid in ids:
        cells = ""
        for platform in platforms:
            found = [r for r in requirement_rows if r.get("requirement_id") == rid and r["platform"] == platform]
            cells += "<td>" + (" ".join(
                f'<a class="badge status-{e(r["status"])}" href="results.html#{e(row_anchor(r["id"], platform))}" '
                f'title="{e(r["id"])}">{e(r["status"])}</a>' for r in found) or "—") + "</td>"
        if verdict:
            found_status = verdict.get("requirements", {}).get(rid)
            cells += f"<td>{badge(found_status) if found_status else e(labels['not_computed'])}</td>"
        title = declared[rid]["title"] if rid in declared else labels["not_declared"]
        body.append(f'<tr><th scope="row">{e(rid)}</th><td>{e(title)}</td>{cells}</tr>')
    parts.append(f'<section id="status-by-requirement"><h2>{e(labels["status_by_requirement"])}</h2>'
                 + (table(headers, body) if body else empty(labels["none_recorded"])) + "</section>")

    p0 = [r for r in rows if priority(model, r) == "P0"]
    p0_status = badge(verdict["p0"]) if verdict else f'<span class="muted">{e(labels["not_computed"])}</span>'
    p0_rows = [f'<tr><td><a href="results.html#{e(row_anchor(r["id"], r["platform"]))}">{e(r["id"])}</a></td>'
               f'<td>{e(platform_name(r["platform"]))}</td><td>{e(r["title"])}</td><td>{badge(r["status"])}</td></tr>' for r in p0]
    parts.append(f'<section id="p0-status"><h2>{e(labels["p0_status"])}</h2><p class="verdict">{p0_status}</p>'
                 + (table([labels["case"], labels["platform"], labels["title"], labels["status"]], p0_rows) if p0_rows
                    else empty(labels["no_p0"])) + "</section>")

    timing, plan = results["timing"], model["plan"]
    times = [(labels["estimated"], timing["estimated"]), (labels["actual"], timing["actual"])]
    if plan.get("estimate_minutes"):
        basis = f" ({plan['estimate_basis']})" if plan.get("estimate_basis") else ""
        times.append((labels["plan_estimate"], f"{plan['estimate_minutes']} {labels['minutes']}{basis}"))
    minutes = [r["timing"]["minutes"] for r in rows if isinstance((r.get("timing") or {}).get("minutes"), (int, float))
               and not r.get("imported_from")]
    if minutes:
        times.append((labels["case_minutes"], f"{round(sum(minutes), 1)} {labels['minutes']}"))
    parts.append(f'<section id="time"><h2>{e(labels["time"])}</h2><dl class="panel context">'
                 + "".join(f"<div><dt>{e(k)}</dt><dd>{e(v)}</dd></div>" for k, v in times) + "</dl></section>")

    own = [r for r in rows if not r.get("imported_from")]
    totals = Counter(r["executed_by"] for r in own)
    executed = Counter(r["executed_by"] for r in own if r["status"] in EXECUTED)
    done = sum(executed.values())
    order = list(model["executors"]) + sorted(set(totals) - set(model["executors"]))
    share = [f'<tr><th scope="row">{e(model["executors"].get(k, k))}</th><td>{totals[k]}</td><td>{executed[k]}</td>'
             f'<td>{round(100 * executed[k] / done) if done else 0}%</td></tr>' for k in order if totals[k]]
    imported = len(rows) - len(own)
    parts.append(f'<section id="executed-by"><h2>{e(labels["executed_by"])}</h2>'
                 + (table([labels["executed_by"], labels["rows"], labels["executed"], labels["share"]], share) if share
                    else empty(labels["none_recorded"]))
                 + (f'<p class="muted">{e(labels["imported_rows"])}: {imported}</p>' if imported else "") + "</section>")

    context = "".join(f'<div><dt>{e(c["label"])}</dt><dd>{e(c["value"])}<small>{e(c["verification"].replace("_", " "))}</small></dd></div>'
                      for c in results["context"])
    parts.append(f'<section id="context"><h2>{e(labels["context"])}</h2>'
                 + (f'<dl class="panel context">{context}</dl>' if context else empty(labels["none_recorded"])) + "</section>")
    return "".join(parts)


def result_table(model: dict, rows: list[dict]) -> str:
    labels = model["labels"]
    headers = [labels[k] for k in ("case", "platform", "title", "status", "executed_by", "checked_scope", "data_mode",
                                   "build", "lineage", "defects", "evidence")]
    body = []
    for row in rows:
        scope, warning = checked_scope(row, labels)
        scope_html = f'<span class="badge scope-warning">{e(scope)}</span>' if warning else e(scope)
        mode = row["data_mode"]
        mode_html = (f'<span class="badge mock">{e(labels["mocked_fe"] if mode == "Mocked FE" else mode)}</span>'
                     if mode in {"Mocked FE", "Mixed"} else e(mode))
        status = badge(row["status"]) + (f'<small>{e(row["subtype"])}</small>' if row.get("subtype") else "")
        defects = ", ".join(e(d["jira_key"]) for d in row.get("defects") or []) or "—"
        body.append(f'<tr id="{e(row_anchor(row["id"], row["platform"]))}" data-case="{e(row["id"])}" '
                    f'data-platform="{e(row["platform"])}"><td>{e(row["id"])}</td><td>{e(platform_name(row["platform"]))}</td>'
                    f'<td>{e(row["title"])}{row_details(labels, row)}</td><td>{status}</td>'
                    f'<td>{e(model["executors"].get(row["executed_by"], row["executed_by"]))}</td><td>{scope_html}</td>'
                    f'<td>{mode_html}</td><td>{e(row.get("build") or "—")}</td><td>{lineage(model, row)}</td>'
                    f'<td>{defects}</td><td>{evidence_cell(model, row)}</td></tr>')
    return table(headers, body)


def results_page(model: dict) -> str:
    labels, rows = model["labels"], model["rows"]
    declared = {r["id"]: r for r in model["results"]["requirements"]}
    requirement_rows = [r for r in rows if r["classification"] == "requirement"]
    ids = list(declared) + sorted({r["requirement_id"] for r in requirement_rows if r.get("requirement_id")} - set(declared))
    groups, anchors = [], set()
    for rid in ids + [None]:
        members = [r for r in requirement_rows if r.get("requirement_id") == rid]
        if rid is None and not members:
            continue
        anchor = "req-" + (re.sub(r"[^A-Za-z0-9_-]", "-", rid) if rid else "unidentified")
        while anchor in anchors:
            anchor += "-x"
        anchors.add(anchor)
        info = declared.get(rid)
        title = f"{rid} · {info['title']}" if info else f"{rid} · {labels['not_declared']}" if rid else labels["no_requirement"]
        source = f'<p class="muted">{e(labels["source"])}: {e(info["source"])}</p>' if info else ""
        body = result_table(model, members) if members else empty(labels["no_rows"])
        groups.append(f'<section class="result-group" id="{e(anchor)}"><h3>{e(title)}</h3>{source}{body}</section>')
    extended = [r for r in rows if r["classification"] == "extended"]
    return (f'<section id="requirement-results"><h2>{e(labels["requirement_results"])}</h2>'
            + ("".join(groups) or empty(labels["none_recorded"])) + "</section>"
            f'<section id="extended-results"><h2>{e(labels["extended_results"])}</h2>'
            + (result_table(model, extended) if extended else empty(labels["none_recorded"])) + "</section>"
            + exploration_section(model))


def exploration_section(model: dict) -> str:
    """The charter sessions after the case results: hypotheses with their result and evidence, findings (build step 7)."""
    labels, sessions = model["labels"], model.get("exploration") or []
    if not sessions:
        return ""
    parts = [f'<section id="exploration"><h2>{e(labels["exploration"])}</h2><p class="muted">{e(labels["exploration_note"])}</p>']
    for session in sessions:
        base = {"id": session["id"], "platform": session["platform"]}
        minutes = session.get("minutes")
        meta = " · ".join(x for x in (platform_name(session["platform"]),
                                      f'{labels["session_minutes"]} {minutes} {labels["minutes"]}' if minutes is not None else "",
                                      f'{labels["build"]} {session["build"]}' if session.get("build") else "") if x)
        hypotheses = [f'<tr><td class="verbatim">{e(h.get("text"))}</td><td>{e(h.get("result"))}</td>'
                      f'<td class="verbatim">{e(h.get("note") or "—")}</td>'
                      f'<td>{evidence_cell(model, dict(base, evidence=_shown(model, h)))}</td></tr>'
                      for h in session.get("hypotheses") or [] if isinstance(h, dict)]
        findings = [f'<tr><td class="verbatim">{e(f.get("title"))}</td><td class="verbatim">{e(f.get("observed"))}</td>'
                    f'<td class="verbatim">{e(f.get("expected_source") or "—")}</td><td>{e(f.get("severity") or "—")}</td>'
                    f'<td>{evidence_cell(model, dict(base, evidence=_shown(model, f)))}</td></tr>'
                    for f in session.get("findings") or [] if isinstance(f, dict)]
        parts.append(
            f'<section class="result-group" id="{e(row_anchor(session["id"], session["platform"]))}">'
            f'<h3>{e(session["id"])}</h3><p class="muted">{e(meta)}</p>'
            + (table([labels[k] for k in ("hypothesis", "result", "note", "evidence")], hypotheses) if hypotheses else "")
            + (table([labels[k] for k in ("finding", "observed", "source", "severity", "evidence")], findings) if findings
               else f'<p>{e(labels["no_finding"])}</p>')
            + (f'<p class="verbatim"><strong>{e(labels["notes"])}:</strong> {e(session["notes"])}</p>'
               if session.get("notes") else "") + "</section>")
    return "".join(parts) + "</section>"


def _shown(model: dict, item: dict) -> list[str]:
    return [str(x) for x in item.get("evidence") or [] if str(x) in model["evidence"]]


def open_page(model: dict) -> str:
    labels, results = model["labels"], model["results"]
    rows = sorted((r for r in model["rows"] if r["status"] in OPEN_STATUSES),
                  key=lambda r: (OPEN_STATUSES.index(r["status"]), _row_order(r)))
    body = []
    for row in rows:
        unblock = row.get("unblock") or model["unblock"].get((row["id"], row["platform"]))
        if not unblock and row["status"] == "FAIL" and row.get("defects"):
            unblock = f'{labels["fix_and_retest"]}: {", ".join(d["jira_key"] for d in row["defects"])}'
        questions = row.get("open_questions") or []
        unblock_html = (f'<span class="verbatim">{e(unblock)}</span>' if unblock else "") + (
            f'<small>{e(labels["open_questions"])}</small><ul>' + "".join(f"<li>{e(q)}</li>" for q in questions) + "</ul>"
            if questions else "")
        status = badge(row["status"]) + (f'<small>{e(row["subtype"])}</small>' if row.get("subtype") else "")
        body.append(f'<tr><td><a href="results.html#{e(row_anchor(row["id"], row["platform"]))}">{e(row["id"])}</a></td>'
                    f'<td>{e(platform_name(row["platform"]))}</td><td>{e(row["title"])}</td><td>{status}</td>'
                    f'<td class="verbatim">{e(row.get("reason") or labels["not_recorded"])}</td>'
                    f'<td>{unblock_html or e(labels["not_recorded"])}</td></tr>')
    headers = [labels[k] for k in ("case", "platform", "title", "status", "reason", "unblock")]
    parts = [f'<section id="open-rows"><h2>{e(labels["open_rows"])}</h2>'
             + (table(headers, body) if body else empty(labels["none_recorded"])) + "</section>"]
    risks = results["open_risks"]  # rule 21: verbatim, never reworded or dropped
    parts.append(f'<section id="open-risks"><h2>{e(labels["open_risks"])}</h2>'
                 + ('<ul class="risks">' + "".join(f'<li class="verbatim">{e(r)}</li>' for r in risks) + "</ul>" if risks
                    else empty(labels["none_recorded"])) + "</section>")
    limits = results["limitations"]
    parts.append(f'<section id="limitations"><h2>{e(labels["limitations"])}</h2>'
                 + ("<ul>" + "".join(f'<li class="verbatim">{e(x)}</li>' for x in limits) + "</ul>" if limits
                    else empty(labels["none_recorded"])) + "</section>")
    if model["clarifications"] is not None:
        parts.append(f'<section id="clarification-questions"><h2>{e(labels["clarification_questions"])}</h2>'
                     f'<div class="markdown">{e(model["clarifications"])}</div></section>')
    return "".join(parts)


def accepted_page(model: dict) -> str:
    labels = model["labels"]
    findings = []
    for record in model["rejected"]:
        scope = " · ".join(platform_name(str(record[k])) if k == "platform" else str(record[k])
                           for k in ("case", "platform", "area", "file") if record.get(k))
        findings.append(f'<tr><td class="verbatim">{e(finding_text(record))}</td><td>{e(scope or "—")}</td>'
                        f'<td class="verbatim">{e(record.get("reason") or labels["not_recorded"])}</td>'
                        f'<td>{e(record.get("rejected_by") or "—")}</td><td>{e(record.get("rejected_at") or "—")}</td></tr>')
    parts = [f'<section id="rejected-findings"><h2>{e(labels["rejected_findings"])}</h2>'
             + (table([labels[k] for k in ("finding", "scope", "reason", "rejected_by", "when")], findings) if findings
                else empty(labels["none_recorded"])) + "</section>"]
    acceptances = []
    for item in model["risk"]:
        link = item.get("link") or ""
        link_html = (f'<a data-external rel="noreferrer" href="{e(link)}">{e(link)}</a>' if re.match(r"https://\S+$", link)
                     else e(link or "—"))
        acceptances.append(f'<tr><td class="verbatim">{e(item["risk"])}</td><td>{e(", ".join(item["scope"]["cases"]) or "—")}</td>'
                           f'<td>{e(", ".join(platform_name(p) for p in item["scope"]["platforms"]) or "—")}</td>'
                           f'<td>{e(item["accepted_by"])}</td><td>{e(item["accepted_at"])}</td><td>{link_html}</td></tr>')
    parts.append(f'<section id="risk-acceptance"><h2>{e(labels["risk_acceptance"])}</h2>'
                 f'<p class="muted">{e(labels["risk_acceptance_note"])}</p>'
                 + (table([labels[k] for k in ("risk", "cases", "platforms", "accepted_by", "when", "link")], acceptances)
                    if acceptances else empty(labels["none_recorded"])) + "</section>")
    return "".join(parts)


def render(model: dict) -> dict[str, str]:
    labels, results = model["labels"], model["results"]
    bodies = {"index.html": coverage_page(model), "results.html": results_page(model), "open.html": open_page(model),
              "accepted.html": accepted_page(model)}
    css = STYLES.read_text(encoding="utf-8")
    issue = results.get("issue") or results["run_id"]
    title = results.get("issue_title")
    mocked = any(r["data_mode"] in {"Mocked FE", "Mixed"} for r in model["rows"])
    mock_note = (f'<p class="mock-note"><strong>{e(labels["mocked_fe"])}</strong> · {e(labels["mock_note"])}</p>' if mocked else "")
    meta = (f'<p class="meta">{e(labels["run"])} {e(results["run_id"])} · {e(labels["report_version"])} '
            f'{e(model["version"].removeprefix("report-"))} · {e(labels["generated"])} {e(model["generated_at"])}</p>')
    pages = {}
    for filename, key in PAGES:
        nav = "".join(f'<a href="{name}"' + (' aria-current="page"' if name == filename else "") + f'>{e(labels[k])}</a>'
                      for name, k in PAGES)
        heading = f"{e(issue)} · {e(title or labels[key])}"
        page_line = f'<p class="page-name">{e(labels[key])}</p>' if title else ""
        pages[filename] = (
            f'<!doctype html>\n<html lang="{e(model["lang"])}"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<meta http-equiv="Content-Security-Policy" content="{CSP}">'
            f'<title>{e(issue)} · {e(labels[key])}</title><style>{css}</style></head>\n'
            f'<body><header><p class="eyebrow">{e(labels["eyebrow"])}</p><h1>{heading}</h1>{page_line}{meta}'
            f'<p>{e(results["scope"])}</p><nav aria-label="Report pages">{nav}</nav>{mock_note}</header>\n'
            f'<main>{bodies[filename]}</main>\n<footer><p><a href="{MANIFEST}">{e(labels["attachment_manifest"])}</a></p>'
            f'<p class="muted">{e(labels["footer_note"])}</p></footer></body></html>\n')
    return pages


def build_manifest(model: dict) -> dict:
    attachments = []
    for relative, entry in model["evidence"].items():
        if not entry["exists"] or entry["kind"] == "folder":
            continue
        keys = list(dict.fromkeys(row_key(r) for r in entry["rows"]))
        attachments.append({
            "filename": PurePosixPath(relative).name, "localPath": relative,
            "scenario": sorted({r["id"] for r in entry["rows"]}), "rows": keys,
            "description": f"{evidence_type(relative)} of " + ", ".join(
                f"{k.split(':')[0]} on {platform_name(k.split(':')[1])}" for k in keys),
            "evidenceType": evidence_type(relative), "sanitized": True, "sanitization": entry["sanitization"],
            "sha256": entry["sha256"], "bytes": entry["bytes"]})
    results = model["results"]
    return {"schema_version": 1, "report_version": model["version"].removeprefix("report-"), "run_id": results["run_id"],
            "issue": results.get("issue"), "generated_at": model["generated_at"], "inputs": model["inputs"],
            "attachments": attachments}


# --- generation ------------------------------------------------------------------------------------

def _write(run_dir: Path, name: str, files: dict[str, str]) -> Path:
    """Write every file into a hidden temporary folder, then rename it: a refused or failed run leaves no report."""
    target = run_dir / name
    if target.exists() or target.is_symlink():
        raise HarnessError(f"{name} already exists in the run folder; generate again")
    temporary = Path(tempfile.mkdtemp(prefix=f".{name}.", dir=run_dir))
    try:
        os.chmod(temporary, 0o700)
        for filename, text in files.items():
            write_text_atomic(temporary / filename, text)
        os.rename(temporary, target)
    except BaseException:
        shutil.rmtree(temporary, ignore_errors=True)
        raise
    return target


def generate(run_dir: Path, root: Path = ROOT, rejected: Path | None = None) -> Path:
    """Write the next report version of the run and return its folder (`<run>/report-vNN`)."""
    model = build_model(run_dir, root, rejected)
    pages = render(model)
    manifest = dumps(build_manifest(model))
    for name, text in [*pages.items(), (MANIFEST, manifest)]:
        found = scan_text(html.unescape(text) if name.endswith(".html") else text, model["extra"], model["accounts"])
        if found:
            raise HarnessError(f"The report would deliver {' and '.join(found)} in {name}; remove it from the run data "
                               "(run-results.json, risk-acceptance.json, clarification questions, rejected findings) "
                               "and generate the report again")
    return _write(model["run_dir"], model["version"], {**pages, MANIFEST: manifest})


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run", type=Path, help="Run folder (runs/task-<KEY>/<run_id>)")
    parser.add_argument("--rejected", type=Path, help=f"Rejected findings JSONL (default: {REJECTED})")
    args = parser.parse_args(argv)
    try:
        folder = generate(args.run, root, args.rejected)
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"{folder.name}: {folder / 'index.html'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
