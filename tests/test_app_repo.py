"""The application code the roles read is the branch's latest code (decision 2026-12-03): fetch, fast-forward pull,
the commit recorded per run, the code map's distance and the changed areas, and the build against that code."""
import argparse
import json
import subprocess

import pytest

from conftest import write_json
from scripts import app_repo, doctor, project_cli
from scripts.common import HarnessError

GIT = ["git", "-c", "user.name=QA", "-c", "user.email=qa@example.com", "-c", "init.defaultBranch=develop",
       "-c", "commit.gpgsign=false"]


def git(repo, *args):
    return subprocess.run([*GIT, "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, path, text, message):
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    git(repo, "add", path)
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def app(deployed, tmp_path_factory):
    """The application repository around the harness (`<app>/qa`), its origin and a second clone that pushes to it."""
    repo = deployed.parent
    git(repo, "init", "-q", "-b", "develop")
    (repo / ".gitignore").write_text("qa/\nanswers.json\n")
    git(repo, "add", ".gitignore")
    first = commit(repo, "lib/search/search_cubit.dart", "class SearchCubit {}\n", "search")
    origin = tmp_path_factory.mktemp("origin") / "app.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(repo), str(origin)], check=True)
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "fetch", "-q", "origin")
    git(repo, "branch", "-q", "-u", "origin/develop")
    other = tmp_path_factory.mktemp("other") / "app"
    subprocess.run(["git", "clone", "-q", str(origin), str(other)], check=True)
    write_json(deployed / "config/areas.json", {"schema_version": 1, "areas": {
        "search": {"description": "Search", "suite": "Search", "paths": ["lib/search/"]},
        "product-list": {"description": "PLP", "suite": "Product list", "paths": ["lib/product_list/"]}}})
    (deployed / "docs").mkdir(exist_ok=True)
    (deployed / "docs/code-map.md").write_text(f"# Code map: App (commit {first[:12]})\n\nBranch `develop`, commit `{first}`\n")
    return {"repo": repo, "origin": origin, "other": other, "first": first}


def push_change(app, path, text, message):
    sha = commit(app["other"], path, text, message)
    git(app["other"], "push", "-q", "origin", "HEAD:develop")
    return sha


def test_sync_pulls_the_branch_and_records_the_code_the_roles_read(app, run_dir, deployed):
    fix = push_change(app, "lib/search/search_cubit.dart", "class SearchCubit { int count = 0; }\n", "fix: count")
    push_change(app, "lib/other/x.dart", "class X {}\n", "chore")
    newest = git(app["other"], "rev-parse", "HEAD")
    record = app_repo.sync(run_dir, deployed)
    assert record["status"] == "pulled" and record["pulled"] == 2 and record["commit"] == newest
    assert record["branch"] == "develop" and record["upstream"] == "origin/develop" and record["dirty_files"] == 0
    assert git(app["repo"], "merge-base", "--is-ancestor", fix, "HEAD") == ""
    code_map = record["code_map"]
    assert code_map["commit"] == app["first"] and code_map["commits_behind"] == 2
    assert code_map["changed_areas"] == {"search": 1, "unmapped": 1}
    assert json.loads((run_dir / "app-code.json").read_text())["commit"] == newest
    assert app_repo.changed_files(run_dir, ["search"], deployed) == ["lib/search/search_cubit.dart"]
    assert app_repo.changed_files(run_dir, ["product-list"], deployed) == []
    text = app_repo.summary(record)
    assert "pulled 2 commits" in text and "search 1" in text and "2 commits behind" in text
    again = app_repo.sync(run_dir, deployed)
    assert again["status"] == "current" and again["pulled"] == 0
    behind = push_change(app, "lib/search/a.dart", "class A {}\n", "more")
    skipped = app_repo.sync(run_dir, deployed, pull=False)
    assert skipped["status"] == "behind" and skipped["behind"] == 1 and skipped["commit"] != behind


def test_a_pull_git_refuses_stops_for_the_tester(app, run_dir, deployed):
    push_change(app, "lib/search/search_cubit.dart", "class SearchCubit { int a = 1; }\n", "remote")
    commit(app["repo"], "lib/search/local.dart", "class Local {}\n", "local work")
    record = app_repo.sync(run_dir, deployed)
    assert record["status"] == "blocked" and "pull --ff-only refused" in record["reason"] and record["ahead"] == 1
    assert "Stop:" in app_repo.summary(record)
    (app["repo"] / "lib/search/local.dart").write_text("class Local { }\n")
    assert app_repo.sync(run_dir, deployed, pull=False)["dirty_files"] == 1


def test_detached_head_no_upstream_and_failed_fetch_are_blocked(app, run_dir, deployed):
    git(app["repo"], "checkout", "-q", "--detach")
    assert "detached HEAD" in app_repo.sync(run_dir, deployed)["reason"]
    git(app["repo"], "checkout", "-q", "develop")
    git(app["repo"], "branch", "-q", "--unset-upstream")
    assert "no upstream" in app_repo.sync(run_dir, deployed)["reason"]
    git(app["repo"], "branch", "-q", "-u", "origin/develop")
    git(app["repo"], "remote", "set-url", "origin", str(app["origin"]) + "-gone")
    record = app_repo.sync(run_dir, deployed)
    assert record["status"] == "blocked" and record["reason"].startswith("git fetch failed")


def test_the_build_against_the_code_read(app, run_dir, deployed):
    assert app_repo.compare_build(run_dir, "ios", "abc1234", deployed) is None  # no sync yet
    built = push_change(app, "lib/search/b.dart", "class B {}\n", "build")
    push_change(app, "lib/search/c.dart", "class C {}\n", "after the build")
    app_repo.sync(run_dir, deployed)
    head = git(app["repo"], "rev-parse", "HEAD")
    assert app_repo.compare_build(run_dir, "ios", head[:8], deployed)["relation"] == "same"
    newer = app_repo.compare_build(run_dir, "ios", built, deployed)
    assert newer["relation"] == "code_newer" and newer["commits"] == 1
    git(app["other"], "checkout", "-q", "-b", "feature", built)
    side = commit(app["other"], "lib/search/d.dart", "class D {}\n", "side")
    git(app["other"], "push", "-q", "origin", "feature")
    git(app["repo"], "fetch", "-q", "origin")
    assert app_repo.compare_build(run_dir, "android", side, deployed)["relation"] == "not_on_branch"
    assert app_repo.compare_build(run_dir, "android", "0" * 40, deployed)["relation"] == "missing"
    assert app_repo.compare_build(run_dir, "android", None, deployed)["relation"] == "unknown"
    builds = json.loads((run_dir / "app-code.json").read_text())["builds"]
    assert builds["ios"]["relation"] == "code_newer" and builds["android"]["relation"] == "unknown"


def test_doctor_warns_about_a_stale_code_map(app, deployed):
    assert doctor.check_code_map(deployed)[0][0] == "OK"
    for n in range(app_repo.STALE_MAP_COMMITS):
        commit(app["repo"], "lib/search/many.dart", f"// {n}\n", f"change {n}")
    status, _, detail = doctor.check_code_map(deployed)[0]
    assert status == "WARN" and "/qa-init --refresh" in detail and "search" in detail
    (deployed / "docs/code-map.md").write_text("# Code map\n")
    assert "names no commit" in doctor.check_code_map(deployed)[0][2]
    (deployed / "docs/code-map.md").write_text("# Code map (commit 1234567)\n")
    assert "not in the application repository" in doctor.check_code_map(deployed)[0][2]


def test_no_application_repository(deployed, run_dir):
    with pytest.raises(HarnessError, match="No application repository"):
        app_repo.sync(run_dir, deployed)
    assert doctor.check_code_map(deployed) == []


def test_cli(app, run_dir, deployed, monkeypatch, capsys):
    monkeypatch.setattr(project_cli, "ROOT", deployed)
    monkeypatch.setattr(app_repo, "ROOT", deployed)
    push_change(app, "lib/search/e.dart", "class E {}\n", "e")
    ns = argparse.Namespace
    assert project_cli.cmd_app_repo(ns(op="sync", run=str(run_dir), no_pull=False)) == 0
    assert "pulled 1 commits" in capsys.readouterr().out
    assert project_cli.cmd_app_repo(ns(op="changed", run=str(run_dir), area=["search"])) == 0
    assert "lib/search/e.dart" in capsys.readouterr().out
    assert project_cli.cmd_app_repo(ns(op="changed", run=str(run_dir), area=["product-list"])) == 0
    assert "No file" in capsys.readouterr().out
    assert project_cli.cmd_app_repo(ns(op="status")) == 0
    assert json.loads(capsys.readouterr().out)["commits_behind"] == 1
    git(app["repo"], "checkout", "-q", "--detach")
    assert project_cli.cmd_app_repo(ns(op="sync", run=str(run_dir), no_pull=False)) == 3
