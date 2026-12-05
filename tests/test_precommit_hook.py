"""The pre-commit hook runs the suite in a deployment only for commits that stage core files (0.6.1).

First project, 2026-12-05: the clone ran without the hook because every run data commit would have run the suite,
so seven core fixes made there were committed untested and a hand edit of the guard broke it.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

from conftest import REPO, copy_core
from scripts import core_paths, doctor


def git(root: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-c", "user.name=QA", "-c", "user.email=qa@example.com", *args], cwd=root,
                          capture_output=True, text=True, env=env)


def committed_repo(root: Path) -> Path:
    git(root, "init", "-q")
    git(root, "add", "-A")
    assert git(root, "commit", "-q", "--no-verify", "-m", "start").returncode == 0
    return root


def test_the_template_runs_the_suite_for_every_commit(template):
    committed_repo(template)
    (template / "runs").mkdir()
    (template / "runs/a.json").write_text("{}")
    git(template, "add", "runs/a.json")
    assert core_paths.staged_core(template) is None
    assert core_paths.main(["needs-tests"], template) == 0


def test_a_deployment_skips_the_suite_without_staged_core_files(deployed):
    committed_repo(deployed)
    (deployed / "ledger").mkdir(exist_ok=True)
    (deployed / "ledger/executions.jsonl").write_text("{}\n")
    (deployed / "runs").mkdir(exist_ok=True)
    (deployed / "runs/r1.json").write_text("{}")
    git(deployed, "add", "ledger/executions.jsonl", "runs/r1.json")
    assert core_paths.staged_core(deployed) == []
    assert core_paths.main(["needs-tests"], deployed) == core_paths.SKIP_TESTS
    (deployed / "scripts/guards.py").write_text((deployed / "scripts/guards.py").read_text() + "\n# edit\n")
    git(deployed, "add", "scripts/guards.py")
    assert core_paths.staged_core(deployed) == ["scripts/guards.py"]
    assert core_paths.main(["needs-tests"], deployed) == 0


def test_a_renamed_core_file_counts_as_core(deployed):
    committed_repo(deployed)
    (deployed / "automation").mkdir(exist_ok=True)
    git(deployed, "mv", "scripts/frames.py", "automation/frames.py")
    assert core_paths.staged_core(deployed) == ["scripts/frames.py"]


def test_needs_tests_refuses_other_arguments(deployed):
    assert core_paths.main([], deployed) == 2


def fake_venv(root: Path, log: Path) -> None:
    """A .venv/bin/python that notes a pytest run and passes everything else to the real interpreter."""
    python = root / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    python.write_text(f'#!/bin/sh\nif [ "$1" = "-m" ] && [ "$2" = "pytest" ]; then echo pytest >> "{log}"; exit 0; fi\n'
                      f'exec "{sys.executable}" "$@"\n')
    python.chmod(python.stat().st_mode | stat.S_IXUSR)


def test_the_hook_runs_the_suite_only_for_core_commits(deployed, tmp_path):
    hook = deployed / ".githooks/pre-commit"
    hook.parent.mkdir(exist_ok=True)
    shutil.copy2(REPO / ".githooks/pre-commit", hook)
    log = tmp_path / "pytest.log"
    fake_venv(deployed, log)
    (deployed / ".gitignore").write_text(".venv/\n__pycache__/\n")
    committed_repo(deployed)
    git(deployed, "config", "core.hooksPath", ".githooks")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    runs = lambda: log.read_text().count("pytest") if log.exists() else 0

    (deployed / "ledger").mkdir(exist_ok=True)
    (deployed / "ledger/executions.jsonl").write_text("{}\n")
    git(deployed, "add", "ledger/executions.jsonl", env=env)
    result = git(deployed, "commit", "-q", "-m", "run data", env=env)
    assert result.returncode == 0 and runs() == 0 and "tests skipped" in result.stderr

    statuses = deployed / "config/statuses.json"
    statuses.write_text(statuses.read_text() + "\n")
    git(deployed, "add", "config/statuses.json", env=env)
    (deployed / "ledger/executions.jsonl").write_text("{}\n{}\n")
    # A commit of named paths stages into a temporary index: only the ledger row is committed, the staged core
    # file stays staged, so the suite is skipped.
    assert git(deployed, "commit", "-q", "-m", "ledger only", "ledger/executions.jsonl", env=env).returncode == 0
    assert runs() == 0
    assert git(deployed, "commit", "-q", "-m", "core fix", env=env).returncode == 0
    assert runs() == 1


def test_doctor_names_the_hook_scope(deployed, tmp_path):
    template = copy_core(tmp_path / "template")
    for root in (deployed, template):
        committed_repo(root)
        git(root, "config", "core.hooksPath", ".githooks")
    assert "core files" in doctor.check_git_hooks(deployed)[0][2]
    assert "every commit" in doctor.check_git_hooks(template)[0][2]
