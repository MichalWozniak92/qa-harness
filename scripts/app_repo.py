"""app_repo.py: the application code the roles read is the latest code of its branch (decision 2026-12-03).

Before Requirements reads code, `qa.py app-repo sync <run>`:
1. fetches the application repository (the harness sits in `<app repo>/qa/`) and, when its checked-out branch is behind
   its upstream, pulls it fast-forward only; a pull that git refuses (local commits on both sides, local changes in the
   way, a detached HEAD, no upstream) stops for the tester instead of merging or discarding anything;
2. records in `<run>/app-code.json` the commit the run's roles read, the branch, how many commits were pulled, tracked
   files with local changes, and how far `docs/code-map.md` is behind that commit with the areas whose code changed
   since (paths from `config/areas.json`), so orders name the changed code and a stale map is refreshed
   (`/qa-init --refresh`).
After provenance, `compare_build` records how the build under test relates to that commit (same, code newer, not on the
branch). A first-project ticket was reviewed on code a week old: the change under test had been merged the day before.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic

FILE = "app-code.json"
CODE_MAP = "docs/code-map.md"
AREAS = "config/areas.json"
STALE_MAP_COMMITS = 20  # doctor warns from this many commits between the code map and the branch head
COMMIT_IN_MAP = re.compile(r"commit `?([0-9a-f]{7,40})`?")


def repo_path(root: Path = ROOT) -> Path:
    repo = Path(root).resolve().parent
    if not (repo / ".git").exists():
        raise HarnessError(f"No application repository at {repo} (the harness folder must sit inside it)")
    return repo


def _git(runner, repo: Path, *args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    return runner(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout)


def _out(runner, repo: Path, *args: str) -> str | None:
    proc = _git(runner, repo, *args)
    return proc.stdout.strip() if proc.returncode == 0 else None


def _tail(proc: subprocess.CompletedProcess) -> str:
    text = (proc.stderr or proc.stdout or "").strip().splitlines()
    return " ".join(text[-3:])[:400] or f"exit code {proc.returncode}"


def code_map_commit(root: Path = ROOT) -> str | None:
    path = Path(root) / CODE_MAP
    if not path.is_file():
        return None
    head = "\n".join(path.read_text(encoding="utf-8").splitlines()[:6])
    found = COMMIT_IN_MAP.findall(head)
    return max(found, key=len) if found else None


def _areas(root: Path) -> dict:
    path = Path(root) / AREAS
    return (read_json(path).get("areas") or {}) if path.is_file() else {}


def _prefixes(root: Path) -> list[tuple[str, str]]:
    return sorted(((p.rstrip("/") + "/", code) for code, area in _areas(root).items() for p in area.get("paths") or []),
                  key=lambda item: -len(item[0]))


def _area_of(name: str, prefixes: list[tuple[str, str]]) -> str:
    """The area of a file of the application repository (longest path prefix wins), `unmapped` without one."""
    return next((code for prefix, code in prefixes if name.startswith(prefix)), "unmapped")


def areas_of(paths: list[str], root: Path = ROOT) -> dict[str, int]:
    """Changed files per area of the area dictionary, most changed first."""
    prefixes, counts = _prefixes(root), {}
    for name in paths:
        code = _area_of(name, prefixes)
        counts[code] = counts.get(code, 0) + 1
    return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))


def code_map_state(repo: Path, head: str, root: Path = ROOT, runner=subprocess.run) -> dict:
    commit = code_map_commit(root)
    if not commit:
        return {"commit": None, "note": "docs/code-map.md is missing or names no commit"}
    if _git(runner, repo, "cat-file", "-e", f"{commit}^{{commit}}").returncode != 0:
        return {"commit": commit, "note": "the code map's commit is not in the application repository"}
    behind = _out(runner, repo, "rev-list", "--count", f"{commit}..{head}")
    changed = (_out(runner, repo, "diff", "--name-only", f"{commit}..{head}") or "").splitlines()
    return {"commit": commit, "commits_behind": int(behind or 0), "changed_files": len(changed),
            "changed_areas": areas_of(changed, root)}


def sync(run_dir: Path, root: Path = ROOT, runner=subprocess.run, pull: bool = True) -> dict:
    """Fetch, pull the checked-out branch fast-forward when it is behind, record the commit the roles read."""
    run_dir = Path(run_dir)
    run = read_json(run_dir / "run.json")
    repo = repo_path(root)
    record = {"schema_version": 1, "run_id": run["run_id"], "checked_at": iso(), "status": "current", "pulled": 0,
              "notes": []}
    branch = _out(runner, repo, "symbolic-ref", "--short", "-q", "HEAD")
    upstream = _out(runner, repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}") if branch else None
    record.update(branch=branch, upstream=upstream)
    if not branch:
        record.update(status="blocked", reason="detached HEAD: check out the branch under test (e.g. develop) first")
    elif not upstream:
        record.update(status="blocked", reason=f"branch {branch} has no upstream: set one with git branch -u")
    else:
        fetched = _git(runner, repo, "fetch", "--prune", upstream.split("/", 1)[0], timeout=180)
        if fetched.returncode != 0:
            record.update(status="blocked", reason=f"git fetch failed: {_tail(fetched)}")
    dirty = (_out(runner, repo, "status", "--porcelain", "--untracked-files=no") or "").splitlines()
    record["dirty_files"] = len(dirty)
    if record["status"] != "blocked":
        counts = (_out(runner, repo, "rev-list", "--left-right", "--count", f"HEAD...{upstream}") or "0 0").split()
        ahead, behind = int(counts[0]), int(counts[1])
        record["ahead"] = ahead
        if behind and pull:
            pulled = _git(runner, repo, "pull", "--ff-only", "--quiet", timeout=300)
            if pulled.returncode != 0:
                record.update(status="blocked", behind=behind,
                              reason=f"git pull --ff-only refused ({behind} commits behind {upstream}): {_tail(pulled)}")
            else:
                record.update(status="pulled", pulled=behind)
        elif behind:
            record.update(status="behind", behind=behind, reason=f"{behind} commits behind {upstream} (pull skipped)")
        if ahead:
            record["notes"].append(f"{ahead} local commits not on {upstream}: the roles read them too")
    if dirty:
        record["notes"].append(f"{len(dirty)} tracked files with local changes: the roles read the working tree, not only "
                               "the commit")
    head = _out(runner, repo, "rev-parse", "HEAD")
    record["commit"] = head
    record["commit_date"] = _out(runner, repo, "log", "-1", "--format=%cI", "HEAD") if head else None
    record["code_map"] = code_map_state(repo, head, root, runner) if head else {"commit": None}
    behind_map = record["code_map"].get("commits_behind") or 0
    if behind_map:
        record["notes"].append(f"docs/code-map.md is {behind_map} commits behind the code read; the orders name the changed "
                               "code of the ticket's areas" + ("; refresh it with /qa-init --refresh"
                                                               if behind_map >= STALE_MAP_COMMITS else ""))
    write_json_atomic(run_dir / FILE, record)
    return record


def load(run_dir: Path) -> dict | None:
    path = Path(run_dir) / FILE
    return read_json(path) if path.is_file() else None


def changed_files(run_dir: Path, areas: list[str], root: Path = ROOT, runner=subprocess.run) -> list[str]:
    """Files of the given areas changed between the code map's commit and the commit the run reads."""
    record = load(run_dir) or {}
    since, head = (record.get("code_map") or {}).get("commit"), record.get("commit")
    if not since or not head or since == head:
        return []
    names = (_out(runner, repo_path(root), "diff", "--name-only", f"{since}..{head}") or "").splitlines()
    prefixes, wanted = _prefixes(root), set(areas)
    return [n for n in names if _area_of(n, prefixes) in wanted]


def compare_build(run_dir: Path, platform: str, commit: str | None, root: Path = ROOT, runner=subprocess.run) -> dict | None:
    """How the build under test relates to the code the roles read; recorded in app-code.json under `builds`."""
    record = load(run_dir)
    if record is None or not record.get("commit"):
        return None
    repo, head = repo_path(root), record["commit"]
    entry = {"commit": commit, "checked_at": iso()}
    if not commit:
        entry.update(relation="unknown", note="the build's commit is not known: the code read may differ from the build")
    elif _git(runner, repo, "cat-file", "-e", f"{commit}^{{commit}}").returncode != 0:
        entry.update(relation="missing", note=f"commit {commit} is not in the application repository even after the fetch")
    elif head.startswith(commit) or commit.startswith(head):
        entry.update(relation="same", note="the roles read the build's commit")
    elif _git(runner, repo, "merge-base", "--is-ancestor", commit, head).returncode == 0:
        newer = int(_out(runner, repo, "rev-list", "--count", f"{commit}..{head}") or 0)
        entry.update(relation="code_newer", commits=newer,
                     note=f"the code read is {newer} commits newer than the build: a change after the build is not in it")
    else:
        entry.update(relation="not_on_branch",
                     note=f"the build's commit is not on {record.get('branch')}: the code read may lack the build's changes")
    record.setdefault("builds", {})[platform] = entry
    write_json_atomic(Path(run_dir) / FILE, record)
    return entry


def summary(record: dict) -> str:
    lines = [f"Application code: {record.get('status')}, branch {record.get('branch')}, commit "
             f"{(record.get('commit') or '?')[:12]} ({record.get('commit_date') or 'no date'})"
             + (f", pulled {record['pulled']} commits" if record.get("pulled") else "")]
    if record.get("reason"):
        lines.append(f"Stop: {record['reason']}. Ask the tester to bring the repository up to date, then sync again.")
    areas = (record.get("code_map") or {}).get("changed_areas") or {}
    if areas:
        lines.append("Changed since the code map: " + ", ".join(f"{a} {n}" for a, n in list(areas.items())[:8]))
    lines += [f"Note: {n}" for n in record.get("notes") or []]
    return "\n".join(lines)


def status(root: Path = ROOT, runner=subprocess.run) -> dict:
    """No fetch: the code map against the checked-out head (doctor)."""
    repo = repo_path(root)
    head = _out(runner, repo, "rev-parse", "HEAD")
    return code_map_state(repo, head, root, runner) if head else {"commit": None, "note": "no HEAD"}

