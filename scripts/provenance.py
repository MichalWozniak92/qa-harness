"""provenance.py: which build is installed and which commit it comes from, by fixed rules (gate 2, rule 5).

Order of sources (brief section 4): CI first, then distribution, then a local build; without access the tester states
the build number or commit (`stated_by_tester`). The installed version and build number come from the device session
(`build-info`). One exact match gives `verified`; several candidates give `ambiguous` and a request for the
Provenance role (Opus), which returns options for the tester; no match gives `unverified`, and the run continues with
that label (claims about live behaviour stay unverified, rule 5). Implemented CI source: GitHub Actions through `gh`;
other source types are listed as not checked until a project needs them.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from scripts import devices, profile as profile_mod
from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic
from scripts.jsonschema_lite import validate

SCHEMA = "config/build-provenance.schema.json"
CI_TYPES = ["github_actions", "bitrise", "codemagic", "gitlab", "xcode_cloud"]
DISTRIBUTION = ["app_store_connect", "firebase_app_distribution"]


def github_runs(repo: str, runner=subprocess.run) -> list[dict]:
    proc = runner(["gh", "api", f"repos/{repo}/actions/runs?per_page=100"], capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise HarnessError(f"gh api failed for {repo}: {(proc.stderr or '').strip()[:200]}")
    return json.loads(proc.stdout).get("workflow_runs", [])


def match_github(runs: list[dict], build_number: str | None, version: str | None, workflow: str | None = None) -> list[dict]:
    found = []
    for run in runs:
        if workflow and workflow not in (run.get("name") or "") and workflow not in (run.get("path") or ""):
            continue
        title = f"{run.get('display_title', '')} {run.get('name', '')}"
        if (build_number and str(run.get("run_number")) == str(build_number)) or (build_number and version and f"{version}" in title
                                                                                  and str(build_number) in title):
            found.append({"source": "github_actions", "run_number": run.get("run_number"), "commit": run.get("head_sha"),
                          "conclusion": run.get("conclusion"), "created_at": run.get("created_at"), "title": title.strip()[:120]})
    return found


def commit_exists(app_repo: Path, commit: str, runner=subprocess.run) -> bool:
    proc = runner(["git", "-C", str(app_repo), "cat-file", "-e", f"{commit}^{{commit}}"], capture_output=True, text=True, timeout=20)
    return proc.returncode == 0


def resolve(run_dir: Path, platform: str, root: Path = ROOT, stated_commit: str | None = None, stated_build: str | None = None,
            stated_by: str | None = None, runner=subprocess.run) -> dict:
    from scripts import state
    run_dir = Path(run_dir)
    if platform == "web":  # the step 7 demo's superagent went on to `device reserve --platform web`
        raise HarnessError("Web has no build provenance and no device: the deployed site's version is unknown (the order "
                           "says so), the web session records the environment and base URL (python3 qa.py web session); "
                           "name 'deployed version unknown' as a limitation and go on with python3 qa.py web smoke")
    data = profile_mod.load(root)
    run = state.load(run_dir, "run.json", root)
    session = devices.load_session(run_dir, platform, root)
    build = session["build"]
    version, number = build.get("version_name"), stated_build or build.get("version_code")
    entry = {"app_id": build["app_id"], "version": version, "build_number": number, "installed_at": build.get("updated_at"),
             "commit": None, "commit_source": "none", "status": "unverified", "checked_at": iso(), "candidates": [],
             "label": f"{version} ({number})"}
    notes = []
    for source in [s for s in data.get("provenance_sources", []) if not s.get("platforms") or platform in s["platforms"]]:
        if source["type"] == "github_actions":
            repo, _, workflow = source["id"].partition(":")
            try:
                entry["candidates"] += match_github(github_runs(repo, runner), number, version, workflow or None)
            except HarnessError as exc:
                notes.append(str(exc))
        elif source["type"] != "stated_by_tester":
            notes.append(f"{source['type']} is not checked by this build of the harness")
    exact = {c["commit"] for c in entry["candidates"] if c.get("commit")}
    if len(exact) == 1:
        entry.update(commit=exact.pop(), commit_source="github_actions", status="verified")
    elif len(exact) > 1:
        entry["status"] = "ambiguous"
        request = {"schema_version": 1, "role": "provenance", "requested_by": "provenance.py", "status": "open",
                   "reason": f"{len(exact)} CI runs match {platform} build {number}; choose with the tester",
                   "inputs": ["build-provenance.json", f"device-session-{platform}.json"],
                   "outputs": [f"proposals/provenance-{platform}.md"], "created_at": iso()}
        (run_dir / "requests").mkdir(exist_ok=True)
        write_json_atomic(run_dir / "requests" / f"provenance-{platform}.json", request)
    if stated_commit and entry["status"] != "verified":
        entry.update(commit=stated_commit, commit_source="stated_by_tester", status="stated", stated_by=stated_by or "tester")
        app_repo = Path(root).resolve().parent
        if (app_repo / ".git").exists() and not commit_exists(app_repo, stated_commit, runner):
            notes.append(f"commit {stated_commit} is not in the local application repository")
    elif stated_build and entry["status"] == "unverified":
        entry.update(commit_source="stated_by_tester", status="stated", stated_by=stated_by or "tester")
    if notes:
        entry["note"] = "; ".join(notes)
    path = run_dir / "build-provenance.json"
    report = read_json(path) if path.is_file() else {"schema_version": 1, "run_id": run["run_id"], "platforms": {}}
    report["platforms"][platform] = entry
    errors = validate(report, read_json(Path(root) / SCHEMA))
    if errors:
        raise HarnessError("build-provenance.json is invalid: " + "; ".join(errors[:5]))
    write_json_atomic(path, report)
    return entry


def record_simulator_build(run_dir: Path, entry: dict, root: Path = ROOT) -> dict:
    """Record the harness's simulator build next to the iOS build under test (gate 2, rule 12): the same commit."""
    run_dir = Path(run_dir)
    path = run_dir / "build-provenance.json"
    if not path.is_file():
        raise HarnessError("build-provenance.json is missing: resolve the iOS build first (python3 qa.py provenance)")
    report = read_json(path)
    ios_entry = report["platforms"].get("ios")
    if not ios_entry:
        raise HarnessError("build-provenance.json has no ios entry")
    if ios_entry.get("commit") and not entry["commit"].startswith(ios_entry["commit"][:7]):
        raise HarnessError(f"simulator build {entry['commit'][:12]} is not the commit under test {ios_entry['commit']}")
    ios_entry["simulator_build"] = dict(entry, recorded_at=iso())
    errors = validate(report, read_json(Path(root) / SCHEMA))
    if errors:
        raise HarnessError("build-provenance.json is invalid: " + "; ".join(errors[:5]))
    write_json_atomic(path, report)
    return ios_entry
