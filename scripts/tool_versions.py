"""Pinned tool versions (rule 45, gate 25): doctor --versions and qa.py update --check.

Stable release: no alpha, beta, rc, nightly, canary or preview tag and published at least 7 days
before the check. --apply (install, harness tests, rollback) arrives in build step 9.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import urllib.request
from datetime import timedelta
from pathlib import Path

from scripts.common import ROOT, HarnessError, iso, now_utc, parse_iso, read_json, write_json_atomic

FILE = "config/tool-versions.json"
CHECK_CACHE = ".cache/update-check.json"
PRERELEASE = re.compile(r"(alpha|beta|rc|nightly|canary|preview|dev|next|insiders)", re.I)
VERSION = re.compile(r"\d+(?:\.\d+)+")
STABLE_AGE = timedelta(days=7)


def load(root: Path = ROOT) -> dict:
    return read_json(Path(root) / FILE)


def tools_for_modules(data: dict, modules: list[str]) -> dict:
    enabled = set(modules) | {"core"}
    return {name: tool for name, tool in data["tools"].items() if enabled & set(tool["required_by"])}


def version_of(text: str, pattern: str | None = None) -> str | None:
    if pattern:
        match = re.search(pattern, text or "")
        return match.group(1) if match else None
    match = VERSION.search(text or "")
    return match.group(0) if match else None


def run_version_command(command: str, root: Path = ROOT, timeout: int = 20, pattern: str | None = None) -> str | None:
    """Run a read-only version command without a shell; None when the tool is missing or fails."""
    try:
        proc = subprocess.run([os.path.expandvars(os.path.expanduser(part)) for part in shlex.split(command)], cwd=root, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return version_of(proc.stdout + "\n" + proc.stderr, pattern)


def compare_installed(data: dict, modules: list[str], root: Path = ROOT, runner=run_version_command) -> list[dict]:
    """One row per tool of the enabled modules: ok, mismatch, missing or skipped."""
    rows = []
    for name, tool in tools_for_modules(data, modules).items():
        pinned = version_of(tool["pinned"])
        if tool.get("local_check") in {"skip", "remote"} or pinned is None:
            rows.append({"tool": name, "pinned": tool["pinned"], "installed": None, "state": "skipped"})
            continue
        installed = runner(tool["version_command"], root, pattern=tool["version_pattern"]) if tool.get("version_pattern") \
            else runner(tool["version_command"], root)
        if installed is None:
            state = "missing"
        elif installed == pinned or installed.startswith(pinned + "."):
            state = "ok"
        else:
            state = "mismatch"
        rows.append({"tool": name, "pinned": pinned, "installed": installed, "state": state})
    return rows


# --- update --check ------------------------------------------------------------------------------

def _get_json(url: str, timeout: int = 20):
    request = urllib.request.Request(url, headers={"User-Agent": "qa-harness-update-check", "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 (fixed https hosts)
        return json.loads(response.read().decode("utf-8"))


def _key(version: str):
    return tuple(int(p) for p in VERSION.search(version).group(0).split("."))


def releases(source: str, fetch=_get_json) -> list[tuple[str, str | None]]:
    """Return (version, published_at or None) pairs for a latest_source."""
    kind, _, name = source.partition(":")
    if kind == "npm":
        times = fetch(f"https://registry.npmjs.org/{name.replace('/', '%2F')}")["time"]
        return [(v, t) for v, t in times.items() if v not in {"created", "modified"}]
    if kind == "pypi":
        data = fetch(f"https://pypi.org/pypi/{name}/json")["releases"]
        return [(v, min(f["upload_time_iso_8601"] for f in files)) for v, files in data.items() if files]
    if kind == "github":
        data = fetch(f"https://api.github.com/repos/{name}/releases?per_page=30")
        return [(version_of(r["tag_name"]) or r["tag_name"], r["published_at"]) for r in data
                if not r.get("prerelease") and not r.get("draft") and not PRERELEASE.search(r["tag_name"])]
    if kind == "brew":
        return [(fetch(f"https://formulae.brew.sh/api/formula/{name}.json")["versions"]["stable"], None)]
    if kind == "node-dist":
        return [(r["version"].lstrip("v"), r["date"] + "T00:00:00Z") for r in fetch("https://nodejs.org/dist/index.json") if r.get("lts")]
    return []


def latest_stable(pairs: list[tuple[str, str | None]], now=None) -> tuple[str, str | None] | None:
    now = now or now_utc()
    stable = []
    for version, published in pairs:
        if PRERELEASE.search(version) or VERSION.search(version) is None:
            continue
        if published and now - parse_iso(published) < STABLE_AGE:
            continue
        stable.append((version, published))
    return max(stable, key=lambda p: _key(p[0])) if stable else None


def check_updates(root: Path = ROOT, fetch=_get_json, now=None) -> list[dict]:
    data = load(root)
    rows = []
    for name, tool in data["tools"].items():
        source = tool.get("latest_source", "none")
        row = {"tool": name, "pinned": tool["pinned"], "policy": tool["update_policy"], "source": source}
        if source == "none":
            row.update(state="notify_only")
            rows.append(row)
            continue
        try:
            best = latest_stable(releases(source, fetch), now)
        except Exception as exc:  # network or format problems are reported, never fatal
            row.update(state="error", error=type(exc).__name__)
            rows.append(row)
            continue
        pinned = version_of(tool["pinned"])
        if best is None or pinned is None:
            row.update(state="unknown")
        else:
            newer = _key(best[0]) > _key(pinned)
            major = newer and _major_change(pinned, best[0])
            row.update(latest=best[0], published_at=best[1], state="newer" if newer else "current",
                       needs_consent=bool(major and tool["update_policy"] in {"major_needs_consent", "notify_only"}),
                       age_unknown=best[1] is None)
        rows.append(row)
    cache = Path(root) / CHECK_CACHE
    cache.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(cache, {"checked_at": iso(now), "rows": rows})
    return rows


def _major_change(old: str, new: str) -> bool:
    a, b = _key(old), _key(new)
    if a[0] == 0 and b[0] == 0:
        return a[1:2] != b[1:2]
    return a[0] != b[0]


def last_check_age_days(root: Path = ROOT, now=None) -> float | None:
    cache = Path(root) / CHECK_CACHE
    if not cache.is_file():
        return None
    try:
        checked = parse_iso(read_json(cache)["checked_at"])
    except (KeyError, HarnessError, ValueError):
        return None
    return ((now or now_utc()) - checked).total_seconds() / 86400


def render_updates(rows: list[dict]) -> str:
    lines = []
    for row in rows:
        if row["state"] == "newer":
            note = " (major: needs consent)" if row.get("needs_consent") else ""
            note += " (publish date unknown: confirm it is 7+ days old)" if row.get("age_unknown") else ""
            lines.append(f"NEWER {row['tool']}: {row['pinned']} -> {row['latest']}{note}")
        elif row["state"] in {"error", "unknown"}:
            lines.append(f"{row['state'].upper()} {row['tool']}: could not determine the latest stable version")
    current = sum(1 for r in rows if r["state"] == "current")
    notify = sum(1 for r in rows if r["state"] == "notify_only")
    lines.append(f"{current} tools current, {notify} notify-only (tester updates them), changelog summaries arrive with --apply (step 9).")
    return "\n".join(lines)
