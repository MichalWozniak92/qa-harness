"""qa.py upgrade: bring core files of a deployment up to the template (brief section 15, versioning).

Steps: clean working tree, fetch the template remote, refuse when the template changed a project path
(a template error), merge without committing, apply pending profile migrations, run the harness tests
and doctor --versions, then commit; any failure aborts the merge and leaves the clone as it was.
A major version change needs the tester's consent (--allow-major).

Migrations and checks run in a new process from the merged code (`qa.py upgrade --after-merge`, 0.5.8): the
process that merged still holds the old modules, so a change to the checks would otherwise apply only one upgrade
later (the first upgrade to 0.5.7 ran the suite serially with coverage). `--after-merge` is a stable interface
between versions: an older harness calls it on newer code.
"""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

from scripts import core_paths, profile as profile_mod
from scripts.common import ROOT, HarnessError, dumps, read_json, write_text_atomic

MIGRATIONS = "migrations/profile"


def git(root: Path, *args: str, check: bool = True) -> str:
    proc = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise HarnessError(f"git {' '.join(args)} failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout


def pending_migrations(root: Path, applied: list[str]) -> list[Path]:
    folder = Path(root) / MIGRATIONS
    found = sorted(p for p in folder.glob("*.py") if re.fullmatch(r"\d{4}_[a-z0-9_]+\.py", p.name)) if folder.is_dir() else []
    return [p for p in found if p.stem not in applied]


def apply_migrations(root: Path) -> list[str]:
    """Run migrations/profile/NNNN_name.py: each defines migrate(project: dict, root: Path) -> dict."""
    path = Path(root) / profile_mod.PROJECT
    project = read_json(path)
    applied = list(project.get("applied_migrations", []))
    done = []
    for migration in pending_migrations(root, applied):
        spec = importlib.util.spec_from_file_location(f"migration_{migration.stem}", migration)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        project = module.migrate(project, Path(root))
        applied.append(migration.stem)
        done.append(migration.stem)
    if done:
        project["applied_migrations"] = applied
        write_text_atomic(path, dumps(project), 0o644)
        profile_mod.load(root)  # the migrated profile must validate
    return done


def _major(version: str) -> tuple[int, int]:
    match = re.match(r"(\d+)\.(\d+)", version.strip())
    if not match:
        raise HarnessError(f"Bad VERSION {version!r}")
    return int(match.group(1)), int(match.group(2))


def major_change(old: str, new: str) -> bool:
    a, b = _major(old), _major(new)
    return a[0] != b[0] if a[0] or b[0] else a[1] != b[1]


def parallel_flags(python: str, runner=subprocess.run) -> list[str]:
    """`-n auto` when the venv has pytest-xdist: the whole suite in about 2 minutes instead of 10 (decision 2026-12-03)."""
    proc = runner([python, "-c", "import xdist"], capture_output=True, text=True)
    return ["-n", "auto"] if proc.returncode == 0 else []


def default_checks(root: Path, runner=subprocess.run) -> list[list[str]]:
    python = str(Path(root) / ".venv/bin/python") if (Path(root) / ".venv/bin/python").is_file() else sys.executable
    return [[python, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "--no-cov", *parallel_flags(python, runner)],
            [sys.executable, "qa.py", "doctor", "--versions"]]


AFTER_MERGE = ["qa.py", "upgrade", "--after-merge"]
# The lines that say why a check failed: doctor's FAIL rows, pytest's FAILED and ERROR summary lines and its final count,
# error messages. The last 15 lines alone hid doctor's FAIL rows above them (first project, 0.7.1 and 0.8.0 upgrades).
FAILING = re.compile(r"^(FAIL\b|FAILED\b|ERROR\b|Error:|Check failed\b|\d+ failed\b|=+ .*\b(failed|errors?)\b)")
FAILING_LIMIT = 40
CONTEXT_LINES = 8


def failing_lines(text: str, limit: int = FAILING_LIMIT, context: int = CONTEXT_LINES) -> list[str]:
    """Every failing line of a check's output (up to `limit`) and its last `context` lines, in their order."""
    lines = (text or "").strip().splitlines()
    hits = [i for i, line in enumerate(lines) if FAILING.match(line.strip())]
    keep = sorted(set(hits[:limit]) | set(range(max(0, len(lines) - context), len(lines))))
    out = [lines[i] for i in keep]
    if len(hits) > limit:
        out.insert(0, f"({len(hits) - limit} more failing lines not shown)")
    return out


def run_checks(root: Path, checks: list[list[str]]) -> None:
    for command in checks:
        result = subprocess.run(command, cwd=root, capture_output=True, text=True)
        if result.returncode != 0:
            shown = failing_lines(result.stdout + "\n" + result.stderr)
            raise HarnessError(f"Check failed after the upgrade: {' '.join(command)}\n" + "\n".join(shown))


def after_merge(root: Path = ROOT) -> dict:
    """The merged code's own migrations and checks; `qa.py upgrade --after-merge` runs it in a new process."""
    migrations = apply_migrations(root)
    checks = default_checks(root)
    run_checks(root, checks)
    return {"migrations": migrations, "checks": [" ".join(c[1:]) for c in checks]}


def after_merge_in_new_process(root: Path, python: str = sys.executable) -> dict:
    proc = subprocess.run([python, *AFTER_MERGE], cwd=root, capture_output=True, text=True)
    lines = (proc.stdout + proc.stderr).strip().splitlines()
    if proc.returncode != 0:
        raise HarnessError("Check failed after the upgrade (merged code, qa.py upgrade --after-merge):\n"
                           + "\n".join(failing_lines(proc.stdout + "\n" + proc.stderr)))
    try:
        return json.loads(proc.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError):
        raise HarnessError("qa.py upgrade --after-merge printed no result:\n" + "\n".join(lines[-15:])) from None


def upgrade(root: Path = ROOT, allow_major: bool = False, checks: list[list[str]] | None = None,
            remote: str | None = None, branch: str | None = None) -> dict:
    """Merge core changes from the template remote. `remote`/`branch` override the profile for one run, e.g. a
    local build remote before a template branch is pushed (decision 2026-11-26); a non-default remote must be a
    local path to a git repository or match the template pattern."""
    root = Path(root)
    data = profile_mod.load(root)
    remote = remote or data["template_remote"]["name"]
    branch = branch or data["template_remote"].get("branch", "main")
    url = git(root, "remote", "get-url", remote, check=False).strip()
    if not url:
        raise HarnessError(f"No git remote named {remote!r}; add the template repository as that remote")
    local = Path(url).expanduser()
    if not re.match(data["template_remote"]["pattern"], url, re.I) and not (local.is_dir() and ((local / ".git").exists() or (local / "HEAD").is_file())):
        raise HarnessError(f"Remote {remote} ({url}) is neither the template repository nor a local template clone")
    if git(root, "status", "--porcelain").strip():
        raise HarnessError("The working tree has uncommitted changes; commit or stash them first")
    git(root, "fetch", remote, branch)
    target = f"{remote}/{branch}"
    base = git(root, "merge-base", "HEAD", target).strip()
    changed = [p for p in git(root, "diff", "--name-only", base, target).splitlines() if p]
    if not changed:
        return {"status": "current", "changed": []}
    sections = core_paths.parse(git(root, "show", f"{target}:{core_paths.FILE}"))
    outside = [p for p in changed if core_paths.classify(sections, p) != "core"]
    if outside:
        raise HarnessError("Template error: the template changed paths outside the core, upgrade refused: " + ", ".join(outside))
    old_version = (root / "VERSION").read_text(encoding="utf-8").strip()
    new_version = git(root, "show", f"{target}:VERSION").strip()
    if major_change(old_version, new_version) and not allow_major:
        raise HarnessError(f"{old_version} -> {new_version} is a major change; it needs the tester's consent (--allow-major)")
    proc = subprocess.run(["git", "merge", "--no-ff", "--no-commit", target], cwd=root, capture_output=True, text=True)
    if proc.returncode != 0:
        git(root, "merge", "--abort", check=False)
        raise HarnessError("Merge conflict in core files (a core file was changed in the project); upgrade aborted. "
                           "Send the project change to the template as a pull request first.")
    try:
        if checks is None:
            migrations = after_merge_in_new_process(root)["migrations"]
        else:  # tests inject their checks; the migrations then run in this process
            migrations = apply_migrations(root)
            run_checks(root, checks)
        if migrations:
            git(root, "add", profile_mod.PROJECT)  # the migrated profile belongs to the upgrade commit
    except Exception:
        git(root, "merge", "--abort", check=False)
        git(root, "checkout", "HEAD", "--", profile_mod.PROJECT, check=False)  # a migration's edit; the tree was clean
        raise
    # --no-verify: the checks above already ran on the merged tree; the pre-commit hook would run the suite again
    git(root, "commit", "-q", "--no-verify", "-m", f"chore: upgrade harness core {old_version} -> {new_version}")
    return {"status": "upgraded", "from": old_version, "to": new_version, "changed": changed, "migrations": migrations}
