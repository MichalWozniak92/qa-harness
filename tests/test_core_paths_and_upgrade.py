import json
import shutil
import subprocess
import sys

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
def test_upgrade_runs_the_checks_of_the_merged_code_in_a_new_process(repos, tmp_path):
    """0.5.8: the first upgrade to 0.5.7 ran the old process's checks (serial, with coverage) instead of the merged ones."""
    template, deployment = repos
    (deployment / ".git/info/exclude").write_text("__pycache__/\n")  # a deployment's .gitignore has it
    marker = tmp_path / "merged-checks-ran"
    override = ("\n\ndef default_checks(root, runner=None):  # the template's new checks\n"
                f"    return [[sys.executable, '-c', \"import pathlib; pathlib.Path(r'{marker}').write_text('merged')\"]]\n")
    bump(template, "scripts/upgrade.py", (template / "scripts/upgrade.py").read_text() + override)
    bump(template, "migrations/profile/0001_add_label.py",
         "def migrate(project, root):\n    project['ui_work_labels'] = ['ui']\n    return project\n", "0.1.2")
    result = upgrade.upgrade(deployment)  # no injected checks: the merged code runs its own
    assert marker.read_text() == "merged" and result["status"] == "upgraded" and result["migrations"] == ["0001_add_label"]
    assert not git(deployment, "status", "--porcelain", "-uno").strip()  # the migrated profile is in the upgrade commit
    assert "ui_work_labels" in git(deployment, "show", "HEAD:config/project.json")
    failing = override.replace("write_text('merged')", "write_text('failed'); raise SystemExit(3)")
    bump(template, "scripts/upgrade.py", (template / "scripts/upgrade.py").read_text() + failing, "0.1.3")
    bump(template, "migrations/profile/0002_more.py",
         "def migrate(project, root):\n    project['ui_work_labels'] = ['x']\n    return project\n", "0.1.3")
    head = git(deployment, "rev-parse", "HEAD")
    with pytest.raises(HarnessError, match="merged code"):
        upgrade.upgrade(deployment)
    assert marker.read_text() == "failed" and git(deployment, "rev-parse", "HEAD") == head
    assert not git(deployment, "status", "--porcelain", "-uno").strip()  # merge and migrated profile both undone


def test_after_merge_runs_migrations_and_the_default_checks(deployed, monkeypatch):
    monkeypatch.setattr(upgrade, "default_checks", lambda root: [["true", "ok"]])
    assert upgrade.after_merge(deployed) == {"migrations": [], "checks": ["ok"]}
    monkeypatch.setattr(upgrade, "default_checks", lambda root: [["false", "bad"]])
    with pytest.raises(HarnessError, match="Check failed after the upgrade: false bad"):
        upgrade.after_merge(deployed)


def test_after_merge_in_a_new_process_reports_a_missing_result(tmp_path):
    with pytest.raises(HarnessError, match="no result"):
        upgrade.after_merge_in_new_process(tmp_path, python="true")
    with pytest.raises(HarnessError, match="merged code"):
        upgrade.after_merge_in_new_process(tmp_path, python="false")


@pytest.mark.slow
def test_core_drift_names_core_files_a_deployment_changed_since_its_last_upgrade(repos, monkeypatch):
    """0.5.8: a clone's superagent fixed core files three times; doctor and the session start warn about them."""
    from scripts import doctor, guards
    template, deployment = repos
    (deployment / ".git/info/exclude").write_text("__pycache__/\n")
    found = core_paths.drift(deployment)  # never upgraded: the merge base with the template remote
    assert found["files"] == [] and found["base"] == git(template, "rev-parse", "HEAD").strip()
    assert doctor.check_core_drift(deployment)[0][0] == "OK"
    assert guards.session_start({"source": "startup"}, deployment, {}) is None
    bump(template, "scripts/new_tool.py", "X = 1\n")
    upgrade.upgrade(deployment, checks=[])
    upgraded = git(template, "rev-parse", "HEAD").strip()
    bump(template, "scripts/later_tool.py", "Y = 1\n", "0.1.2")
    git(deployment, "fetch", "-q", "template")  # a newer template is not drift
    assert core_paths.drift(deployment) == {"base": upgraded, "files": []}
    git(deployment, "merge", "--no-ff", "--no-commit", "template/main")  # an upgrade's checks run before its commit
    assert core_paths.drift(deployment) == {"base": git(template, "rev-parse", "HEAD").strip(), "files": []}
    git(deployment, "merge", "--abort")
    (deployment / "scripts/common.py").write_text((deployment / "scripts/common.py").read_text() + "# local fix\n")
    git(deployment, "commit", "-qam", "fix: a core fix made in the deployment")
    (deployment / "scripts/qa_new.py").write_text("Z = 1\n")  # new and uncommitted
    (deployment / "docs/notes.md").write_text("project file\n")
    found = core_paths.drift(deployment)
    assert found == {"base": upgraded, "files": ["scripts/common.py", "scripts/qa_new.py"]}
    status, name, detail = doctor.check_core_drift(deployment)[0]
    assert status == "WARN" and "scripts/common.py, scripts/qa_new.py" in detail and "template" in detail
    warning = guards.session_start({"source": "startup"}, deployment, {})
    assert warning["systemMessage"] == warning["hookSpecificOutput"]["additionalContext"] and "git format-patch" in detail
    assert guards.session_start({"source": "startup"}, deployment, {"QA_ROLE": "exec-ios"}) is None
    assert guards.session_start({"source": "compact"}, deployment, {}) is None
    many = core_paths.drift_message({"base": "a" * 40, "files": [f"scripts/f{i}.py" for i in range(15)]})
    assert "and 3 more" in many and "aaaaaaaaaaaa " in many


def test_core_drift_is_silent_outside_a_deployment(tmp_path, deployed, monkeypatch):
    from conftest import copy_core
    from scripts import guards
    plain = copy_core(tmp_path / "template-mode")
    git(plain, "init", "-q")
    assert core_paths.drift(plain) is None  # the template has no profile (not REPO: in a deployment it has one)
    assert core_paths.drift(deployed) is None  # not a git repository
    assert core_paths.template_base(tmp_path) is None
    monkeypatch.setattr(core_paths, "drift", lambda root: (_ for _ in ()).throw(RuntimeError("git broke")))
    assert guards.core_drift_warning(deployed) is None
    monkeypatch.setattr(core_paths.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(OSError("no git")))
    assert core_paths._git(tmp_path, "status") is None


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


def test_a_failed_check_shows_its_failing_lines_not_only_the_last_ones(tmp_path):
    """Change request of the first deployment (2026-12-07, hit again in build step 8): doctor's FAIL rows lay above the
    last 15 lines of `doctor --versions`, so the upgrade said "2 failed" without the reason."""
    doctor = ["OK version a"] * 3 + ["FAIL version xcode: installed 27.3, pinned 27.2"] + ["OK version b"] * 30 + \
        ["FAIL version swift: installed 6.4.4, pinned 6.4.2"] + ["OK remote x"] * 20 + ["2 failed, 1 warnings"]
    shown = upgrade.failing_lines("\n".join(doctor))
    assert shown[:2] == ["FAIL version xcode: installed 27.3, pinned 27.2", "FAIL version swift: installed 6.4.4, pinned 6.4.2"]
    assert shown[-1] == "2 failed, 1 warnings" and len(shown) == 2 + upgrade.CONTEXT_LINES
    pytest_out = ["....F", "=========================== short test summary info ============================",
                  "FAILED tests/test_x.py::test_y - AssertionError: no", "ERROR tests/test_z.py - ImportError",
                  "1 failed, 1 error, 1520 passed in 90.1s"] + ["warning line"] * 20
    picked = upgrade.failing_lines("\n".join(pytest_out), context=2)
    assert picked[:3] == pytest_out[2:5] and picked[-2:] == ["warning line"] * 2
    many = upgrade.failing_lines("\n".join(f"FAIL row {n}" for n in range(60)), limit=5, context=1)
    assert many[0] == "(55 more failing lines not shown)" and many[1:6] == [f"FAIL row {n}" for n in range(5)]
    script = "print('FAIL version xcode: installed 27.3'); [print('OK', i) for i in range(40)]; raise SystemExit(1)"
    with pytest.raises(HarnessError, match="FAIL version xcode: installed 27.3"):
        upgrade.run_checks(tmp_path, [[sys.executable, "-c", script]])
