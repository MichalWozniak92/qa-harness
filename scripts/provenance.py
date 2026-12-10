"""provenance.py: which build is installed and which commit it comes from, by fixed rules (gate 2, rule 5).

Order of sources (brief section 4): CI first, then distribution, then a local build; without access the tester states
the build number or commit (`stated_by_tester`). The installed version and build number come from the device session
(`build-info`). One exact match gives `verified`; several candidates give `ambiguous` and a request for the
Provenance role (Opus), which returns options for the tester; no match gives `unverified`, and the run continues with
that label (claims about live behaviour stay unverified, rule 5). Implemented CI sources: GitHub Actions through `gh`
and Codemagic through its REST API (0.7.5); other source types are listed as not checked until a project needs them.
"""
from __future__ import annotations

import json
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

from scripts import devices, keychain, profile as profile_mod
from scripts.common import ROOT, HarnessError, direct_opener, iso, read_json, write_json_atomic
from scripts.jsonschema_lite import validate

SCHEMA = "config/build-provenance.schema.json"
CI_TYPES = ["github_actions", "bitrise", "codemagic", "gitlab", "xcode_cloud"]
DISTRIBUTION = ["app_store_connect", "firebase_app_distribution"]
# Codemagic REST API v3 as its OpenAPI schema documents it (codemagic.io/api/v3/schema/openapi.yaml, read 2026-12-10):
# server https://codemagic.io/, header x-auth-token, GET /api/v3/teams/{team_id}/builds with app_id, workflow_id, cursor
# and page_size (1-100); the answer is {cursor, data, page_size}; a build has id, app_id, index ("Sequential number of
# the build within its workflow", Codemagic's BUILD_NUMBER), status, created_at, workflow {id, name} and commit {hash}.
# It has no app version field. The schema documents neither the order of builds nor what the answer's cursor points
# to, so at most CODEMAGIC_PAGES pages are read and a repeated cursor stops the reading.
CODEMAGIC_API = "https://codemagic.io"
CODEMAGIC_PAGES = 3
CODEMAGIC_TOKEN_HINT = ("the personal API token of a member of the app's team (Codemagic: Teams > Personal Account > "
                        "Integrations > Codemagic API) in qa-harness.<slug>.codemagic")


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


def codemagic_transport(method: str, url: str, headers: dict, timeout: float) -> tuple[int, dict]:
    request = urllib.request.Request(url, method=method, headers=headers)
    try:
        with direct_opener().open(request, timeout=timeout) as handle:
            return handle.status, json.loads(handle.read() or b"{}")
    except urllib.error.HTTPError as exc:
        with exc:  # an HTTPError holds the response body open until closed
            try:
                return exc.code, json.loads(exc.read() or b"{}")
            except json.JSONDecodeError:
                return exc.code, {}
    except urllib.error.URLError as exc:
        raise HarnessError(f"Codemagic API is not reachable: {exc.reason}") from None


def codemagic_builds(data: dict, source: dict, runner=subprocess.run, transport: Callable = codemagic_transport,
                     pages: int = CODEMAGIC_PAGES, page_size: int = 100) -> list[dict]:
    """Recent builds of the source's app (and workflow) with the token from the keychain (read only through keychain.py)."""
    if not source.get("team_id"):
        raise HarnessError(f"codemagic source {source.get('id')}: team_id is missing (Codemagic lists builds per team)")
    token = keychain.read_secret(data, source.get("keychain_service") or "codemagic", runner)
    params = {"app_id": source["id"], "page_size": page_size}
    if source.get("workflow_id"):
        params["workflow_id"] = source["workflow_id"]
    headers = {"x-auth-token": token, "Accept": "application/json", "User-Agent": "qa-harness/provenance"}
    path = f"/api/v3/teams/{urllib.parse.quote(str(source['team_id']), safe='')}/builds"
    builds, cursors = [], set()
    for _ in range(pages):
        status, body = transport("GET", f"{CODEMAGIC_API}{path}?{urllib.parse.urlencode(params)}", headers, 30)
        if status == 401:
            raise HarnessError("Codemagic answered 401 (authentication missing or invalid): " + CODEMAGIC_TOKEN_HINT)
        if status >= 400:
            detail = (body or {}).get("detail") if isinstance(body, dict) else ""
            raise HarnessError(f"Codemagic GET {path} failed with HTTP {status}" + (f": {detail}" if detail else ""))
        page = (body or {}).get("data") or []
        builds += page
        cursor = (body or {}).get("cursor")
        if not page or cursor in (None, "") or str(cursor) in cursors:
            break
        cursors.add(str(cursor))
        params["cursor"] = cursor
    return builds


def match_codemagic(builds: list[dict], build_number: str | None, app_id: str, offset: int = 0,
                    workflow_id: str | None = None) -> list[dict]:
    """The installed build number minus the source's build_number_offset (codemagic.yaml often builds with
    --build-number=$(($BUILD_NUMBER + N))) is the Codemagic build index. Builds carry no app version, so the version
    from the device session only labels the entry; several workflows share an index unless workflow_id is set."""
    try:
        index = int(str(build_number)) - int(offset or 0)
    except (TypeError, ValueError):
        return []
    found = []
    for build in builds:
        workflow = build.get("workflow") or {}
        if build.get("app_id") not in (None, app_id) or (workflow_id and workflow.get("id") != workflow_id):
            continue
        if build.get("index") == index:
            found.append({"source": "codemagic", "run_number": build.get("index"), "build_id": build.get("id"),
                          "commit": (build.get("commit") or {}).get("hash"), "conclusion": build.get("status"),
                          "created_at": build.get("created_at"),
                          "title": f"{workflow.get('name') or workflow.get('id') or ''} #{index}".strip()[:120]})
    return found


def commit_exists(app_repo: Path, commit: str, runner=subprocess.run) -> bool:
    proc = runner(["git", "-C", str(app_repo), "cat-file", "-e", f"{commit}^{{commit}}"], capture_output=True, text=True, timeout=20)
    return proc.returncode == 0


def resolve(run_dir: Path, platform: str, root: Path = ROOT, stated_commit: str | None = None, stated_build: str | None = None,
            stated_by: str | None = None, runner=subprocess.run, transport: Callable = codemagic_transport) -> dict:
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
        elif source["type"] == "codemagic":
            try:
                builds = codemagic_builds(data, source, runner, transport)
                entry["candidates"] += match_codemagic(builds, number, source["id"], source.get("build_number_offset", 0),
                                                       source.get("workflow_id"))
            except HarnessError as exc:
                notes.append(str(exc))
        elif source["type"] != "stated_by_tester":
            notes.append(f"{source['type']} is not checked by this build of the harness")
    exact = {c["commit"] for c in entry["candidates"] if c.get("commit")}
    if len(exact) == 1:
        commit = exact.pop()
        source_type = next(c["source"] for c in entry["candidates"] if c.get("commit") == commit)
        entry.update(commit=commit, commit_source=source_type, status="verified")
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
