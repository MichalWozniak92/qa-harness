from datetime import datetime, timezone

from conftest import REPO
from scripts import tool_versions
from scripts.common import read_json

NOW = datetime(2026, 11, 26, tzinfo=timezone.utc)


def test_compare_installed_only_for_enabled_modules(template):
    data = tool_versions.load(template)
    # Claude Code updates itself and its pin follows; the test reads the pin instead of a literal.
    versions = {"claude --version": data["tools"]["claude-code"]["pinned"], "herdr --version": "0.9.4", "maestro --version": None}

    def runner(command, root, pattern=None):
        return versions.get(command, tool_versions.version_of(data["tools"][next(
            k for k, t in data["tools"].items() if t.get("version_command") == command)]["pinned"]))

    rows = {r["tool"]: r for r in tool_versions.compare_installed(data, ["core"], template, runner)}
    assert rows["claude-code"]["state"] == "ok" and rows["herdr"]["state"] == "mismatch"
    assert "playwright" not in rows and "xcode" not in rows and "proxyman" not in rows
    assert rows["check-tests"]["state"] == "skipped"
    rows = {r["tool"]: r for r in tool_versions.compare_installed(data, ["mobile-ios", "web"], template, runner)}
    assert rows["maestro"]["state"] == "missing" and rows["playwright"]["state"] == "ok" and "xcode" in rows  # local since step 7
    assert rows["playwright-chromium"]["state"] == "skipped" and rows["eslint"]["state"] == "ok"
    assert tool_versions.version_of("Xcode 27.2\nBuild version 27B52") == "27.2"
    adb = "Android Debug Bridge version 1.0.41\nVersion 36.0.0-13206524\n"
    assert tool_versions.version_of(adb, data["tools"]["android-platform-tools"]["version_pattern"]) == "36.0.0"
    assert tool_versions.version_of("nothing", r"Version (\d+)") is None
    assert tool_versions.run_version_command("definitely-not-a-tool --version", template) is None
    assert tool_versions.run_version_command("python3 --version", template)
    assert tool_versions.run_version_command("python3 -c 'import sys; sys.exit(3)'", template) is None


def test_latest_stable_skips_prereleases_and_young_releases():
    pairs = [("1.2.0", "2026-10-01T00:00:00Z"), ("1.3.0-beta.1", "2026-10-02T00:00:00Z"),
             ("1.4.0", "2026-11-24T00:00:00Z"), ("1.2.5", "2026-11-01T00:00:00Z"), ("latest", None)]
    assert tool_versions.latest_stable(pairs, NOW) == ("1.2.5", "2026-11-01T00:00:00Z")
    assert tool_versions.latest_stable([("2.0.0-rc1", None)], NOW) is None


def test_releases_parsers_for_each_source():
    def fetch(url):
        if "npmjs" in url:
            return {"time": {"created": "x", "modified": "y", "1.0.0": "2026-01-01T00:00:00Z"}}
        if "pypi" in url:
            return {"releases": {"9.2.0": [{"upload_time_iso_8601": "2026-10-27T00:00:00Z"}], "9.3.0": []}}
        if "github" in url:
            return [{"tag_name": "v2.92.0", "published_at": "2026-10-01T00:00:00Z"},
                    {"tag_name": "jq-1.8.0-rc1", "published_at": "2026-10-01T00:00:00Z"},
                    {"tag_name": "v3.0.0", "published_at": "2026-10-01T00:00:00Z", "prerelease": True}]
        if "brew" in url:
            return {"versions": {"stable": "9.0.1"}}
        return [{"version": "v24.13.0", "date": "2026-10-01", "lts": "Krypton"}, {"version": "v25.0.0", "date": "2026-10-01", "lts": False}]

    assert tool_versions.releases("npm:@scope/pkg", fetch) == [("1.0.0", "2026-01-01T00:00:00Z")]
    assert tool_versions.releases("pypi:pytest", fetch) == [("9.2.0", "2026-10-27T00:00:00Z")]
    assert tool_versions.releases("github:cli/cli", fetch) == [("2.92.0", "2026-10-01T00:00:00Z")]
    assert tool_versions.releases("brew:ffmpeg", fetch) == [("9.0.1", None)]
    assert tool_versions.releases("node-dist", fetch) == [("24.13.0", "2026-10-01T00:00:00Z")]
    assert tool_versions.releases("none", fetch) == []


def test_check_updates_reports_newer_major_errors_and_writes_cache(template):
    def fetch(url):
        if "agent-device" in url:
            return {"time": {"0.22.0": "2026-11-01T00:00:00Z", "0.21.40": "2026-11-01T00:00:00Z"}}
        if "anthropic-ai" in url:
            raise OSError("offline")
        if "ffmpeg" in url:
            return {"versions": {"stable": "9.0.1"}}
        if "check-tests" in url:
            return {"time": {}}
        return {"time": {}, "releases": {}} if ("npmjs" in url or "pypi" in url) else []

    rows = {r["tool"]: r for r in tool_versions.check_updates(template, fetch, NOW)}
    assert rows["agent-device"]["state"] == "newer" and rows["agent-device"]["needs_consent"]
    assert rows["claude-code"]["state"] == "error" and rows["xcode"]["state"] == "notify_only"
    assert rows["ffmpeg"]["state"] == "current" and rows["check-tests"]["state"] == "unknown"
    assert read_json(template / tool_versions.CHECK_CACHE)["checked_at"].startswith("2026-11-26")
    assert tool_versions.last_check_age_days(template, NOW) == 0
    text = tool_versions.render_updates(list(rows.values()))
    pinned = read_json(REPO / "config/tool-versions.json")["tools"]["agent-device"]["pinned"]
    assert f"NEWER agent-device: {pinned} -> 0.22.0 (major: needs consent)" in text and "ERROR claude-code" in text


def test_major_change_rules_and_missing_cache(template):
    assert tool_versions._major_change("0.21.39", "0.22.0") and not tool_versions._major_change("0.21.39", "0.21.40")
    assert tool_versions._major_change("2.1.0", "3.0.0") and not tool_versions._major_change("2.1.0", "2.9.0")
    assert tool_versions.last_check_age_days(template) is None
    (template / ".cache").mkdir()
    (template / tool_versions.CHECK_CACHE).write_text("{}")
    assert tool_versions.last_check_age_days(template) is None
    rows = [{"tool": "x", "state": "newer", "pinned": "1", "latest": "2", "age_unknown": True}]
    assert "publish date unknown" in tool_versions.render_updates(rows)
