import json
import subprocess

import pytest
from types import SimpleNamespace

from conftest import REPO
from scripts import doctor, profile
from scripts.common import read_json


def statuses(results):
    return {name: status for status, name, _ in results}


def test_profile_checks(template, deployed, tmp_path):
    from conftest import REPO, copy_core
    results, data = doctor.check_profile(copy_core(tmp_path / "t"))
    assert data is None and results[0][0] == "WARN"
    results, data = doctor.check_profile(deployed)
    assert statuses(results) == {"profile": "OK"} and data["project_slug"] == "fixture-shop"
    project = read_json(deployed / "config/project.json")
    project.update(project_slug="build", scenario_limit=None, run_budget={"tokens": None, "cost_usd": 1, "minutes": 1})
    project["ai_policy"]["confirmed"] = False
    project["tracker"]["project_key"] = ""
    (deployed / "config/project.json").write_text(json.dumps(project))
    found = statuses(doctor.check_profile(deployed)[0])
    assert found["profile.project_slug"] == found["profile.required"] == found["profile.ai_policy"] == "FAIL"
    assert found["profile.run_budget"] == "FAIL" and found["profile.interview"] == "WARN"
    (deployed / "config/project.json").write_text('{"modules": "x"}')
    assert doctor.check_profile(deployed)[0][0][0] == "FAIL"


def test_versions_use_enabled_modules(deployed):
    def runner(command, root, pattern=None):
        return None if ("maestro" in command or ".venv" in command) else "999.0"
    found = statuses(doctor.check_versions(deployed, profile.load(deployed)["modules"], runner))
    assert found["version maestro"] == "FAIL" and found["version claude-code"] == "FAIL"
    details = {name: detail for _, name, detail in doctor.check_versions(deployed, ["core"], runner)}
    assert "create the test venv" in details["version pytest"] and "venv" not in details["version herdr"]
    assert found["version check-tests"] == "OK" and "version playwright" not in found and found["update check"] == "WARN"
    (deployed / ".cache").mkdir(exist_ok=True)
    (deployed / ".cache/update-check.json").write_text(json.dumps({"checked_at": "2099-01-01T00:00:00Z"}))
    ok = statuses(doctor.check_versions(deployed, ["core"], lambda c, r, pattern=None: next(
        t["pinned"] for t in read_json(deployed / "config/tool-versions.json")["tools"].values() if t.get("version_command") == c)))
    assert "update check" not in ok and ok["version herdr"] == "OK"


def test_remote_patterns_for_template_and_deployments(deployed):
    defaults = read_json(deployed / "config/project.defaults.json")
    data = profile.load(deployed)
    assert doctor.check_remotes(deployed, data, defaults, {})[0][0] == "WARN"
    good = {"origin": "git@github.com:DroidsOnRoids/shop-qa.git", "template": "https://github.com/MichalWozniak92/qa-harness"}
    assert {s for s, _, _ in doctor.check_remotes(deployed, data, defaults, good)} == {"OK"}
    client = {"origin": "git@github.com:client-org/shop-qa.git"}
    assert doctor.check_remotes(deployed, data, defaults, client)[0][0] == "FAIL"
    swapped = {"origin": "https://github.com/MichalWozniak92/shop-qa", "template": "git@github.com:DroidsOnRoids/x.git"}
    assert {s for s, _, _ in doctor.check_remotes(deployed, data, defaults, swapped)} == {"FAIL"}
    assert doctor.check_remotes(deployed, None, defaults, {"origin": "https://github.com/michalwozniak92/qa-harness.git"})[0][0] == "OK"
    assert doctor.check_remotes(deployed, None, defaults, {"origin": "git@github.com:DroidsOnRoids/qa-harness.git"})[0][0] == "FAIL"
    disabled = {"template": {"fetch": "https://github.com/MichalWozniak92/qa-harness.git", "push": "DISABLED-no-push"}}
    assert doctor.check_remotes(deployed, data, defaults, disabled)[0][0] == "OK"
    client_fetch = {"template": {"fetch": "git@github.com:client-org/app.git", "push": "DISABLED-no-push"}}
    assert doctor.check_remotes(deployed, data, defaults, client_fetch)[0][0] == "FAIL"
    local = {"build": {"fetch": str(REPO), "push": str(REPO)}}
    assert doctor.check_remotes(deployed, data, defaults, local)[0][0] == "WARN"
    assert doctor.check_remotes(deployed, data, defaults, {"build": {"fetch": str(REPO), "push": "DISABLED"}})[0][0] == "OK"
    subprocess.run(["git", "init", "-q", str(deployed)], check=True)
    subprocess.run(["git", "-C", str(deployed), "remote", "add", "origin", "git@github.com:DroidsOnRoids/x.git"], check=True)
    url = "git@github.com:DroidsOnRoids/x.git"
    assert doctor.remotes(deployed) == {"origin": {"fetch": url, "push": url}}


def test_isolation_reports_global_content_and_memory(deployed, tmp_path):
    home = tmp_path / "home"
    (home / ".claude/skills/client-app").mkdir(parents=True)
    (home / ".claude/agents").mkdir()
    (home / ".claude/CLAUDE.md").write_text("Always do X")
    (home / ".claude/settings.json").write_text(json.dumps({"enabledPlugins": {"p@m": True, "q@m": False},
                                                            "hooks": {"SessionStart": []}}))
    (home / ".claude.json").write_text(json.dumps({"mcpServers": {"globalmcp": {}},
                                                   "claudeAiMcpEverConnected": ["claude.ai Atlassian", "claude.ai Drive"]}))
    found = statuses(doctor.check_isolation(deployed, home))
    details = {name: detail for status, name, detail in doctor.check_isolation(deployed, home)}
    assert found["claude.ai connectors"] == "WARN" and "refused by the guard" in details["claude.ai connectors"]
    assert found["auto memory"] == "OK" and found["auto memory (user)"] == "WARN"
    assert found["global CLAUDE.md"] == found["global skills"] == found["global MCP servers"] == "WARN"
    assert found["global plugins"] == found["global hooks"] == "WARN" and "global agents" not in found
    assert found["keychain readers"] == "OK"
    (deployed / ".claude/settings.local.json").write_text(json.dumps({"autoMemoryEnabled": True}))
    assert statuses(doctor.check_isolation(deployed, home))["auto memory"] == "FAIL"
    (deployed / "scripts/sneaky.py").write_text("ARGS = ['security', 'find-generic-password', '-s', 'x']\n")
    assert statuses(doctor.check_isolation(deployed, home))["keychain readers"] == "FAIL"


def test_settings_workspace_hooks_venv_and_herdr(deployed, tmp_path):
    assert doctor.check_settings(deployed)[0][0] == "OK"
    settings = read_json(deployed / ".claude/settings.json")
    settings["sandbox"]["enabled"] = False
    settings["env"].pop("CLAUDE_CODE_FORK_SUBAGENT")
    settings["permissions"]["deny"].remove("Agent(fork)")
    (deployed / ".claude/settings.json").write_text(json.dumps(settings))
    status, _, detail = doctor.check_settings(deployed)[0]
    assert status == "FAIL" and "Agent(fork)" in detail and "sandbox" in detail and "FORK" in detail
    home = tmp_path / "home"
    home.mkdir()
    assert doctor.check_workspace(deployed, home)[0][0] == "WARN"
    (home / ".claude.json").write_text(json.dumps({"projects": {str(deployed.resolve()): {"hasTrustDialogAccepted": True}}}))
    assert doctor.check_workspace(deployed, home)[0][0] == "OK"
    subprocess.run(["git", "init", "-q", str(deployed)], check=True)
    (deployed / "sub").mkdir()
    (home / ".claude.json").write_text(json.dumps({"projects": {str(deployed.resolve()): {"hasTrustDialogAccepted": True}}}))
    assert doctor.check_workspace(deployed / "sub", home)[0][0] == "OK"  # trust is keyed by the git top level
    assert doctor.check_git_hooks(deployed)[0][0] == "WARN"
    subprocess.run(["git", "-C", str(deployed), "config", "core.hooksPath", ".githooks"], check=True)
    assert doctor.check_git_hooks(deployed)[0][0] == "OK"
    assert doctor.check_dev_venv(deployed)[0][0] == "WARN"
    (deployed / ".venv/bin").mkdir(parents=True)
    (deployed / ".venv/bin/python").write_text("")
    (deployed / "requirements-dev.txt").write_text("# dev\npytest==9.2.0\npytest-xdist==3.8.0\n")
    seen = []
    def venv(argv, **kwargs):
        seen.append(argv[3:])
        return subprocess.CompletedProcess(argv, 0, "pytest-xdist\n", "")
    status, _, detail = doctor.check_dev_venv(deployed, venv)[0]
    assert status == "WARN" and "missing pytest-xdist" in detail and seen == [["pytest", "pytest-xdist"]]
    assert doctor.check_dev_venv(deployed, lambda argv, **k: subprocess.CompletedProcess(argv, 0, "", ""))[0][0] == "OK"
    assert statuses(doctor.check_herdr(home))["herdr notifications"] == "WARN"
    (home / ".config/herdr").mkdir(parents=True)
    (home / ".config/herdr/config.toml").write_text('[ui.toast]\n# comment\ndelivery = "system"\n')
    assert statuses(doctor.check_herdr(home))["herdr notifications"] == "OK"


def test_mobile_proxy_and_credentials(deployed, tmp_path):
    enabled = SimpleNamespace(returncode=0, stdout="Developer mode is currently enabled.", stderr="")
    disabled = SimpleNamespace(returncode=0, stdout="Developer mode is currently disabled.", stderr="")
    assert statuses(doctor.check_mobile(["mobile-ios"], lambda *a, **k: enabled))["Developer Tools security"] == "OK"
    assert statuses(doctor.check_mobile(["mobile-ios"], lambda *a, **k: disabled))["Developer Tools security"] == "FAIL"
    home = tmp_path / "home"
    assert doctor.check_proxy(home)[0][0] == "WARN"
    handshake = home / "Library/Application Support/com.proxyman.NSProxy/mcp-handshake.json"
    handshake.parent.mkdir(parents=True)
    handshake.write_text("{}")
    handshake.chmod(0o644)
    assert doctor.check_proxy(home)[0][0] == "FAIL"
    handshake.chmod(0o600)
    assert doctor.check_proxy(home)[0][0] == "OK"
    data = profile.load(deployed)
    data["test_commands"] = [{"name": "api", "runner": "pytest", "command": ["pytest"], "secrets": {"TOKEN": "api"}}]
    data["provenance_sources"] = [{"type": "github_actions", "id": "org/app", "keychain_service": "github"}]
    present = lambda args, **k: SimpleNamespace(returncode=0 if "qa-harness.fixture-shop.api" in args else 44, stdout="", stderr="")
    found = statuses(doctor.check_credentials(data, present))
    assert found["keychain qa-harness.fixture-shop.api"] == "OK" and found["keychain qa-harness.fixture-shop.github"] == "FAIL"
    data["provenance_sources"] = [{"type": "codemagic", "id": "app-1", "team_id": "team-1"}]  # default entry (0.7.5)
    assert statuses(doctor.check_credentials(data, present))["keychain qa-harness.fixture-shop.codemagic"] == "FAIL"
    data["provenance_sources"] = [{"type": "codemagic", "id": "app-1", "team_id": "team-1", "keychain_service": "cm-ci"}]
    assert list(statuses(doctor.check_credentials(data, present))) == ["keychain qa-harness.fixture-shop.api",
                                                                      "keychain qa-harness.fixture-shop.cm-ci"]


def test_claude_code_auto_updates_are_off_in_the_harness_and_reported_at_user_level(deployed, tmp_path):
    settings_path = deployed / ".claude/settings.json"
    settings = read_json(settings_path)
    settings["env"].pop("DISABLE_AUTOUPDATER", None)
    settings_path.write_text(json.dumps(settings))
    status, _, detail = doctor.check_settings(deployed)[0]
    assert status == "FAIL" and "env DISABLE_AUTOUPDATER must be 1" in detail
    settings["env"]["DISABLE_AUTOUPDATER"] = "1"
    settings_path.write_text(json.dumps(settings))
    assert doctor.check_settings(deployed)[0][0] == "OK"
    # One installation serves every project: a session outside the harness may still update it.
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude/settings.json").write_text(json.dumps({"autoMemoryEnabled": False}))
    found = {name: (s, d) for s, name, d in doctor.check_isolation(deployed, home)}
    assert found["auto-updates (user)"][0] == "WARN" and "DISABLE_AUTOUPDATER" in found["auto-updates (user)"][1]
    (home / ".claude/settings.json").write_text(json.dumps({"autoMemoryEnabled": False, "env": {"DISABLE_AUTOUPDATER": "1"}}))
    assert "auto-updates (user)" not in statuses(doctor.check_isolation(deployed, home))


@pytest.mark.slow
def test_full_run_and_render(deployed, monkeypatch):
    monkeypatch.setattr(doctor, "HOME", deployed)
    monkeypatch.setattr(doctor, "check_mobile", lambda modules: [("OK", "mobile", "stub")])
    monkeypatch.setattr(doctor, "check_devices", lambda data, modules: [("OK", "devices", "stub")])  # no real adb in tests
    results = doctor.run(deployed)
    names = {name for _, name, _ in results}
    assert {"python", "profile", "harness settings", "account registry rules", "auto memory", "workspace trust"} <= names
    assert any(name.startswith("Proxyman MCP") for name in names)
    text, code = doctor.render(results)
    assert text.splitlines()[-1].endswith("warnings") and code in (0, 1)
    assert {name for _, name, _ in doctor.run(deployed, versions_only=True)}.isdisjoint({"harness settings"})


def test_parent_claude_md_of_the_application_repository_is_reported(tmp_path):
    app = tmp_path / "app"
    harness = app / "qa"
    harness.mkdir(parents=True)
    (app / ".git").mkdir()
    assert doctor.check_parent_content(harness) == []
    (app / "CLAUDE.md").write_text("# App rules\nUse the app's commit skill.\n")
    (app / ".claude/rules").mkdir(parents=True)
    (app / ".claude/rules/style.md").write_text("x")
    found = {name: status for status, name, _ in doctor.check_parent_content(harness)}
    assert found == {"parent CLAUDE.md": "WARN", "parent .claude/rules": "WARN"}
