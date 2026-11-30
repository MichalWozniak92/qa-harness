"""collect_artifacts.py: everything from the time window of one case, on disk, without a model (brief section 8).

Collected into artifacts/<case>/: device logs of the window, the crash buffer, the Proxyman flows of the project's
hosts (HAR, sanitized: the export is unredacted, step 0 D3), and an index of the case's screenshots, recordings,
accessibility trees, JUnit reports and Maestro debug output. Nothing of this reaches a model (rule 51): roles read
`collector-summary.json` (crash, application frames, error lines with line numbers, files and sizes).

`prune` applies `artifact_keep_on_pass` after a PASS is validated (gate 27, build step 5): `critical` keeps
everything for P0 and critical-path cases and only the executor's evidence for the rest; `none` always prunes;
`all` never does. FAIL, BLOCKED and INCONCLUSIVE keep everything.
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

from scripts import android, devices, profile as profile_mod
from scripts.common import ROOT, HarnessError, iso, parse_iso, read_json, write_json_atomic
from scripts.jsonschema_lite import validate
from scripts.sanitize import SENSITIVE_KEYS

SCHEMA = "config/collector-summary.schema.json"
ERROR_LINE = re.compile(r"(\s[EF]\s|FATAL EXCEPTION|\bException\b|\bError\b|ANR in)")
SYSTEM_FRAME = re.compile(r"^\s*(at (android\.|com\.android\.|java\.|javax\.|kotlin\.|dalvik\.|sun\.|libcore\.)|#\d+\s+.*package:flutter/)")
HEADER_SECRET = re.compile(r"^(authorization|cookie|set-cookie|x-api-key|proxy-authorization|x-auth-token)$", re.I)
JSON_SECRET = re.compile(rf'("{SENSITIVE_KEYS}[A-Za-z_]*"\s*:\s*)"[^"]*"', re.I)
EVIDENCE_DIRS = {"screenshots": "screenshot", "recordings": "recording", "a11y": "a11y-tree", "junit": "junit"}


def _hosts(data: dict) -> list[str]:
    hosts = set()
    for dep in data.get("env_dependencies", []):
        url = (dep.get("check") or {}).get("url")
        if url and urlsplit(url).hostname:
            hosts.add(urlsplit(url).hostname)
    for section in ("api", "web"):
        hosts.update((data.get(section) or {}).get("allowed_hosts") or [])
    return sorted(hosts)


def _cut_window(text: str, start: float, end: float) -> list[str]:
    lines = []
    for line in text.splitlines():
        match = re.match(r"^\s*(\d{9,11}\.\d+)\s", line)
        if match and not (start <= float(match.group(1)) <= end):
            continue
        lines.append(line)
    return lines


def _app_frames(lines: list[str], app_id: str) -> list[str]:
    package = ".".join(app_id.split(".")[:2])
    frames = []
    for line in lines:
        stripped = line.strip()
        if SYSTEM_FRAME.match(stripped):
            continue
        if f"at {package}" in stripped or re.search(r"#\d+\s+.*package:(?!flutter/)", stripped):
            frames.append(stripped[:300])
    return frames[:30]


def sanitize_har(path: Path) -> int:
    """Remove credentials from an exported HAR: secret headers, query values and JSON fields named like secrets."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    entries = (data.get("log") or {}).get("entries") or []
    for entry in entries:
        for side in ("request", "response"):
            part = entry.get(side) or {}
            for header in part.get("headers") or []:
                if HEADER_SECRET.match(header.get("name", "")):
                    header["value"] = "[REDACTED]"
            for cookie_key in ("cookies",):
                if part.get(cookie_key):
                    part[cookie_key] = []
            for item in part.get("queryString") or []:
                if re.fullmatch(SENSITIVE_KEYS + r"[A-Za-z_]*", item.get("name", ""), re.I):
                    item["value"] = "[REDACTED]"
            content = part.get("content") or part.get("postData") or {}
            if isinstance(content.get("text"), str):
                content["text"] = JSON_SECRET.sub(r'\1"[REDACTED]"', content["text"])
        url = (entry.get("request") or {}).get("url", "")
        entry.setdefault("request", {})["url"] = re.sub(rf"([?&]{SENSITIVE_KEYS}[A-Za-z_]*=)[^&]*", r"\1[REDACTED]", url, flags=re.I)
    Path(path).write_text(json.dumps(data), encoding="utf-8")
    return len(entries)


def export_flows(folder: Path, start: str, end: str, hosts: list[str], mcp_factory=None) -> dict:
    from scripts.proxy_ctl import _mcp
    total, exported = 0, []
    try:
        with (mcp_factory or _mcp)() as client:
            for host in hosts:
                target = folder / f"flows-{host}.har"
                answer = client.call("export_flows", {"format": "har", "path": str(target), "host_filter": host,
                                                      "since": start, "until": end})
                if answer["is_error"] or not target.is_file():
                    continue
                total += sanitize_har(target)
                exported.append(host)
    except Exception as exc:  # noqa: BLE001 - a missing export is a recorded limitation, not a crash
        return {"exported": False, "count": 0, "hosts": hosts, "note": f"Proxyman export unavailable: {exc}"}
    return {"exported": bool(exported), "count": total, "hosts": exported}


def _evidence_files(run_dir: Path, case_id: str) -> list[dict]:
    files = []
    for folder, kind in EVIDENCE_DIRS.items():
        for path in sorted((run_dir / folder).glob(f"{case_id}*")):
            if path.is_file():
                files.append({"path": path.relative_to(run_dir).as_posix(), "bytes": path.stat().st_size, "kind": kind})
    case_dir = run_dir / "artifacts" / case_id
    if case_dir.is_dir():
        for path in sorted(case_dir.rglob("*")):
            if path.is_file() and path.name != "collector-summary.json":
                files.append({"path": path.relative_to(run_dir).as_posix(), "bytes": path.stat().st_size, "kind": "artifact"})
    return files


def collect(run_dir: Path, case_id: str, platform: str, start: str, end: str, status: str | None = None, root: Path = ROOT,
            runner=subprocess.run, mcp_factory=None, margin: float = 5.0) -> dict:
    run_dir = Path(run_dir)
    if not re.fullmatch(r"L-[0-9a-f]{6,12}", case_id):
        raise HarnessError("collect needs a local case ID L-<hex>")
    data = profile_mod.load(root)
    session = devices.load_session(run_dir, platform, root)
    folder = run_dir / "artifacts" / case_id
    folder.mkdir(parents=True, exist_ok=True)
    notes, error_lines, frames, crash = [], [], [], False
    start_ts, end_ts = parse_iso(start).timestamp() - margin, parse_iso(end).timestamp() + margin
    if platform == "android":
        adb = android.Adb(session["device"]["serial"], runner)
        offset = android.device_epoch(adb) - time.time()
        main = _cut_window(android.logcat(adb, start_ts + offset, "main,system"), start_ts + offset, end_ts + offset)
        crash_lines = _cut_window(android.logcat(adb, start_ts + offset, "crash"), start_ts + offset, end_ts + offset)
        (folder / "logcat.txt").write_text("\n".join(main) + "\n", encoding="utf-8")
        (folder / "crash.txt").write_text("\n".join(crash_lines) + "\n", encoding="utf-8")
        app_id = session["build"]["app_id"]
        crash = any(app_id in line or "FATAL EXCEPTION" in line for line in crash_lines)
        frames = _app_frames(crash_lines + main, app_id)
        for name, lines in (("logcat.txt", main), ("crash.txt", crash_lines)):
            for number, line in enumerate(lines, 1):
                if ERROR_LINE.search(line) and (app_id in line or "flutter" in line.lower() or name == "crash.txt"):
                    error_lines.append({"file": f"artifacts/{case_id}/{name}", "line": number, "text": line.strip()[:240]})
        error_lines = error_lines[:40]
        if abs(offset) > 120:
            notes.append(f"device clock differs from the Mac by {offset:.0f} s; the window was shifted")
    else:
        notes.append("iOS log collection arrives with the iOS executor (build step 4)")
    flows = {"exported": False, "count": 0, "hosts": [], "note": "proxy not set for this run"}
    if session["proxy"]["status"] in {"set", "restore_pending"}:
        flows = export_flows(folder, start, end, _hosts(data), mcp_factory)
    summary = {"schema_version": 1, "run_id": session["run_id"], "case_id": case_id, "platform": platform, "status": status,
               "window": {"start": start, "end": end}, "crash": crash, "anr": None, "app_frames": frames,
               "error_lines": error_lines, "files": _evidence_files(run_dir, case_id), "flows": flows, "kept": "pending",
               "notes": notes}
    errors = validate(summary, read_json(Path(root) / SCHEMA))
    if errors:
        raise HarnessError("collector summary is invalid: " + "; ".join(errors[:5]))
    write_json_atomic(folder / "collector-summary.json", summary)
    return summary


def prune(run_dir: Path, case_id: str, platform: str, status: str, evidence: list[str], keep_all: bool,
          policy: str = "critical") -> dict:
    """Apply artifact_keep_on_pass after a validated PASS (brief section 8)."""
    run_dir = Path(run_dir)
    summary_path = run_dir / "artifacts" / case_id / "collector-summary.json"
    if status != "PASS" or policy == "all" or (policy == "critical" and keep_all):
        kept, removed = "all", []
    else:
        keep = set(evidence)
        removed = []
        for folder in ("screenshots", "recordings"):
            for path in sorted((run_dir / folder).glob(f"{case_id}*")):
                rel = path.relative_to(run_dir).as_posix()
                if rel not in keep and path.is_file():
                    path.unlink()
                    removed.append(rel)
        kept = "evidence_only"
    if summary_path.is_file():
        summary = read_json(summary_path)
        summary["kept"] = kept
        summary["files"] = _evidence_files(run_dir, case_id)
        write_json_atomic(summary_path, summary)
    return {"case_id": case_id, "kept": kept, "removed": removed}
