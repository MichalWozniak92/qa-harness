import json
import subprocess

import pytest

from conftest import answers, write_answers
from scripts import init_project, profile
from scripts.common import HarnessError, read_json


def test_template_mode_has_no_project(template):
    assert not profile.has_project(template)
    with pytest.raises(HarnessError, match="qa-init"):
        profile.load(template)
    data = profile.load(template, require_project=False)
    assert data["modules"] == ["core", "discovery", "test-data", "postman", "automation"]


def test_defaults_carry_section_15_values(template):
    data = profile.load(template, require_project=False)
    assert data["device_health"]["battery_min_pct"] == 30
    assert data["artifact_keep_on_pass"] == "critical"
    assert (data["eval_k"], data["traces_pass_sample"], data["context_threshold_pct"]) == (3, 5, 60)
    assert (data["jira_sync_window_months"], data["enrich_backfill_limit"], data["enrich_batch_size"]) == (24, 500, 20)
    assert (data["db_max_staleness_hours"], data["stats_max_rows"], data["retention_days"]) == (4, 50, 30)
    assert data["tracker"]["comment_format"] == "markdown" and data["tracker"]["jira_comment_publish"] == "draft"
    assert data["figma_export"] == "manual" and data["artifact_language"] == "en"
    for field in ("critical_paths", "env_dependencies", "retest_statuses", "ui_work_labels", "suite_pr_max_minutes",
                  "project_slug", "ac_location", "provenance_sources", "device_health", "test_commands", "modules"):
        assert field in data


def test_interview_without_web_and_api_enables_neither(deployed):
    data = profile.load(deployed)
    assert "web" not in data["modules"] and "api" not in data["modules"]
    assert {"mobile-ios", "mobile-android", "proxy", "log-triage", "postman", "automation"} <= set(data["modules"])
    assert {"miro", "lucid", "design", "ux-a11y"}.isdisjoint(data["modules"])
    mcp = read_json(deployed / ".mcp.json")["mcpServers"]
    assert list(mcp) == ["proxyman"]
    assert profile.platforms(data) == ["ios", "android"]
    assert (deployed / "docs/project-profile.md").read_text().count("web") == 0
    assert "Modules enabled" in (deployed / "docs/decision-log.md").read_text()
    assert (deployed / "docs/agents-registry.md").is_file()
    project = read_json(deployed / "config/project.json")
    assert "device_health" not in project  # only values that differ from the defaults


def test_module_rules_for_web_api_links_and_opt_outs(tmp_path):
    catalog = read_json(init_project.ROOT / "config/modules.json")
    mods = init_project.resolve_modules({"platforms": ["web", "api"], "miro_links": ["x"], "design": True,
                                         "automation": False}, catalog)
    assert {"web", "api", "miro", "design", "log-triage"} <= set(mods)
    assert "automation" not in mods and "proxy" not in mods and "lucid" not in mods
    assert init_project.resolve_modules({"platforms": [], "lucid_links": ["l"], "ux_a11y": True}, catalog)[-2:] == ["lucid", "ux-a11y"]


def test_change_adds_and_removes_modules(deployed, tmp_path):
    with pytest.raises(HarnessError, match="--change"):
        init_project.apply(write_answers(tmp_path, answers()), deployed)
    result = init_project.apply(write_answers(tmp_path, answers(platforms=["ios", "web"])), deployed, change=True)
    assert result["added"] == ["web"] and set(result["removed"]) == {"mobile-android"}
    assert "Modules changed: +web, -mobile-android" in (deployed / "docs/decision-log.md").read_text()


def test_init_rejects_bad_answers_and_rolls_back(template, tmp_path):
    with pytest.raises(HarnessError, match="Invalid interview"):
        init_project.apply(write_answers(tmp_path, {"project_name": "x"}), template)
    with pytest.raises(HarnessError, match="--change needs"):
        init_project.apply(write_answers(tmp_path, answers()), template, change=True)
    bad = answers(profile={"tracker": {"comment_format": "html"}})
    with pytest.raises(HarnessError, match="Invalid project profile"):
        init_project.apply(write_answers(tmp_path, bad), template)
    assert not (template / "config/project.json").exists()


def test_init_excludes_harness_from_app_repo(tmp_path):
    from conftest import copy_core
    app = tmp_path / "app"
    app.mkdir()
    subprocess.run(["git", "init", "-q", str(app)], check=True)
    root = copy_core(app / "qa")
    result = init_project.apply(write_answers(tmp_path, answers()), root)
    exclude = (app / ".git/info/exclude").read_text()
    assert "/qa/" in exclude.splitlines() and result["excluded_in"].endswith("exclude")
    init_project.exclude_from_app_repo(root)
    assert exclude.count("/qa/") == (app / ".git/info/exclude").read_text().count("/qa/")


def test_issue_keys_environments_and_keychain_names(deployed):
    data = profile.load(deployed)
    assert profile.issue_key("qat-12", data) == "QAT-12"
    assert profile.issue_key("https://fixture.atlassian.net/browse/QAT-7", data) == "QAT-7"
    for bad in ("XYZ-1", "QAT-0", "https://fixture.atlassian.net/browse/QAT-7?x=1", "https://evil.example/browse/QAT-7",
                "https://fixture.atlassian.net/issues/QAT-7", "http://fixture.atlassian.net/browse/QAT-7"):
        with pytest.raises(HarnessError):
            profile.issue_key(bad, data)
    custom = dict(data, tracker=dict(data["tracker"], issue_key_pattern=r"QAT-\d+"))
    assert profile.issue_key("QAT-5", custom) == "QAT-5"
    with pytest.raises(HarnessError):
        profile.issue_key("QAT-x", custom)
    assert profile.check_environment(None, data) == "staging"
    for bad in ("prod", "prod-eu", "test"):
        with pytest.raises(HarnessError):
            profile.check_environment(bad, data)
    assert not profile.is_production("product-dev", data)
    assert profile.keychain_service(data, "jira") == "qa-harness.fixture-shop.jira"
    with pytest.raises(HarnessError):
        profile.keychain_service(data, "Jira.Token")
    with pytest.raises(HarnessError):
        profile.keychain_service(dict(data, project_slug=""), "jira")
    assert profile.check_environment(None, dict(data, default_environment=None)) is None


def test_deep_merge_replaces_lists_and_merges_dicts():
    merged = profile.deep_merge({"a": {"b": 1, "c": [1]}, "d": 1}, {"a": {"c": [2]}, "e": 2})
    assert merged == {"a": {"b": 1, "c": [2]}, "d": 1, "e": 2}
    assert json.dumps(profile.deep_merge([1], [2])) == "[2]"
