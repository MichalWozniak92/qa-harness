"""Handoff check (scripts/handoff_check.py, gate 11): report pages, manifest, defect drafts and the Jira comment draft."""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from conftest import set_profile
from scripts import create_handoff_demo as demo, handoff_check as hc, handoff_gallery as gallery
from scripts.common import HarnessError

COMMENT = Path(hc.COMMENT)


@pytest.fixture
def made(deployed, tmp_path):
    return demo.build(tmp_path / "demo", deployed)


def edit(path: Path, change) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data), encoding="utf-8")


def generate(made, root) -> Path:
    return gallery.generate(made["run"], root, made["rejected"])


def check(made, root, version=None) -> list[str]:
    return hc.check(made["run"], root, version, made["rejected"])


def rewrite(path: Path, old: str, new: str, count: int = 1) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, old
    path.write_text(text.replace(old, new, count), encoding="utf-8")


def allow_report_labels(root: Path) -> None:
    """The profile schema must declare report_labels (requested from the build agent); a no-op once it does."""
    path = root / "config/project.schema.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    schema["properties"].setdefault("report_labels", {"type": "object", "additionalProperties": {"type": "string"}})
    path.write_text(json.dumps(schema), encoding="utf-8")


def has(problems: list[str], text: str) -> bool:
    return any(text in p for p in problems)


# --- green paths -----------------------------------------------------------------------------------

def test_the_demo_report_is_green(made, deployed, capsys):
    assert hc.main([str(made["run"]), "--generate", "--rejected", str(made["rejected"])], root=deployed) == 0
    assert "report-v01 is green" in capsys.readouterr().out
    assert hc.main([str(made["run"]), "--version", "v01", "--json", "--rejected", str(made["rejected"])], root=deployed) == 0
    result = json.loads(capsys.readouterr().out)
    assert result == {"run": made["run"].name, "report": "report-v01", "passed": True, "problems": []}
    assert check(made, deployed, "1") == []


def test_an_empty_run_is_green(run_dir, deployed):
    assert hc.check(run_dir, deployed) == [f"{run_dir.name} has no report yet: generate one (handoff-check --generate)"]
    gallery.generate(run_dir, deployed)
    assert hc.check(run_dir, deployed) == []


def test_demo_cli_builds_green_and_missing_evidence_variants(deployed, tmp_path, capsys):
    assert demo.main(["--output", str(tmp_path / "green")], root=deployed) == 0
    out = capsys.readouterr().out
    assert "handoff-check: green" in out and "As expected" in out
    assert demo.main(["--output", str(tmp_path / "missing"), "--missing-evidence"], root=deployed) == 0
    out = capsys.readouterr().out
    assert "1 problem(s)" in out and f"evidence {demo.MISSING} is missing" in out and "As expected" in out
    assert demo.main(["--output", str(tmp_path / "green")], root=deployed) == 1
    assert "exists" in capsys.readouterr().err
    default = demo.main([], root=deployed)
    assert default == 0 and (deployed / "runs/handoff-demo").is_dir()


# --- report ----------------------------------------------------------------------------------------

def test_missing_evidence_fails_the_check(deployed, tmp_path):
    made = demo.build(tmp_path / "demo", deployed, missing_evidence=True)
    report = generate(made, deployed)
    assert f'data-missing-evidence="{demo.MISSING}"' in (report / "results.html").read_text()
    assert check(made, deployed) == [f"L-0a0001 (android): evidence {demo.MISSING} is missing or empty"]


def test_a_folder_in_the_evidence_keeps_the_report_green(made, deployed):
    folder = "artifacts/L-0a0001/ios/maestro-prefix-101500"
    (made["run"] / folder).mkdir(parents=True)
    (made["run"] / folder / "result.json").write_text("{}")
    edit(made["run"] / "run-results.json", lambda data: next(
        r for r in data["scenarios"] if r["id"] == "L-0a0001" and r["platform"] == "ios")["evidence"].append(folder))
    generate(made, deployed)
    assert check(made, deployed) == []


def test_evidence_changed_or_removed_after_generation(made, deployed):
    report = generate(made, deployed)
    (made["run"] / demo.MISSING).unlink()
    tree = made["run"] / f"a11y/L-0a0001-{demo.RUN}-ios-toggles.json"
    tree.write_text(tree.read_text() + " ")
    problems = check(made, deployed)
    assert has(problems, f"evidence link ../{demo.MISSING} does not resolve to a file")
    assert has(problems, f"{demo.MISSING} does not exist in the run folder")
    assert has(problems, f"L-0a0001 (android): evidence {demo.MISSING} is missing")
    assert has(problems, "ios-toggles.json changed after the report was generated")
    assert report.name == "report-v01"


def test_tampered_pages_rows_and_links(made, deployed):
    report = generate(made, deployed)
    results = report / "results.html"
    text = results.read_text()
    text = re.sub(r'<tr id="row-L-0a0001-android".*?</tr>', "", text, flags=re.S)
    text = text.replace("</main>", '<a href="#nowhere">x</a><a href="open.html#gone">y</a><a href="../run.json">z</a>'
                                   '<a data-evidence href="../../../outside.png">o</a>'
                                   '<a data-evidence href="../plan-notes.md">n</a>'
                                   '<a data-parent-report href="../../missing/report-v01/results.html">p</a>'
                                   '<a data-external href="http://example.com">e</a></main>')
    results.write_text(text)
    (made["run"] / "plan-notes.md").write_text("notes")
    (report / "accepted.html").unlink()
    (report / "extra.html").write_text("<html></html>")
    problems = check(made, deployed)
    for expected in ["results.html: no row for L-0a0001 (android)", "page accepted.html (Known and accepted) is missing",
                     "exactly four pages; remove extra.html", "link #nowhere has no target", "link open.html#gone has no target",
                     "unexpected link ../run.json", "evidence link ../../../outside.png leaves the run folder",
                     "evidence plan-notes.md is not in attachment-manifest.json", "parent report link",
                     "external link 'http://example.com' is not https"]:
        assert has(problems, expected), expected


def test_secrets_and_local_paths_in_pages_or_manifest(made, deployed):
    report = generate(made, deployed)
    rewrite(report / "index.html", "</main>", "<p>Authorization: Bearer " + "b" * 30 + "</p></main>")
    rewrite(report / gallery.MANIFEST, '"issue": "ACME-12"', '"issue": "ACME-12", "note": "/Users/example/a.png"')
    problems = check(made, deployed)
    assert has(problems, "report-v01/index.html contains a possible secret")
    assert has(problems, "report-v01/attachment-manifest.json contains a local absolute path")


def test_open_risks_must_be_verbatim(made, deployed):
    report = generate(made, deployed)
    page = report / "open.html"
    rewrite(page, "Tablet layouts were not covered: no tablet was available.", "Tablet layouts were mostly covered.")
    assert has(check(made, deployed), "'Open risks' does not contain verbatim: Tablet layouts were not covered")
    rewrite(page, "<h2>Open risks</h2>", "<h2>Risks</h2>")
    assert has(check(made, deployed), "no section headed 'Open risks' (rule 21)")
    edit(made["run"] / "run-results.json", lambda data: data.update(open_risks=[]))
    report = generate(made, deployed)
    assert not has(check(made, deployed), "open.html")
    rewrite(report / "open.html", "None recorded", "Nothing", count=10)
    assert has(check(made, deployed), "'Open risks' is empty without 'None recorded'")


def test_risk_acceptance_and_rejected_findings_sections(made, deployed):
    generate(made, deployed)
    edit(made["run"] / "risk-acceptance.json", lambda data: data["acceptances"].append(
        {"risk": "Older Android versions are not covered", "scope": {"cases": [], "platforms": ["android"]},
         "accepted_by": "Product owner (example)", "accepted_at": "2026-12-02T12:00:00Z", "link": ""}))
    problems = check(made, deployed)
    assert has(problems, "report-v01 is stale: risk-acceptance.json changed")
    assert has(problems, "does not list the acceptance 'Older Android versions are not covered' (Older Android")
    report = generate(made, deployed)
    assert check(made, deployed) == []
    rewrite(report / "accepted.html", "<h2>Risk acceptance</h2>", "<h2>Accepted</h2>")
    rewrite(report / "accepted.html", "<h2>Rejected findings</h2>", "<h2>Rejected</h2>")
    problems = check(made, deployed)
    assert has(problems, "no section headed 'Risk acceptance'")
    assert has(problems, "the rejected finding 'Toggle labels use title case' is not under 'Rejected findings'")


def test_stale_reports_and_manifest_problems(made, deployed):
    report = generate(made, deployed)
    edit(made["run"] / "run-results.json", lambda data: data.update(scope="A changed scope"))
    assert has(check(made, deployed), "report-v01 is stale: run-results.json changed after it was generated")
    report = generate(made, deployed)
    manifest = report / gallery.MANIFEST

    def change(data):
        data.pop("inputs")
        first = data["attachments"][0]
        first["sanitized"] = False
        data["attachments"].append(dict(first, filename="other.png"))
        data["attachments"].append({"localPath": "../escape.png"})
    edit(manifest, change)
    problems = check(made, deployed)
    for expected in ["has no input hashes", "is not marked sanitized: true", "is listed twice", "filename does not match",
                     "Evidence path '../escape.png'"]:
        assert has(problems, expected), (expected, problems)
    manifest.write_text("{broken")
    assert has(check(made, deployed), "invalid JSON")
    manifest.write_text(json.dumps({"attachments": "none"}))
    assert has(check(made, deployed), "no attachments list")
    manifest.unlink()
    assert has(check(made, deployed), "attachment-manifest.json is missing")


def test_defect_drafts_are_validated(made, deployed):
    generate(made, deployed)
    (made["run"] / "defect-handoff/second.md").write_text("# Broken\n\n## Steps to reproduce\n1. Tap and then wait\n")
    rewrite(made["run"] / "defect-handoff/bug-draft.md", "Workaround: none.", "Workaround: none. Toggle labels use title case.")
    problems = check(made, deployed)
    assert has(problems, "defect-handoff/second.md: missing section '## Environment'")
    assert has(problems, "defect-handoff/bug-draft.md: names the rejected finding 'Toggle labels use title case'")
    assert not has(problems, "bug-draft.md: missing")


def test_labels_from_the_profile_drive_the_check(made, deployed):
    generate(made, deployed)
    allow_report_labels(deployed)
    set_profile(deployed, report_labels={"open_risks": "Remaining risks", "coverage": "Overview"})
    problems = check(made, deployed)
    assert has(problems, "no section headed 'Remaining risks' (rule 21)")
    assert has(problems, "index.html: the title does not name the page 'Overview'")
    generate(made, deployed)
    assert check(made, deployed) == []


def test_versions_unknown_runs_and_cli_exit_codes(made, deployed, tmp_path, capsys):
    with pytest.raises(HarnessError, match="not a run folder"):
        hc.check(tmp_path, deployed)
    generate(made, deployed)
    with pytest.raises(HarnessError, match="has no report v07; versions: report-v01"):
        check(made, deployed, "v07")
    assert hc.main([str(made["run"]), "--version", "v07"], root=deployed) == 2
    assert hc.main([str(tmp_path)], root=deployed) == 2
    capsys.readouterr()
    edit(made["run"] / "run-results.json", lambda data: data.update(scope="file:///secret/place"))
    assert hc.main([str(made["run"]), "--generate"], root=deployed) == 1
    assert "report not generated" in capsys.readouterr().err
    assert hc.main([str(made["run"])], root=deployed) == 1
    assert "problem(s) in report-v01" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        hc.main([str(made["run"]), "--generate", "--version", "v01"], root=deployed)


# --- comment draft ---------------------------------------------------------------------------------

def test_template_headings_are_the_comment_shape(deployed, tmp_path):
    assert hc.template_headings(deployed) == ["Outcome and conditions", "Task tags and platforms", "Requirements",
                                              "Extended test plan", "Mocked FE and limitations", "Open risks",
                                              "Attachments", "Time"]
    (tmp_path / "config").mkdir()
    (tmp_path / hc.TEMPLATE).write_text("# Template without a shape\n")
    with pytest.raises(HarnessError, match="no ```markdown block"):
        hc.template_headings(tmp_path)


SWAP = ("## Requirements", "## Extended test plan")


@pytest.mark.parametrize("old, new, expected", [
    ("## Time\n", "", "missing heading 'Time'"),
    ("## Time\n", "## Notes\nx\n## Time\n", "unknown heading 'Notes'"),
    ("## Time\n", "## Attachments\n## Time\n", "heading 'Attachments' appears more than once"),
    ("Tablet layouts were not covered: no tablet was available.", "Tablets were skipped.",
     "'Open risks' does not contain verbatim: Tablet layouts were not covered"),
    ("## Time\n", "Toggle labels use title case.\n\n## Time\n", "names the rejected finding 'Toggle labels use title case'"),
    ("## Time\n", "All checks passed.\n\n## Time\n", "says passed but the verdict is FAIL"),
    ("**QA result:** FAIL", "**QA result:** PASS", "says PASS but the verdict is FAIL"),
    ("Task tags: mobile, ios, android\n", "", "no 'Task tags:' line"),
    ("API: PASS", "Backend: PASS", "no coverage line 'API: <status>"),
    ("iOS: INCONCLUSIVE", "iOS: BLOCKED", "'iOS: BLOCKED' differs from the platform verdict INCONCLUSIVE"),
    ("Estimated execution time:", "Estimate:", "no 'Estimated execution time:' line"),
    ("Assertion target: the Order", "Target: the Order", "'Assertion target:' is missing"),
    ("Contradiction check: no feature flag or account setting turns the switch back on", "Contradiction check: n/a",
     "'Contradiction check:' needs a concrete value"),
    ("**Environment:** staging", "**Environment:** <environment>", "unresolved placeholder: <environment>"),
    ("**Environment:** staging", "**Environment:** TBD", "unresolved placeholder: TBD"),
    ("**Environment:** staging", "**Environment:** staging (/Users/example/env.txt)", "contains a local absolute path"),
    ("## Time\n", "Screenshots were captured locally.\n## Time\n", "local-only evidence wording"),
    ("## Time\n", "Sorry for the delay.\n## Time\n", "conversational wording: Sorry"),
    ("## Time\n", "- `other-shot.png` - not in the report\n## Time\n", "attachment other-shot.png is not in the report"),
    ("## Time\n", "- screenshots/a.png - a path\n## Time\n", "attachment screenshots/a.png: name the attached file"),
])
def test_comment_problems(made, deployed, old, new, expected):
    generate(made, deployed)
    assert check(made, deployed) == []
    rewrite(made["run"] / COMMENT, old, new)
    problems = check(made, deployed)
    assert has(problems, f"{hc.COMMENT}: ") and has(problems, expected), problems


def test_comment_headings_out_of_order(made, deployed):
    generate(made, deployed)
    path = made["run"] / COMMENT
    text = path.read_text()
    requirements = text[text.index(SWAP[0]):text.index(SWAP[1])]
    extended = text[text.index(SWAP[1]):text.index("## Mocked FE")]
    path.write_text(text.replace(requirements + extended, extended + requirements))
    assert has(check(made, deployed), "headings out of order: Outcome and conditions, Task tags and platforms, Extended")


def test_comment_mobile_tag_and_empty_open_risks(made, deployed):
    generate(made, deployed)
    path = made["run"] / COMMENT
    rewrite(path, "Task tags: mobile, ios, android", "Task tags: mobile")
    rewrite(path, "iOS: INCONCLUSIVE", "Tablet: INCONCLUSIVE")
    rewrite(path, "Android: FAIL", "Phone: FAIL")
    problems = check(made, deployed)
    assert has(problems, "the 'mobile' tag needs") and has(problems, "no coverage line 'iOS:")
    edit(made["run"] / "run-results.json", lambda data: data.update(open_risks=[]))
    generate(made, deployed)
    assert has(check(made, deployed), "'Open risks' is empty without 'None recorded'")


def comment_results(verdict: str = "PASS") -> dict:
    row = {"id": "L-0a0001", "platform": "ios", "status": verdict}
    return {"open_risks": [], "scenarios": [row],
            "verdict": {"status": verdict, "platforms": {"ios": verdict}}}


def test_a_pass_verdict_allows_pass_claims_and_jira_wiki_headings(deployed):
    shape = hc.template_headings(deployed)
    body = {"Outcome and conditions": "QA result: PASS, every check passed and is complete",
            "Task tags and platforms": "Task tags: none\niOS: PASS - L-0a0001 verified", "Open risks": "None recorded",
            "Attachments": "None", "Time": "Estimated execution time: 5 min\nActual execution time: 4 min"}
    markdown = "".join(f"## {h}\n{body.get(h, 'Nothing more.')}\n\n" for h in shape)
    assert hc.check_comment(markdown, comment_results(), {}, [], deployed, "markdown", (), []) == []
    wiki = "".join(f"h2. {h}\n{body.get(h, 'Nothing more.')}\n\n" for h in shape)
    assert hc.check_comment(wiki, comment_results(), {}, [], deployed, "jira-wiki", (), []) == []
    problems = hc.check_comment(markdown, comment_results("BLOCKED"), {}, [], deployed, "markdown", (), [])
    assert has(problems, "says PASS, complete, passed, verified but the verdict is BLOCKED")
    assert has(problems, "'iOS: PASS' differs from the platform verdict BLOCKED")
    named = markdown.replace("Attachments\nNone", "Attachments\n- `L-0a0001-ios-pass.png` - the final screen\n"
                             "- L-0a0001-ios-pass.json - its tree")
    assert named != markdown
    manifest = {"attachments": [{"filename": "L-0a0001-ios-pass.png"}, {"filename": "L-0a0001-ios-pass.json"}]}
    blocked = named.replace("QA result: PASS, every check passed and is complete", "QA result: BLOCKED") \
        .replace("iOS: PASS - L-0a0001 verified", "iOS: BLOCKED - L-0a0001")
    assert not has(hc.check_comment(blocked, comment_results("BLOCKED"), manifest, [], deployed, "markdown", (), []),
                   "but the verdict is BLOCKED")  # 'pass' inside an attachment file name is not a claim
    risky = comment_results("FAIL")
    risky["open_risks"] = ["Members may never see the mission completed"]
    verbatim = blocked.replace("QA result: BLOCKED", "QA result: FAIL").replace("iOS: BLOCKED", "iOS: FAIL") \
        .replace("Open risks\nNone recorded", "Open risks\n- Members may never see the mission completed")
    assert verbatim != blocked
    assert not has(hc.check_comment(verbatim, risky, manifest, [], deployed, "markdown", (), []),
                   "but the verdict is FAIL")  # a claim word inside a verbatim open risk (rule 21) is not a claim
    added = verbatim.replace("mission completed", "mission completed\n- Everything else passed")
    assert has(hc.check_comment(added, risky, manifest, [], deployed, "markdown", (), []),
               "says passed but the verdict is FAIL")  # other text in Open risks is still scanned
    rejected = [{"title": "short", "fingerprint": "f00dfeed01"}]
    assert has(hc.check_comment(markdown + "\nf00dfeed01\n", comment_results(), {}, rejected, deployed, "markdown", (), []),
               "names the rejected finding 'short'")


def test_a_run_without_a_comment_draft_skips_the_comment(made, deployed):
    generate(made, deployed)
    (made["run"] / COMMENT).unlink()
    shutil.rmtree(made["run"] / "defect-handoff")
    assert check(made, deployed) == []
