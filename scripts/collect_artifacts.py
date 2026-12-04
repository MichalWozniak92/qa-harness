"""collect_artifacts.py: everything from the time window of one case, on disk, without a model (brief section 8).

Collected into artifacts/<case>/: device logs of the window, the crash buffer, the Proxyman flows of the project's
hosts (HAR, sanitized: the export is unredacted, step 0 D3), and an index of the case's screenshots, recordings,
accessibility trees, JUnit reports and Maestro debug output. Nothing of this reaches a model (rule 51): roles read
`collector-summary.json` (crash, application frames, error lines with line numbers, files and sizes). The summary names
no local absolute path (`evidence_names.relative_paths`: `<run>/...`, `<root>/...`, `<home>/...`), so the handoff check
accepts it as evidence.

`prune` applies `artifact_keep_on_pass` after a PASS is validated (gate 27, build step 5): `critical` keeps
everything for P0 and critical-path cases and only the executor's evidence for the rest; `none` always prunes;
`all` never does. FAIL, BLOCKED and INCONCLUSIVE keep everything.
"""
from __future__ import annotations

import base64
import json
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from scripts import android, devices, ios, profile as profile_mod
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


BODY_TOKEN = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b|(?i:\bbearer\s+[A-Za-z0-9._~+/=-]{16,})")


def body_text(part: dict) -> str | None:
    """The body of a HAR request or response as text. Proxyman exports bodies base64-encoded (`encoding: base64`, build
    step 4 demo); binary bodies that are not UTF-8 stay None."""
    text = part.get("text")
    if not isinstance(text, str):
        return None
    if part.get("encoding") == "base64":
        try:
            return base64.b64decode(text, validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return None
    return text


def _clean(text: str) -> str:
    return BODY_TOKEN.sub("[REDACTED]", JSON_SECRET.sub(r'\1"[REDACTED]"', text))


def sanitize_har(path: Path) -> int:
    """Remove credentials from an exported HAR: secret headers, cookies, query values, JSON fields named like secrets and
    tokens anywhere in a body. Base64 bodies are decoded first and stored as text (a regex on base64 finds nothing, so
    before build step 4 response bodies were stored unmasked); binary bodies keep their encoding."""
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
            for content in (part.get("content"), part.get("postData")):
                if not isinstance(content, dict):
                    continue
                text = body_text(content)
                if text is None:
                    continue
                content["text"] = _clean(text)
                content.pop("encoding", None)
        url = (entry.get("request") or {}).get("url", "")
        entry.setdefault("request", {})["url"] = re.sub(rf"([?&]{SENSITIVE_KEYS}[A-Za-z_]*=)[^&]*", r"\1[REDACTED]", url, flags=re.I)
    Path(path).write_text(json.dumps(data), encoding="utf-8")
    return len(entries)


def export_flows(folder: Path, start: str, end: str, hosts: list[str], mcp_factory=None, relative=None) -> dict:
    """HAR per host of the case window; every host that gave nothing is named with the reason (the first demo lost all
    flows without a word). `relative` (evidence_names.relativiser) shortens the paths of an error before it is cut."""
    from scripts.proxy_ctl import _mcp
    relative = relative or (lambda text: text)
    if not hosts:
        return {"exported": False, "count": 0, "hosts": [],
                "note": "no hosts to export: the profile names no env_dependencies check URL and no api or web allowed_hosts"}
    total, exported, failures = 0, [], []
    try:
        with (mcp_factory or _mcp)() as client:
            for host in hosts:
                target = folder / f"flows-{host}.har"
                answer = client.call("export_flows", {"format": "har", "path": str(target), "host_filter": host,
                                                      "since": start, "until": end})
                if answer["is_error"]:
                    failures.append(f"{host}: {relative((answer.get('text') or 'export error').strip())[:160]}")
                    continue
                if not target.is_file():
                    failures.append(f"{host}: Proxyman wrote no file")
                    continue
                total += sanitize_har(target)
                exported.append(host)
    except Exception as exc:  # noqa: BLE001 - a missing export is a recorded limitation, not a crash
        return {"exported": False, "count": 0, "hosts": hosts, "note": f"Proxyman export unavailable: {relative(str(exc))}"}
    result = {"exported": bool(exported), "count": total, "hosts": exported}
    if failures:
        result["note"] = "export failed for " + "; ".join(failures)
    return result


def debug_proxy_confirmations(proxy: dict, start: str, end: str) -> list[str]:
    """Times the executor confirmed the debug menu proxy on that cover the case window: the last one before it and every
    one inside it. Empty when the proxy was off for the whole window. The verifier compares them with the app launches."""
    events = proxy.get("history") or ([{"at": proxy["set_at"], "action": "set"}] if proxy.get("set_at") else [])
    events = sorted(events, key=lambda e: parse_iso(e["at"]))
    start_ts, end_ts = parse_iso(start).timestamp(), parse_iso(end).timestamp()
    before = [e for e in events if parse_iso(e["at"]).timestamp() <= start_ts]
    inside = [e for e in events if start_ts < parse_iso(e["at"]).timestamp() <= end_ts]
    times = [before[-1]["at"]] if before and before[-1]["action"] == "set" else []
    return times + [e["at"] for e in inside if e["action"] == "set"]


def _mask_media(run_dir: Path, folder: Path, case_id: str, platform: str, accounts, runner) -> list[str]:
    """Maestro's own screenshots and the case's recordings have no tree: OCR finds the identifiers (decision 2026-12-02).
    A missing toolchain changes nothing and is reported; a file that cannot be checked is removed by account_mask."""
    from scripts import account_mask, evidence_names
    if not accounts:
        return []
    images = sorted(p for p in folder.rglob("*.png") if p.is_file())
    # only videos: agent-device writes `<recording>.gesture-telemetry.json` next to a recording, and ffprobe failing on
    # it made account_mask delete it as an unreadable recording (0.5.10, found in the first project's runs)
    videos = sorted(p for p in (run_dir / "recordings").glob(f"{case_id}-*") if p.is_file()
                    and p.suffix.lower() in account_mask.VIDEO_SUFFIXES and evidence_names.platform_of(p.name) == platform)
    if not images and not videos:
        return []
    try:
        account_mask.check_tools(runner, video=bool(videos))
    except HarnessError as exc:
        return [f"OCR masking unavailable, {len(images)} image(s) and {len(videos)} recording(s) unchecked: {exc}"]
    notes = []
    if images:
        done = account_mask.mask_images_ocr(images, accounts, runner)
        if done["masked"] or done["deleted"]:
            notes.append(f"OCR: {len(done['masked'])} Maestro screenshot(s) masked, {len(done['deleted'])} removed")
    for video in videos:
        outcome = account_mask.mask_recording(video, accounts, runner)
        if outcome["status"] != "unchanged":
            notes.append(f"OCR: recording {video.name} {outcome['status']}"
                         + (f" ({outcome['reason']})" if outcome.get("reason") else ""))
    return notes


def _evidence_files(run_dir: Path, case_id: str, platform: str) -> list[dict]:
    """Evidence of the case on this platform: named files with the platform (or none, in old runs) and the platform's
    artifacts folder (scripts/evidence_names.py)."""
    from scripts import evidence_names
    files = []
    for folder, kind in EVIDENCE_DIRS.items():
        for path in sorted((run_dir / folder).glob(f"{case_id}-*")):
            if path.is_file() and evidence_names.belongs(path.name, case_id, platform):
                files.append({"path": path.relative_to(run_dir).as_posix(), "bytes": path.stat().st_size, "kind": kind})
    case_dir = evidence_names.artifacts_dir(run_dir, case_id, platform)
    if case_dir.is_dir():
        for path in sorted(case_dir.rglob("*")):
            if path.is_file() and path.name != "collector-summary.json":
                files.append({"path": path.relative_to(run_dir).as_posix(), "bytes": path.stat().st_size, "kind": "artifact"})
    return files


def _local(ts: float) -> str:
    """`log show` takes local wall-clock times."""
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def _keep_ios_line(entry: dict, executable: str, app_id: str) -> bool:
    image = str(entry.get("processImagePath", ""))
    text = str(entry.get("eventMessage", ""))
    own = bool(executable) and image.rsplit("/", 1)[-1] == executable
    return own or app_id in text or (entry.get("messageType") in {"Error", "Fault"} and app_id in image)


def _ios_logs(run_dir: Path, folder: Path, session: dict, target: str, start_ts: float, end_ts: float, runner) -> dict:
    """iOS window logs (build step 4): the simulator's `log show`; for the iPhone a log archive of the window fetched
    after the fact (`idevicesyslog archive --start-time`, about 10 s), read with `log show` and deleted; only lines of the
    app's process (or naming the app) are kept. Crash reports (.ips) of the window are copied."""
    udid, simulator = devices.target_udid(session, target)
    app_id = session["build"]["app_id"]
    notes = []
    if simulator:
        info = ios.sim_build_info(runner, udid, app_id)
        executable = Path(info.get("path") or "").stem
        raw = ios.sim_log_show(runner, udid, _local(start_ts), _local(end_ts))
    else:
        app = next((a for a in ios.apps(runner, udid) if a.get("bundleIdentifier") == app_id), {})
        executable = str(app.get("url") or "").rstrip("/").rsplit("/", 1)[-1].removesuffix(".app")
        work = Path(tempfile.mkdtemp(prefix="qa-ioslog-", dir=folder))
        try:
            archive = work / "window.tar"
            ios.run(runner, ["idevicesyslog", "-u", udid, "archive", str(archive), "--start-time", str(int(start_ts))],
                    timeout=180, check=False)
            raw = ""
            if archive.is_file():
                bundle = work / "window.logarchive"
                bundle.mkdir()
                with tarfile.open(archive) as tar:
                    tar.extractall(bundle, filter="data")
                raw = ios.run(runner, ["/usr/bin/log", "show", str(bundle), "--style", "ndjson", "--start", _local(start_ts),
                                       "--end", _local(end_ts)], timeout=300, check=False)
            else:
                notes.append("the iPhone gave no log archive for the window (idevicesyslog archive)")
        finally:
            shutil.rmtree(work, ignore_errors=True)  # hundreds of MB; only the filtered lines stay
    kept = []
    for line in raw.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and _keep_ios_line(entry, executable, app_id):
            kept.append(f"{entry.get('timestamp', '')} {entry.get('messageType', '')} "
                        f"{str(entry.get('processImagePath', '')).rsplit('/', 1)[-1]}: {entry.get('eventMessage', '')}")
    name = "simulator-log.txt" if simulator else "device-log.txt"
    (folder / name).write_text("\n".join(kept) + "\n", encoding="utf-8")
    crashes = []
    if simulator:
        for report in sorted(ios.sim_crash_dir().glob(f"{executable}*.ips")) if executable else []:
            if start_ts <= report.stat().st_mtime <= end_ts:
                shutil.copyfile(report, folder / report.name)
                crashes.append(report.name)
    else:
        for report in ios.crash_reports(runner, udid):
            modified = report.get("modified")
            if executable and report["name"].startswith(executable) and modified and \
                    start_ts <= parse_iso(modified).timestamp() <= end_ts:
                ios.copy_crash(runner, udid, report["name"], folder / Path(report["name"]).name)
                crashes.append(Path(report["name"]).name)
    error_lines = [{"file": folder.relative_to(run_dir).as_posix() + f"/{name}", "line": n, "text": line.strip()[:240]}
                   for n, line in enumerate(kept, 1) if re.search(r"\b(Error|Fault)\b|Exception|fatal", line)][:40]
    return {"crash": bool(crashes), "crashes": crashes, "error_lines": error_lines, "notes": notes,
            "frames": [line[:300] for line in kept if re.search(r"#\d+\s+.*package:(?!flutter/)", line)][:30]}


def collect(run_dir: Path, case_id: str, platform: str, start: str, end: str, status: str | None = None, root: Path = ROOT,
            runner=subprocess.run, mcp_factory=None, margin: float = 5.0, target: str = "phone") -> dict:
    run_dir = Path(run_dir)
    if not re.fullmatch(r"L-[0-9a-f]{6,12}", case_id):
        raise HarnessError("collect needs a local case ID L-<hex>")
    data = profile_mod.load(root)
    session = devices.load_session(run_dir, platform, root)
    from scripts import evidence_names
    folder = evidence_names.artifacts_dir(run_dir, case_id, platform)  # one folder per platform (decision 2026-12-02)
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
                    error_lines.append({"file": f"artifacts/{case_id}/{platform}/{name}", "line": number, "text": line.strip()[:240]})
        error_lines = error_lines[:40]
        if abs(offset) > 120:
            notes.append(f"device clock differs from the Mac by {offset:.0f} s; the window was shifted")
    else:
        got = _ios_logs(run_dir, folder, session, target, start_ts, end_ts, runner)
        crash, error_lines, frames = got["crash"], got["error_lines"], got["frames"]
        notes += got["notes"] + ([f"crash reports: {', '.join(got['crashes'])}"] if got["crashes"] else [])
    proxy = session["proxy"]
    flows = {"exported": False, "count": 0, "hosts": [], "note": "proxy not set for this run"}
    relative = evidence_names.relativiser(run_dir, root)
    if proxy["method"] == "app_debug_menu":
        confirmed = debug_proxy_confirmations(proxy, start, end)
        # app_debug_menu+system: the system proxy carries the native SDKs' traffic even while the debug menu is off
        system = debug_proxy_confirmations(proxy["system_proxy"], start, end) if proxy.get("system_proxy") else []
        if confirmed or system:
            flows = dict(export_flows(folder, start, end, _hosts(data), mcp_factory, relative), proxy_confirmed_at=confirmed)
            if system:
                flows["system_proxy_set_at"] = system
            if not confirmed:
                flows["note"] = ("only the system proxy was on: the app's own traffic (debug menu proxy, not confirmed in "
                                 "this case window) was not captured")
        else:
            flows["note"] = ("the debug menu proxy was not confirmed on before or during this case "
                             "(python3 qa.py device proxy-confirm); its traffic was not captured")
    elif proxy["status"] in {"set", "restore_pending"}:
        flows = export_flows(folder, start, end, _hosts(data), mcp_factory, relative)
    from scripts import account_mask
    accounts = account_mask.load(root)
    masked = account_mask.mask_folder(folder, accounts)  # logs, HAR and Maestro output (decision 2026-12-02)
    if masked["files"]:
        notes.append(f"test account identifiers masked in {masked['files']} file(s)")
    notes += _mask_media(run_dir, folder, case_id, platform, accounts, runner)
    summary = {"schema_version": 1, "run_id": session["run_id"], "case_id": case_id, "platform": platform, "status": status,
               "window": {"start": start, "end": end}, "crash": crash, "anr": None, "app_frames": frames,
               "error_lines": error_lines, "files": _evidence_files(run_dir, case_id, platform), "flows": flows, "kept": "pending",
               "notes": notes}
    # notes carry tool errors and exception texts (ffprobe, idevicesyslog, Proxyman) that name absolute paths
    summary = evidence_names.relative_paths(summary, run_dir, root)
    errors = validate(summary, read_json(Path(root) / SCHEMA))
    if errors:
        raise HarnessError("collector summary is invalid: " + "; ".join(errors[:5]))
    if accounts:
        summary = json.loads(account_mask.mask_text(json.dumps(summary), accounts)[0])
    write_json_atomic(folder / "collector-summary.json", summary)
    return summary


def prune(run_dir: Path, case_id: str, platform: str, status: str, evidence: list[str], keep_all: bool,
          policy: str = "critical", root: Path = ROOT) -> dict:
    """Apply artifact_keep_on_pass after a validated PASS (brief section 8). The rewritten summary names no local
    absolute path, also when an older collector wrote one."""
    run_dir = Path(run_dir)
    from scripts import evidence_names
    summary_path = evidence_names.summary_path(run_dir, case_id, platform)
    if status != "PASS" or policy == "all" or (policy == "critical" and keep_all):
        kept, removed = "all", []
    else:
        keep = set(evidence)
        removed = []
        for folder in ("screenshots", "recordings"):
            for path in sorted((run_dir / folder).glob(f"{case_id}-*")):
                rel = path.relative_to(run_dir).as_posix()
                # only this platform's files: the other platform may still need its own (step 4 collision)
                if rel not in keep and path.is_file() and evidence_names.platform_of(path.name) == platform:
                    path.unlink()
                    removed.append(rel)
        kept = "evidence_only"
    if summary_path.is_file():
        summary = read_json(summary_path)
        summary["kept"] = kept
        summary["files"] = _evidence_files(run_dir, case_id, platform)
        write_json_atomic(summary_path, evidence_names.relative_paths(summary, run_dir, root))
    return {"case_id": case_id, "kept": kept, "removed": removed}
