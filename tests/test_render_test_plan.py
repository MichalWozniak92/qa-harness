"""Test plan renderer: schema, source and assumption rules, the model literal, versions, PDF printing."""
from __future__ import annotations

import copy
import json
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import REPO
from scripts import render_test_plan as rtp
from scripts.common import HarnessError, read_json
from scripts.jsonschema_lite import check_schema, validate

SCHEMA = read_json(REPO / "config/test-plan.schema.json")
TEMPLATE_HTML = (REPO / "templates/test_plan_generator_v7.html").read_text(encoding="utf-8")
PDFTOTEXT = shutil.which("pdftotext") or ("/opt/homebrew/bin/pdftotext" if Path("/opt/homebrew/bin/pdftotext").is_file() else None)


def sample_model() -> dict:
    return {
        "appName": "Shop", "appType": "Mobile application", "release": "1.4.0", "technology": "Flutter",
        "osVersions": "iOS 17-18, Android 12-15", "preparedBy": "QA team", "status": "Draft for review",
        "jiraLink": "tracker.example.com/projects/SHOP",
        "metaEnabled": True, "objectivesEnabled": True, "scopeEnabled": True, "testTypesEnabled": True,
        "environmentEnabled": True, "milestonesEnabled": True, "risksEnabled": True,
        "introText": "Testing confirms that Shop 1.4.0 lets customers browse, pay and track orders.",
        "scopeIntroText": "Testing covers the modules named in the release scope document.",
        "objectives": ["Verify checkout with card and voucher payments.", "Confirm order tracking after payment."],
        "modules": ["Catalog", "Cart", "Checkout", "Order tracking"],
        "languagesEnabled": True, "languagesIntro": "Shop ships in two languages.",
        "languages": [
            {"name": "English", "locale": "en-GB", "role": "Primary", "coverage": "Full functional coverage"},
            {"name": "German", "locale": "de-DE", "role": "Secondary", "coverage": "Translation completeness and layout"},
        ],
        "languageNotes": ["Prices use the currency format of the locale."],
        "providersEnabled": True, "providersIntro": "Shop calls one external payment gateway.",
        "providers": [{"name": "Payment gateway", "area": "Payments", "verified": "Sandbox payments and declines",
                       "excluded": "Gateway-hosted screens"}],
        "providersNote": "Gateway defects are forwarded to the product owner.",
        "outScopeEnabled": True, "outScopeIntro": "Excluded by the release scope document.",
        "outScope": [{"area": "Load testing", "note": "Not part of the release scope."}],
        "criteriaEnabled": True, "criteriaIntro": "Builds enter and leave testing on these criteria.",
        "entryCriteria": ["The build comes with release notes."], "exitCriteria": ["No open blocker defects."],
        "assumptionsEnabled": True, "assumptionsIntro": "The plan depends on these assumptions.",
        "assumptions": [{"item": "A payment sandbox account is available.", "owner": "Product owner"}],
        "testTypes": [{"type": "Functional", "freq": "Every sprint"}, {"type": "Regression", "freq": "Before each release"}],
        "accessibilityEnabled": True, "accessibilityTarget": "WCAG 2.2 Level AA",
        "accessibilityIntro": "Accessibility checks follow the target named in the contract.",
        "accessibilityGroups": [{"title": "Perceivable", "items": ["1.1.1 Non-text Content", "1.4.3 Contrast (Minimum)"]}],
        "environments": "Staging", "platforms": "Android and iOS", "iosVersions": "17 and 18", "androidVersions": "12-15",
        "devices": [{"device": "iPhone 15", "os": "iOS 18"}, {"device": "Pixel 8", "os": "Android 15"}],
        "milestones": [{"id": "M1", "date": "DD.MM.YYYY", "desc": "Sprint 2 results for acceptance tests."},
                       {"id": "M2", "date": "15.03.2027", "desc": "Release candidate sign-off."}],
        "risks": [{"name": "Payment gateway migration", "level": "High",
                   "mitigation": "Regression of all payment paths after the switch."}],
        "notesEnabled": True,
        "notes": "Mitigations beyond the agreed scope need a separate estimate.\n\nScope changes are agreed with the product owner.",
    }


def sample_doc() -> dict:
    scope_doc = "docs/source/release-scope.pdf p. 2"
    sources = {ptr: scope_doc for ptr in (
        "/introText", "/objectives", "/scopeIntroText", "/outScopeIntro", "/outScope", "/criteriaIntro",
        "/entryCriteria", "/exitCriteria/0", "/release", "/milestones", "/notes")}
    sources.update({
        "/modules": "docs/code-map.md", "/technology": "docs/code-map.md", "/osVersions": "docs/code-map.md",
        "/languagesIntro": "interview 2026-11-20", "/languages": "interview 2026-11-20", "/languageNotes/0": "interview 2026-11-20",
        "/providersIntro": "docs/code-map.md", "/providers/0": "docs/code-map.md", "/providersNote": "interview 2026-11-20",
        "/assumptionsIntro": "interview 2026-11-20", "/assumptions/0": "interview 2026-11-20", "/testTypes": "interview 2026-11-20",
        "/accessibilityTarget": "contract.pdf p. 4", "/accessibilityIntro": "contract.pdf p. 4",
        "/accessibilityGroups/0/items/0": "contract.pdf p. 4", "/accessibilityGroups/0/items/1": "contract.pdf p. 5",
        "/environments": "interview 2026-11-20", "/platforms": "docs/code-map.md", "/iosVersions": "docs/code-map.md",
        "/androidVersions": "docs/code-map.md", "/devices": "interview 2026-11-20", "/risks/0": "interview 2026-11-20",
    })
    return {"schema_version": 1, "model": sample_model(), "sources": sources,
            "assumptions_flagged": ["/milestones/0/date"], "language": "en"}


def write_doc(path: Path, doc: dict) -> Path:
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return path


def fake_chromium(tmp_path: Path) -> Path:
    """An executable that writes a fake PDF to --print-to-pdf=, like Chromium would."""
    binary = tmp_path / "bin" / "chromium"
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.write_text('#!/bin/sh\nfor arg in "$@"; do case "$arg" in --print-to-pdf=*) out="${arg#--print-to-pdf=}";; esac; done\n'
                      "printf '%%PDF-1.7\\n' > \"$out\"\nhead -c 2048 /dev/zero >> \"$out\"\n")
    binary.chmod(0o755)
    return binary


class FakeRunner:
    """Stands in for subprocess.run: records the command and writes what Chromium would."""

    def __init__(self, content: bytes | None = b"%PDF-1.7\n" + b"x" * 4096, returncode: int = 0, raises=None):
        self.content, self.returncode, self.raises, self.calls = content, returncode, raises, []

    def __call__(self, command, **kwargs):
        self.calls.append((command, kwargs))
        self.profile = Path(next(a for a in command if a.startswith("--user-data-dir=")).split("=", 1)[1])
        self.profile_existed = self.profile.is_dir()
        if self.raises:
            raise self.raises
        if self.content is not None:
            Path(next(a for a in command if a.startswith("--print-to-pdf=")).split("=", 1)[1]).write_bytes(self.content)
        return subprocess.CompletedProcess(command, self.returncode, "", "line one\nchromium: fatal error")


# ---------------------------------------------------------------- schema and template

def test_schema_uses_the_supported_subset_and_requires_every_model_field():
    check_schema(SCHEMA)
    model = SCHEMA["properties"]["model"]
    assert model["additionalProperties"] is False
    assert sorted(model["required"]) == sorted(model["properties"])
    assert model["properties"]["appType"]["enum"] == ["Mobile application", "Web application"]
    assert model["properties"]["languages"]["items"]["properties"]["role"]["enum"] == ["Primary", "Secondary", "Out of scope"]
    assert model["properties"]["risks"]["items"]["properties"]["level"]["enum"] == ["Low", "Medium", "High"]
    assert set(SCHEMA["required"]) == {"schema_version", "model", "sources", "assumptions_flagged", "language"}


def test_original_template_model_matches_the_schema():
    model = rtp.extract_model(TEMPLATE_HTML)
    assert set(model) == set(SCHEMA["properties"]["model"]["properties"])
    assert model["appName"] and model["milestones"][0]["date"] == "DD.MM.YYYY"
    assert "application's" in " ".join(model["objectives"]) and "\n\n" in model["notes"]
    doc = {"schema_version": 1, "model": model, "sources": {}, "assumptions_flagged": [], "language": "en"}
    assert validate(doc, SCHEMA) == []


def test_template_is_the_unchanged_generator():
    assert "Droids on Roids — Confidential" in TEMPLATE_HTML and "@media print" in TEMPLATE_HTML
    assert TEMPLATE_HTML.count("const model =") == 1


# ---------------------------------------------------------------- validation rules

def test_complete_sample_plan_is_valid():
    assert rtp.validate_plan(sample_doc()) == []
    assert rtp.validate_plan(sample_doc(), root=REPO) == []


def test_schema_errors_are_returned_first():
    doc = sample_doc()
    del doc["model"]["notes"]
    doc["model"]["risks"][0]["level"] = "Critical"
    doc["model"]["extra"] = 1
    errors = rtp.validate_plan(doc)
    assert any("missing required property 'notes'" in e for e in errors)
    assert any("'Critical' is not one of" in e for e in errors)
    assert any("unexpected property 'extra'" in e for e in errors)
    bad_pointer = sample_doc()
    bad_pointer["sources"]["risks/0"] = "interview"
    assert any("risks/0(name)" in e for e in rtp.validate_plan(bad_pointer))


def test_missing_source_fails_for_items_and_texts_of_enabled_sections():
    doc = sample_doc()
    del doc["sources"]["/risks/0"]
    del doc["sources"]["/notes"]
    del doc["sources"]["/objectives"]
    errors = rtp.validate_plan(doc)
    for ptr in ("/risks/0", "/notes", "/objectives/0", "/objectives/1"):
        assert any(e.startswith(f"{ptr}: no source") and "rule 27" in e for e in errors), ptr
    assert len(errors) == 4


def test_disabled_sections_and_empty_texts_need_no_source():
    doc = sample_doc()
    del doc["sources"]["/risks/0"]
    del doc["sources"]["/introText"]
    doc["model"]["risksEnabled"] = False
    doc["model"]["introText"] = "   "
    assert rtp.validate_plan(doc) == []


def test_accessibility_groups_are_sourced_by_group_or_by_every_bullet():
    doc = sample_doc()
    del doc["sources"]["/accessibilityGroups/0/items/1"]
    assert [e.split(":")[0] for e in rtp.validate_plan(doc)] == ["/accessibilityGroups/0/items/1"]
    doc["sources"]["/accessibilityGroups/0"] = "contract.pdf p. 4"
    assert rtp.validate_plan(doc) == []
    doc["model"]["accessibilityGroups"].append({"title": "Operable", "items": []})
    assert [e.split(":")[0] for e in rtp.validate_plan(doc)] == ["/accessibilityGroups/1"]


def test_unflagged_placeholder_date_fails_and_a_flag_on_the_milestone_counts():
    doc = sample_doc()
    doc["assumptions_flagged"] = []
    errors = rtp.validate_plan(doc)
    assert len(errors) == 1 and errors[0].startswith("/milestones/0/date") and "assumptions_flagged" in errors[0]
    doc["assumptions_flagged"] = ["/milestones/0"]
    assert rtp.validate_plan(doc) == []


def test_accessibility_target_is_required_when_the_section_is_enabled():
    doc = sample_doc()
    doc["model"]["accessibilityTarget"] = " "
    assert rtp.validate_plan(doc) == ["/accessibilityTarget: empty while accessibilityEnabled is true"]
    doc["model"]["accessibilityEnabled"] = False
    assert rtp.validate_plan(doc) == []


def test_dangling_pointers_are_errors():
    doc = sample_doc()
    doc["sources"]["/risks/3"] = "interview"
    doc["sources"]["/milestones/01"] = "interview"
    doc["assumptions_flagged"].append("/nothing~1here")
    errors = rtp.validate_plan(doc)
    assert "sources: /risks/3 points to nothing in the model; keep sources in step with the model" in errors
    assert any(e.startswith("sources: /milestones/01 points to nothing") for e in errors)
    assert "assumptions_flagged: /nothing~1here points to nothing in the model" in errors


def test_pointer_helpers():
    assert rtp.pointer("a/b", "c~d", 0) == "/a~1b/c~0d/0"
    assert rtp.resolve({"a/b": [{"c~d": 5}]}, "/a~1b/0/c~0d") == 5
    assert rtp.resolve({"a": "text"}, "/a/0") is rtp._MISSING


def test_warnings_name_open_assumptions_and_unsourced_facts():
    doc = sample_doc()
    del doc["sources"]["/technology"]
    del doc["sources"]["/release"]
    doc["model"]["metaEnabled"] = False
    warnings = rtp.plan_warnings(doc)
    assert warnings == ['open assumption at /milestones/0/date: "DD.MM.YYYY"', "/release: no source for this fact"]


# ---------------------------------------------------------------- the model literal

def test_inject_extract_round_trip_keeps_the_script_closed():
    model = sample_model()
    model["notes"] = 'Ends with </script><script>alert(1)</script> and <!-- a comment --> and "quotes" \\ ü ✓ 😀'
    html = rtp.inject_model(TEMPLATE_HTML, model)
    assert rtp.extract_model(html) == model
    assert html.count("</script>") == TEMPLATE_HTML.count("</script>") == 1
    assert "<!-- a comment" not in html
    before, after = TEMPLATE_HTML.split("const model =", 1)
    assert html.startswith(before) and html.endswith(after.split("};", 1)[1])
    assert rtp.extract_model(rtp.inject_model(html, sample_model())) == sample_model()


def test_js_literal_converter_handles_data_literals():
    literal = """{
      // a comment with "quotes" and {braces}
      name: 'It\\'s "fine"', /* block */ count: -1.5e2, ok: true, none: null,
      $odd_key1: "tab\\tnew\\nline \\u00e9 \\u{1F600} \\x41 \\uD83D\\uDE00 \\/ \\q",
      cont: "a\\
b",
      list: [1, 2, ], nested: {a: [], },
    }"""
    assert json.loads(rtp.js_literal_to_json(literal)) == {
        "name": "It's \"fine\"", "count": -150.0, "ok": True, "none": None,
        "$odd_key1": "tab\tnew\nline é 😀 A 😀 / q", "cont": "ab", "list": [1, 2], "nested": {"a": []},
    }


@pytest.mark.parametrize("literal, message", [
    ("{a: `x`}", "template literals"),
    ("{a: undefined}", "unsupported JavaScript value 'undefined'"),
    ("{a: 'open}", "unterminated string"),
    ("{a: 'x\\", "unterminated string"),
    ("{a: '\\u12'}", "invalid escape"),
    ("{a: '\\u{zz}'}", "invalid escape"),
    ("{a: 1 + 2}", r"unexpected character '\+'"),
    ("{a: /* open", "unterminated comment"),
])
def test_js_literal_converter_rejects_what_it_cannot_read(literal, message):
    with pytest.raises(HarnessError, match=message):
        rtp.js_literal_to_json(literal)


@pytest.mark.parametrize("html, message", [
    ("<script>const other = {};</script>", "no `const model = {` literal"),
    ("<script>const model = {a: [1, 2</script>", "not closed"),
    ("<script>const model = {a: 'x\n'};</script>", "unterminated string"),
    ("<script>const model = {a: 1 2};</script>", "cannot read the model literal"),
])
def test_extract_model_errors(html, message):
    with pytest.raises(HarnessError, match=message):
        rtp.extract_model(html)


def test_find_model_literal_skips_comments_and_strings():
    html = "<script>const model = { /* } */ a: '}', // }\n b: [\"]\"] };\nconst other = {};</script>"
    start, end = rtp.find_model_literal(html)
    assert html[end:].startswith(";\nconst other")
    assert rtp.extract_model(html) == {"a": "}", "b": ["]"]}


# ---------------------------------------------------------------- versions and browser lookup

def test_next_version_counts_html_and_pdf(tmp_path):
    assert rtp.next_version(tmp_path / "missing") == 1
    assert rtp.next_version(tmp_path) == 1
    for name in ("test-plan-v01.html", "test-plan-v02.html", "test-plan-v07.pdf", "test-plan-v99.json", "notes-v50.html"):
        (tmp_path / name).write_text("x")
    assert rtp.next_version(tmp_path) == 8
    (tmp_path / "test-plan-v120.html").write_text("x")
    assert rtp.next_version(tmp_path) == 121


def test_find_chromium_prefers_env_then_playwright_then_chrome(tmp_path, monkeypatch):
    cache, chrome = tmp_path / "ms-playwright", tmp_path / "Chrome"
    monkeypatch.setattr(rtp, "PLAYWRIGHT_CACHE", cache)
    monkeypatch.setattr(rtp, "CHROME_APP", chrome)
    monkeypatch.delenv("QA_CHROMIUM", raising=False)
    assert rtp.find_chromium() is None

    def executable(path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n")
        path.chmod(0o755)
        return path

    executable(chrome)
    assert rtp.find_chromium() == chrome
    full = executable(cache / "chromium-1300/chrome-mac-arm64/Chromium.app/Contents/MacOS/Chromium")
    assert rtp.find_chromium() == full
    executable(cache / "chromium_headless_shell-1100/chrome-headless-shell-mac-arm64/chrome-headless-shell")
    newest = executable(cache / "chromium_headless_shell-1223/chrome-headless-shell-mac-arm64/chrome-headless-shell")
    (cache / "chromium_headless_shell-1300/chrome-headless-shell-mac-arm64").mkdir(parents=True)
    (cache / "chromium_headless_shell-1300/chrome-headless-shell-mac-arm64/chrome-headless-shell").write_text("not executable")
    assert rtp.find_chromium() == newest
    monkeypatch.setenv("QA_CHROMIUM", str(full))
    assert rtp.find_chromium() == full
    monkeypatch.setenv("QA_CHROMIUM", str(tmp_path / "nope"))
    with pytest.raises(HarnessError, match="QA_CHROMIUM"):
        rtp.find_chromium()


def test_revision_without_number_sorts_last(tmp_path):
    assert rtp._revision(tmp_path / "chromium-tip" / "x", tmp_path) == -1


# ---------------------------------------------------------------- printing

def test_print_pdf_with_a_fake_runner(tmp_path):
    html = tmp_path / "plan.html"
    html.write_text("<html></html>")
    pdf = tmp_path / "plan.pdf"
    pdf.write_bytes(b"stale")
    runner = FakeRunner()
    assert rtp.print_pdf(html, pdf, Path("/opt/chromium"), runner) == pdf.resolve()
    command, kwargs = runner.calls[0]
    assert command[0] == "/opt/chromium" and command[-1] == html.resolve().as_uri()
    for flag in ("--headless", "--disable-gpu", "--no-pdf-header-footer", f"--print-to-pdf={pdf.resolve()}",
                 "--virtual-time-budget=10000", "--no-first-run", "--disable-extensions"):
        assert flag in command
    assert kwargs["timeout"] == 120
    assert runner.profile_existed and not runner.profile.exists()
    assert pdf.read_bytes().startswith(b"%PDF") and stat.S_IMODE(pdf.stat().st_mode) == 0o644


@pytest.mark.parametrize("runner, message", [
    (FakeRunner(content=None, returncode=1), r"no valid PDF|did not produce a valid PDF \(exit 1\)\. line one chromium: fatal error"),
    (FakeRunner(content=b"%PDF-1.7 tiny"), "did not produce a valid PDF"),
    (FakeRunner(content=b"<html>" + b"x" * 4096), "did not produce a valid PDF"),
    (FakeRunner(raises=subprocess.TimeoutExpired("chromium", 120)), "within 120 s"),
    (FakeRunner(raises=FileNotFoundError(2, "No such file or directory")), "cannot start Chromium"),
])
def test_print_pdf_errors(tmp_path, runner, message):
    html = tmp_path / "plan.html"
    html.write_text("<html></html>")
    with pytest.raises(HarnessError, match=message):
        rtp.print_pdf(html, tmp_path / "plan.pdf", Path("/opt/chromium"), runner)
    assert not (tmp_path / "plan.pdf").exists()
    assert not runner.profile.exists()


# ---------------------------------------------------------------- render

def test_render_writes_numbered_versions(tmp_path, monkeypatch):
    monkeypatch.setenv("QA_CHROMIUM", str(fake_chromium(tmp_path)))
    plan = write_doc(tmp_path / "test-plan.json", sample_doc())
    out = tmp_path / "docs" / "test-plan"
    runner = FakeRunner()
    first = rtp.render(plan, out, runner=runner)
    assert first["version"] == 1 and first["pdf"] == str(out / "test-plan-v01.pdf")
    html = Path(first["html"])
    assert html.name == "test-plan-v01.html" and stat.S_IMODE(html.stat().st_mode) == 0o644
    assert rtp.extract_model(html.read_text(encoding="utf-8")) == sample_model()
    assert first["warnings"] == ['open assumption at /milestones/0/date: "DD.MM.YYYY"']
    assert runner.calls[0][0][-1] == html.resolve().as_uri()
    second = rtp.render(plan, out, pdf=False)
    assert second["version"] == 2 and second["pdf"] is None and Path(second["html"]).is_file()
    assert sorted(p.name for p in out.iterdir()) == ["test-plan-v01.html", "test-plan-v01.pdf", "test-plan-v02.html"]


def test_render_refuses_invalid_plans_and_writes_nothing(tmp_path):
    doc = sample_doc()
    doc["sources"] = {}
    plan = write_doc(tmp_path / "test-plan.json", doc)
    with pytest.raises(HarnessError, match=r"not valid, nothing rendered:\n/introText: no source(.|\n)*and \d+ more"):
        rtp.render(plan, tmp_path / "out", pdf=False)
    assert not (tmp_path / "out").exists()
    with pytest.raises(HarnessError, match="no such file"):
        rtp.render(tmp_path / "missing.json", tmp_path / "out")


def test_render_needs_a_browser_and_the_template(tmp_path, monkeypatch):
    plan = write_doc(tmp_path / "test-plan.json", sample_doc())
    monkeypatch.delenv("QA_CHROMIUM", raising=False)
    monkeypatch.setattr(rtp, "PLAYWRIGHT_CACHE", tmp_path / "no-cache")
    monkeypatch.setattr(rtp, "CHROME_APP", tmp_path / "no-chrome")
    with pytest.raises(HarnessError, match="no Chromium found"):
        rtp.render(plan, tmp_path / "out")
    assert not (tmp_path / "out").exists()
    root = tmp_path / "root"
    (root / "config").mkdir(parents=True)
    shutil.copy(REPO / "config/test-plan.schema.json", root / "config")
    with pytest.raises(HarnessError, match="template templates/test_plan_generator_v7.html is missing"):
        rtp.render(plan, tmp_path / "out", root=root, pdf=False)


def test_render_removes_the_html_when_printing_fails(tmp_path, monkeypatch):
    monkeypatch.setenv("QA_CHROMIUM", str(fake_chromium(tmp_path)))
    plan = write_doc(tmp_path / "test-plan.json", sample_doc())
    with pytest.raises(HarnessError, match="valid PDF"):
        rtp.render(plan, tmp_path / "out", runner=FakeRunner(content=None))
    assert list((tmp_path / "out").iterdir()) == []


# ---------------------------------------------------------------- diff

def test_diff_reports_model_sources_and_flags_by_pointer(tmp_path):
    old = sample_doc()
    new = copy.deepcopy(old)
    new["model"]["risks"].insert(0, {"name": "Backend migration", "level": "Medium", "mitigation": "Contract tests."})
    new["model"]["risks"][1]["level"] = "Medium"
    new["model"]["modules"].remove("Cart")
    new["model"]["release"] = "1.5.0"
    new["model"]["milestones"][0]["date"] = "01.02.2027"
    new["model"]["metaEnabled"] = 1
    del new["model"]["jiraLink"]
    new["model"]["newField"] = "x" * 150
    new["sources"]["/risks/1"] = new["sources"].pop("/risks/0")
    new["sources"]["/risks/0"] = "interview 2026-11-26"
    new["sources"]["/release"] = "release notes 1.5"
    del new["sources"]["/notes"]
    new["assumptions_flagged"] = ["/risks/0"]
    lines = rtp.diff(write_doc(tmp_path / "old.json", old), write_doc(tmp_path / "new.json", new))
    assert 'changed /release: "1.4.0" -> "1.5.0"' in lines
    assert "changed /metaEnabled: true -> 1" in lines
    assert 'removed /jiraLink: "tracker.example.com/projects/SHOP"' in lines
    assert any(line.startswith('added /newField: "xxx') and line.endswith("x...") for line in lines)
    assert 'removed /modules/1: "Cart"' in lines
    assert any(line.startswith('added /risks/0: {"name": "Backend migration"') for line in lines)
    assert 'changed /risks/1/level: "High" -> "Medium"' in lines
    assert 'changed /milestones/0/date: "DD.MM.YYYY" -> "01.02.2027"' in lines
    assert 'source changed /release: "docs/source/release-scope.pdf p. 2" -> "release notes 1.5"' in lines
    assert 'source added /risks/1: "interview 2026-11-20"' in lines
    assert 'source removed /notes: "docs/source/release-scope.pdf p. 2"' in lines
    assert lines[-2:] == ["assumption resolved /milestones/0/date", "assumption flagged /risks/0"]
    assert rtp.diff(tmp_path / "old.json", tmp_path / "old.json") == []


def test_similar_items_pair_up_and_unrelated_ones_do_not():
    old = [{"title": "Perceivable", "items": ["1.1.1 Non-text Content"]}, "Zzzz zzzz"]
    new = ["Qqqq qqqq", {"title": "Perceivable", "items": ["1.1.1 Non-text Content", "1.4.3 Contrast"]}, "Wwww"]
    assert rtp._similar_pairs(old, new) == [(0, 1)]


def test_diff_accepts_bare_models(tmp_path):
    old = write_doc(tmp_path / "a.json", {"appName": "Shop", "modules": ["A"]})
    new = write_doc(tmp_path / "b.json", {"appName": "Shop", "modules": ["A", "B"]})
    assert rtp.diff(old, new) == ['added /modules/1: "B"']


# ---------------------------------------------------------------- CLI

def test_cli_validate_render_diff_and_errors(tmp_path, capsys):
    plan = write_doc(tmp_path / "test-plan.json", sample_doc())
    assert rtp.main(["validate", "--plan", str(plan)]) == 0
    assert "Test plan is valid." in capsys.readouterr().out
    broken = sample_doc()
    broken["assumptions_flagged"] = []
    bad = write_doc(tmp_path / "bad.json", broken)
    assert rtp.main(["validate", "--plan", str(bad)]) == 1
    assert "1 error(s)." in capsys.readouterr().out
    assert rtp.main(["render", "--plan", str(plan), "--out", str(tmp_path / "out"), "--no-pdf"]) == 0
    out = capsys.readouterr().out
    assert "Test plan v01:" in out and "PDF:" not in out and "Warning: open assumption at /milestones/0/date" in out
    assert rtp.main(["diff", "--old", str(plan), "--new", str(bad)]) == 0
    assert "assumption resolved /milestones/0/date" in capsys.readouterr().out
    assert rtp.main(["diff", "--old", str(plan), "--new", str(plan)]) == 0
    assert "No differences." in capsys.readouterr().out
    assert rtp.main(["render", "--plan", str(bad), "--out", str(tmp_path / "out"), "--no-pdf"]) == 2
    assert capsys.readouterr().err.startswith("Error: ")
    (tmp_path / "broken.json").write_text("{not json")
    assert rtp.main(["validate", "--plan", str(tmp_path / "broken.json")]) == 2
    assert "invalid JSON" in capsys.readouterr().err


def test_cli_render_runs_the_browser_binary(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("QA_CHROMIUM", str(fake_chromium(tmp_path)))
    plan = write_doc(tmp_path / "test-plan.json", sample_doc())
    assert rtp.main(["render", "--plan", str(plan), "--out", str(tmp_path / "out")]) == 0
    assert f"PDF: {tmp_path / 'out' / 'test-plan-v01.pdf'}" in capsys.readouterr().out
    assert (tmp_path / "out" / "test-plan-v01.pdf").read_bytes().startswith(b"%PDF-1.7")


def test_script_runs_directly(tmp_path):
    plan = write_doc(tmp_path / "test-plan.json", sample_doc())
    proc = subprocess.run([sys.executable, str(REPO / "scripts/render_test_plan.py"), "validate", "--plan", str(plan)],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr


# ---------------------------------------------------------------- real browser

def _browser() -> Path | None:
    try:
        return rtp.find_chromium()
    except HarnessError:
        return None


@pytest.mark.slow
@pytest.mark.skipif(_browser() is None, reason="no Chromium found (QA_CHROMIUM, Playwright or Google Chrome)")
def test_real_pdf_render_prints_the_document_not_the_editor(tmp_path):
    plan = write_doc(tmp_path / "test-plan.json", sample_doc())
    result = rtp.render(plan, tmp_path / "out")
    pdf = Path(result["pdf"])
    assert pdf.read_bytes().startswith(b"%PDF") and pdf.stat().st_size > 1024
    if PDFTOTEXT is None:
        pytest.skip("pdftotext not installed; the PDF was produced but its text is not checked")
    text = subprocess.run([PDFTOTEXT, "-layout", str(pdf), "-"], capture_output=True, text=True, timeout=60).stdout
    assert "Shop" in text and "Payment gateway migration" in text and "Release 1.4.0" in text
    assert "Test plan builder" not in text and "+ Add risk" not in text
