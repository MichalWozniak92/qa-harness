import json
import shutil
import subprocess

import pytest

from conftest import REPO, answers, write_answers
from scripts import core_paths, init_project, upgrade
from scripts.common import HarnessError

GIT = ["git", "-c", "user.email=qa@example.invalid", "-c", "user.name=qa", "-c", "commit.gpgsign=false"]


def git(cwd, *args):
    return subprocess.run([*GIT, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def tracked_files():
    return [p for p in git(REPO, "ls-files").splitlines() if p]


def test_parse_and_classify():
    sections = core_paths.parse("[core]\nscripts/\n.claude/agents/\n!.claude/agents/project-*\nconfig/*.schema.json\n[project]\nconfig/project.json\n.claude/agents/project-*\n")
    assert core_paths.classify(sections, "scripts/a/b.py") == "core"
    assert core_paths.classify(sections, ".claude/agents/planner.md") == "core"
    assert core_paths.classify(sections, ".claude/agents/project-x.md") == "project"
    assert core_paths.classify(sections, "config/plan.schema.json") == "core"
    assert core_paths.classify(sections, "config/sub/plan.schema.json") is None
    assert core_paths.classify(sections, "scripts") is None
    with pytest.raises(HarnessError):
        core_paths.parse("scripts/\n[core]\n")
    with pytest.raises(HarnessError):
        core_paths.parse("[core]\nscripts/\n")


def test_core_and_project_paths_are_disjoint_and_cover_the_template():
    sections = core_paths.load(REPO)
    for pattern in sections["project"]:
        sample = pattern.rstrip("/").replace("*", "x") + ("/file" if pattern.endswith("/") else "")
        assert core_paths.classify(sections, sample) == "project", pattern
    deployment = (REPO / "config/project.json").is_file()  # a deployed clone also tracks its project files
    allowed = {"core", "project"} if deployment else {"core"}
    for path in tracked_files():
        assert core_paths.classify(sections, path) in allowed, f"{path} is tracked but classified as neither {allowed}"


def test_files_written_by_init_are_project_paths(deployed):
    sections = core_paths.load(REPO)
    for name in ("config/project.json", ".mcp.json", "docs/project-profile.md", "docs/decision-log.md", "docs/agents-registry.md"):
        assert (deployed / name).is_file() and core_paths.classify(sections, name) == "project", name


@pytest.fixture
def repos(tmp_path):
    """A template repository and a deployment cloned from it, with project files committed."""
    template = tmp_path / "template"
    for name in ("config", "scripts", "migrations", ".claude", "qa.py", "VERSION", "README.md"):
        source = REPO / name
        if source.is_dir():
            shutil.copytree(source, template / name, ignore=shutil.ignore_patterns("__pycache__", "*.local.*", "project.json"))
        else:
            shutil.copy2(source, template / name)
    (template / "VERSION").write_text("0.1.0\n")  # independent of the repository's own version
    git(template, "init", "-q", "-b", "main")
    git(template, "add", "-A")
    git(template, "commit", "-qm", "template 0.1.0")
    deployment = tmp_path / "app" / "qa"
    git(tmp_path, "clone", "-q", "-o", "template", str(template), str(deployment))
    init_project.apply(write_answers(tmp_path, answers()), deployment)
    git(deployment, "add", "-A")
    git(deployment, "commit", "-qm", "discovery")
    return template, deployment


def bump(template, path, text, version="0.1.1"):
    (template / path).parent.mkdir(parents=True, exist_ok=True)
    (template / path).write_text(text)
    (template / "VERSION").write_text(version + "\n")
    git(template, "add", "-A")
    git(template, "commit", "-qm", f"core {version}")


@pytest.mark.slow
def test_upgrade_merges_core_and_runs_migrations(repos):
    template, deployment = repos
    assert upgrade.upgrade(deployment, checks=[])["status"] == "current"
    bump(template, "scripts/new_tool.py", "X = 1\n")
    bump(template, "migrations/profile/0001_add_label.py",
         "def migrate(project, root):\n    project['ui_work_labels'] = ['ui']\n    return project\n", "0.1.2")
    result = upgrade.upgrade(deployment, checks=[])
    assert result["status"] == "upgraded" and result["to"] == "0.1.2" and result["migrations"] == ["0001_add_label"]
    project = json.loads((deployment / "config/project.json").read_text())
    assert project["ui_work_labels"] == ["ui"] and project["applied_migrations"] == ["0001_add_label"]
    assert (deployment / "scripts/new_tool.py").is_file() and "upgrade harness core" in git(deployment, "log", "-1", "--format=%s")


@pytest.mark.slow
def test_upgrade_from_a_local_build_remote_and_branch(repos, tmp_path):
    """Decision 2026-11-26: before a template branch is pushed, a local remote and branch override the profile."""
    template, deployment = repos
    git(template, "checkout", "-q", "-b", "build/next")
    bump(template, "scripts/next_tool.py", "Z = 3\n", "0.1.3")
    git(deployment, "remote", "add", "build", str(template))
    result = upgrade.upgrade(deployment, checks=[], remote="build", branch="build/next")
    assert result["status"] == "upgraded" and result["to"] == "0.1.3" and (deployment / "scripts/next_tool.py").is_file()
    plain = tmp_path / "not-a-repo"
    plain.mkdir()
    git(deployment, "remote", "add", "stray", str(plain))
    with pytest.raises(HarnessError, match="neither the template repository"):
        upgrade.upgrade(deployment, checks=[], remote="stray")


@pytest.mark.slow
def test_upgrade_refuses_template_changes_in_project_paths_and_dirty_trees(repos):
    template, deployment = repos
    (deployment / "notes.txt").write_text("x")
    with pytest.raises(HarnessError, match="uncommitted"):
        upgrade.upgrade(deployment, checks=[])
    (deployment / "notes.txt").unlink()
    bump(template, "docs/decision-log.md", "template must not touch this\n")
    with pytest.raises(HarnessError, match="Template error"):
        upgrade.upgrade(deployment, checks=[])


@pytest.mark.slow
def test_upgrade_aborts_on_conflict_failed_checks_and_major_versions(repos):
    template, deployment = repos
    (deployment / "scripts/common.py").write_text("# local change\n")
    git(deployment, "commit", "-qam", "local core change")
    bump(template, "scripts/common.py", "# template change\n")
    head = git(deployment, "rev-parse", "HEAD")
    with pytest.raises(HarnessError, match="conflict"):
        upgrade.upgrade(deployment, checks=[])
    assert git(deployment, "rev-parse", "HEAD") == head and not git(deployment, "status", "--porcelain").strip()
    git(deployment, "reset", "-q", "--hard", "HEAD~1")
    with pytest.raises(HarnessError, match="Check failed"):
        upgrade.upgrade(deployment, checks=[["python3", "-c", "import sys; sys.exit(1)"]])
    assert git(deployment, "rev-parse", "HEAD") != "" and not git(deployment, "status", "--porcelain").strip()
    bump(template, "scripts/other.py", "Y = 2\n", "1.0.0")
    with pytest.raises(HarnessError, match="major"):
        upgrade.upgrade(deployment, checks=[])
    assert upgrade.upgrade(deployment, allow_major=True, checks=[])["to"] == "1.0.0"


def test_upgrade_needs_the_template_remote_and_valid_versions(deployed):
    subprocess.run(["git", "init", "-q", str(deployed)], check=True)
    with pytest.raises(HarnessError, match="No git remote"):
        upgrade.upgrade(deployed, checks=[])
    git(deployed, "remote", "add", "template", "git@github.com:someone-else/qa.git")
    with pytest.raises(HarnessError, match="neither the template repository nor a local template clone"):
        upgrade.upgrade(deployed, checks=[])
    assert upgrade.major_change("0.1.0", "0.2.0") and not upgrade.major_change("1.1.0", "1.9.0")
    with pytest.raises(HarnessError):
        upgrade.major_change("x", "1.0")
    assert upgrade.default_checks(deployed)[1][-2:] == ["doctor", "--versions"]


def test_upgrade_tests_run_in_parallel_when_the_venv_has_xdist(deployed):
    import subprocess as sp
    ok = lambda *a, **k: sp.CompletedProcess(a, 0, "", "")
    missing = lambda *a, **k: sp.CompletedProcess(a, 1, "", "No module named xdist")
    assert upgrade.default_checks(deployed, ok)[0][-3:] == ["--no-cov", "-n", "auto"]
    assert upgrade.default_checks(deployed, missing)[0][-1] == "--no-cov"
