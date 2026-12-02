"""HTML run report (scripts/handoff_gallery.py, brief section 12, gate 11). Synthetic runs only (the demo builder)."""
from __future__ import annotations

import html
import json
import os
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

from conftest import set_profile
from scripts import create_handoff_demo as demo, handoff_gallery as gallery
from scripts.common import HarnessError

PAGE_NAMES = [name for name, _ in gallery.PAGES]
PARENT_ROW = f"../../{demo.PARENT}/report-v01/results.html#row-L-0a0005-android"


class Tags(HTMLParser):
    def __init__(self, text: str):
        super().__init__()
        self.tags: list[tuple[str, dict]] = []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


@pytest.fixture
def made(deployed, tmp_path):
    return demo.build(tmp_path / "demo", deployed)


def edit(path: Path, change) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data), encoding="utf-8")


def results(made) -> Path:
    return made["run"] / "run-results.json"


def row(data: dict, case_id: str, platform: str) -> dict:
    return next(r for r in data["scenarios"] if r["id"] == case_id and r["platform"] == platform)


def generate(made, root) -> Path:
    return gallery.generate(made["run"], root, made["rejected"])


def pages(folder: Path) -> dict[str, str]:
    return {name: (folder / name).read_text(encoding="utf-8") for name in PAGE_NAMES}


def main_of(page: str) -> str:
    return page.split("<main>", 1)[1].split("</main>", 1)[0]


def section(page: str, section_id: str) -> str:
    """The inner HTML of <section ... id="section_id"> including nested sections."""
    start = re.search(rf'<section[^>]*\bid="{re.escape(section_id)}"[^>]*>', page).end()
    depth, position = 1, start
    for match in re.finditer(r"<section\b|</section>", page[start:]):
        depth += 1 if match.group(0) == "<section" else -1
        if depth == 0:
            position = start + match.start()
            break
    return page[start:position]


def allow_report_labels(root: Path) -> None:
    """The profile schema must declare report_labels (requested from the build agent); a no-op once it does."""
    path = root / "config/project.schema.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    schema["properties"].setdefault("report_labels", {"type": "object", "additionalProperties": {"type": "string"}})
    path.write_text(json.dumps(schema), encoding="utf-8")


# --- versions and files ----------------------------------------------------------------------------

def test_each_generation_writes_a_new_version_with_four_pages_and_a_manifest(made, deployed):
    first = generate(made, deployed)
    assert first.name == "report-v01" and first.parent == made["run"]
    assert sorted(p.name for p in first.iterdir()) == sorted(PAGE_NAMES + [gallery.MANIFEST])
    assert first.stat().st_mode & 0o777 == 0o700
    assert all(p.stat().st_mode & 0o777 == 0o600 for p in first.iterdir())
    before = pages(first)
    second = generate(made, deployed)
    assert second.name == "report-v02" and pages(first) == before
    manifest = json.loads((second / gallery.MANIFEST).read_text())
    assert manifest["report_version"] == "v02" and manifest["issue"] == "ACME-12"
    assert manifest["attachments"] and all(a["sanitized"] is True and a["sha256"] for a in manifest["attachments"])
    assert all(not a["localPath"].startswith("/") and a["filename"] == Path(a["localPath"]).name for a in manifest["attachments"])
    shot = next(a for a in manifest["attachments"] if a["localPath"].startswith("screenshots/L-0a0001") and "-ios-" in a["localPath"])
    assert shot["rows"] == ["L-0a0001:ios"] and shot["scenario"] == ["L-0a0001"] and "binary" in shot["sanitization"]
    tree = next(a for a in manifest["attachments"] if a["localPath"].startswith("a11y/"))
    assert tree["evidenceType"] == "Accessibility tree" and tree["sanitization"].startswith("text scanned")
    assert not any(a["localPath"].endswith("relogin.png") for a in manifest["attachments"])  # imported: stays in the parent
    for text in [*pages(second).values(), (second / gallery.MANIFEST).read_text()]:
        assert str(made["output"]) not in html.unescape(text) and "/private/" not in text
    assert not [p for p in made["run"].iterdir() if p.name.startswith(".report")]


def test_versions_are_found_by_number_and_symlinks_are_ignored(made, deployed, tmp_path):
    assert gallery.version_dir(made["run"]) is None and gallery.next_version(made["run"]) == "report-v01"
    generate(made, deployed)
    generate(made, deployed)
    (made["run"] / "report-v07").symlink_to(tmp_path)
    (made["run"] / "report-v08").write_text("not a folder")
    assert gallery.report_versions(made["run"]) == ["report-v01", "report-v02"]
    assert gallery.version_dir(made["run"]).name == "report-v02"
    for spelling in ("v1", "1", "report-v01", " v01 "):
        assert gallery.version_dir(made["run"], spelling).name == "report-v01"
    assert gallery.version_dir(made["run"], "v09") is None
    with pytest.raises(HarnessError, match="Unknown report version"):
        gallery.version_dir(made["run"], "latest")
    assert gallery.report_versions(tmp_path / "nowhere") == []


def test_not_a_run_folder_and_a_taken_version_name(made, deployed, tmp_path, monkeypatch):
    with pytest.raises(HarnessError, match="not a run folder"):
        gallery.generate(tmp_path, deployed)
    monkeypatch.setattr(gallery, "next_version", lambda run_dir: "report-v05")
    (made["run"] / "report-v05").write_text("taken")
    with pytest.raises(HarnessError, match="already exists"):
        generate(made, deployed)


def test_a_failed_write_leaves_no_report(made, deployed, monkeypatch):
    def broken(path, text, mode=0o600):
        raise OSError("disk full")
    monkeypatch.setattr(gallery, "write_text_atomic", broken)
    with pytest.raises(OSError):
        generate(made, deployed)
    assert gallery.report_versions(made["run"]) == [] and not [p for p in made["run"].iterdir() if p.name.startswith(".")]


# --- coverage page ---------------------------------------------------------------------------------

def test_coverage_shows_verdict_matrices_p0_time_executed_by_and_context(made, deployed):
    set_profile(deployed, tester={"name": "Jane Example"})
    rendered = pages(generate(made, deployed))
    index = rendered["index.html"]
    tester_row = rendered["results.html"].split('id="row-L-0a0002-ios"', 1)[1].split("</tr>", 1)[0]
    assert "<td>Jane Example</td>" in tester_row
    verdict = section(index, "verdict")
    assert 'status-FAIL">FAIL' in verdict and "Requirement failure" in verdict and "ACME-12-AC2 failed on Android" in verdict
    platforms = section(index, "status-by-platform")
    ios = platforms.split('<th scope="row">iOS</th>', 1)[1].split("</tr>", 1)[0]
    assert re.findall(r"<td>(?:<span[^>]*>)?(\d)", ios) == ["3", "0", "0", "1", "0", "0"] and "status-INCONCLUSIVE" in ios
    assert '<th scope="row">API</th>' in platforms
    requirements = section(index, "status-by-requirement")
    assert 'href="results.html#row-L-0a0002-android"' in requirements and "Turning a toggle off is saved" in requirements
    assert 'href="results.html#row-L-0a0005-android"' in requirements  # the imported row counts for its requirement
    p0 = section(index, "p0-status")
    assert p0.count("<tr>") == 3 and 'status-PASS">PASS</span></p>' in p0
    time = section(index, "time")
    assert "40 min (8 rows x 5 min)" in time and "52 min, including the API state checks" in time
    assert "Time recorded on cases</dt><dd>12.5 min" in time and "Plan estimate" not in time
    executed = section(index, "executed-by")
    assert '<th scope="row">Agent</th><td>6</td><td>5</td><td>62%</td>' in executed
    assert '<th scope="row">Jane Example</th><td>1</td><td>1</td><td>12%</td>' in executed
    assert '<th scope="row">Maestro</th>' in executed and '<th scope="row">API framework</th>' in executed
    assert "Playwright" not in executed and "Imported rows (executed in a parent run): 1" in executed
    context = section(index, "context")
    assert "stated by tester" in context and "Pixel (example), Android 15" in context


def test_coverage_without_verdict_says_not_computed_and_uses_plan_priorities(made, deployed):
    def change(data):
        data.pop("verdict")
        for item in data["scenarios"]:
            item.pop("priority", None)
    edit(results(made), change)
    (made["run"] / "plan.json").write_text(json.dumps({"estimate_minutes": 45, "estimate_basis": "9 x 5 min",
                                                       "cases": [{"id": "L-0a0004", "priority": "P0"}]}))
    index = pages(generate(made, deployed))["index.html"]
    assert "not computed" in section(index, "verdict") and "Requirement failure" in section(index, "verdict")
    assert "not computed" in section(index, "p0-status") and section(index, "p0-status").count("<tr>") == 3
    assert "Plan estimate</dt><dd>45 min (9 x 5 min)" in section(index, "time")
    assert "Verdict" not in section(index, "status-by-platform")


def test_an_empty_run_renders_every_page_with_empty_states(run_dir, deployed):
    folder = gallery.generate(run_dir, deployed)
    rendered = pages(folder)
    assert "not computed" in rendered["index.html"] and "No P0 rows in this run" in rendered["index.html"]
    for page in rendered.values():
        assert "None recorded" in page
    assert '<section id="clarification-questions"' not in rendered["open.html"]
    assert json.loads((folder / gallery.MANIFEST).read_text())["attachments"] == []


# --- results page ----------------------------------------------------------------------------------

def test_results_separate_requirements_from_extended_with_one_row_per_case_and_platform(made, deployed):
    page = pages(generate(made, deployed))["results.html"]
    requirement, extended = section(page, "requirement-results"), page.split('<section id="extended-results"', 1)[1]
    for case_id, platform in [("L-0a0001", "ios"), ("L-0a0001", "android"), ("L-0a0002", "android"), ("L-0a0005", "android")]:
        assert f'data-case="{case_id}" data-platform="{platform}"' in requirement
    assert 'data-case="L-0a0003"' in extended and 'data-case="L-0a0006"' in extended and "L-0a0001" not in extended
    assert '<h3>ACME-12-AC1 · Settings shows the three notification toggles</h3>' in requirement

    def cells(case_id, platform):
        start = page.index(f'id="row-{case_id}-{platform}"')
        return page[start:page.index("</tr>", start)]
    assert "<td>Maestro</td>" in cells("L-0a0001", "android") and "<td>Agent</td>" in cells("L-0a0001", "ios")
    assert "<td>API framework</td>" in cells("L-0a0006", "api")
    assert '<span class="badge scope-warning">UI only</span>' in cells("L-0a0002", "android")
    assert "<td>UI + state</td>" in cells("L-0a0002", "ios")
    assert "UI only" in cells("L-0a0003", "ios") and '<span class="badge mock">Mocked FE</span>' in cells("L-0a0003", "ios")
    assert "settings-promotions-off.json" in cells("L-0a0003", "ios")
    failed = cells("L-0a0002", "android")
    assert "Retest of ACME-30" in failed and "<td>ACME-31</td>" in failed and "1.4.0 (412) abc1234" in failed
    assert "FAIL · order_updates is true" in failed and "The saved value is not kept" in failed
    imported = cells("L-0a0005", "android")
    assert f'<a data-parent-report href="{PARENT_ROW}">parent report</a>' in imported
    assert "Evidence stays in the parent run" in imported and "<img" not in imported
    assert (made["run"] / "report-v01" / PARENT_ROW.split("#")[0]).resolve().is_file()
    tags = Tags(cells("L-0a0001", "ios")).tags
    image = next(a for t, a in tags if t == "img")
    assert image["src"] == f"../screenshots/L-0a0001-{demo.RUN}-ios-toggles.png" and "data-evidence" in image
    assert any(t == "a" and a.get("href", "").startswith("../a11y/") and "data-evidence" in a for t, a in tags)
    assert "Mocked FE" in page.split("<main>")[0]  # the page-level note (rule 4)


def test_requirement_groups_cover_undeclared_unidentified_and_empty_requirements(made, deployed):
    def change(data):
        data["requirements"].append({"id": "ACME-12-AC4", "title": "Reminders follow the system", "source": "AC4"})
        row(data, "L-0a0004", "ios")["requirement_id"] = "ACME-12-AC9"
        row(data, "L-0a0004", "android").pop("requirement_id")
        row(data, "L-0a0002", "ios")["retest_parent"] = f"{demo.PARENT}:L-0a0005:android"
    edit(results(made), change)
    page = pages(generate(made, deployed))["results.html"]
    assert "<h3>ACME-12-AC9 · Not declared in run-results.json</h3>" in page
    assert '<section class="result-group" id="req-unidentified"><h3>Requirement not identified</h3>' in page
    assert "No scenario rows: this requirement has no coverage in the run" in section(page, "req-ACME-12-AC4")
    assert f"Retest of run result {demo.PARENT}:L-0a0005:android" in page and page.count(PARENT_ROW) == 2


def test_recordings_missing_files_and_mixed_data(made, deployed):
    recording = f"recordings/L-0a0001-{demo.RUN}-ios-open settings.mp4"
    (made["run"] / "recordings").mkdir()
    (made["run"] / recording).write_bytes(b"synthetic video bytes")
    absent = f"screenshots/L-0a0001-{demo.RUN}-ios-absent.png"

    def change(data):
        item = row(data, "L-0a0001", "ios")
        item["evidence"] += [recording, absent, recording]
        item["data_mode"] = "Mixed"
    edit(results(made), change)
    folder = generate(made, deployed)
    page = pages(folder)["results.html"]
    video = next(a for t, a in Tags(page).tags if t == "video")
    assert "controls" in video and video["preload"] == "metadata" and video["src"].endswith(".mp4#t=0.1") and "%20" in video["src"]
    assert page.count("open%20settings.mp4#t=0.1") == 1
    assert f'data-missing-evidence="{absent}"' in page and "absent.png · missing" in page
    assert '<span class="badge mock">Mixed</span>' in page
    listed = {a["localPath"] for a in json.loads((folder / gallery.MANIFEST).read_text())["attachments"]}
    assert recording in listed and absent not in listed


def test_a_folder_in_the_evidence_is_listed_but_never_attached(made, deployed):
    # `qa.py exec maestro` returns its debug output as a folder and executors cite it as evidence (gate 11)
    folder = "artifacts/L-0a0001/ios/maestro-prefix-101500"
    (made["run"] / folder).mkdir(parents=True)
    (made["run"] / folder / "maestro.log").write_text("/Users/someone/flow.yaml")  # a folder's files are never delivered
    edit(results(made), lambda data: row(data, "L-0a0001", "ios")["evidence"].append(folder))
    out = generate(made, deployed)
    page = pages(out)["results.html"]
    assert f'data-folder-evidence="{folder}"' in page and "maestro-prefix-101500/ · folder, not attached" in page
    listed = {a["localPath"] for a in json.loads((out / gallery.MANIFEST).read_text())["attachments"]}
    assert not any(path.startswith(folder) for path in listed)


def test_imported_rows_without_a_parent_report(made, deployed):
    import shutil
    shutil.rmtree(made["parent"] / "report-v01")
    page = pages(generate(made, deployed))["results.html"]
    assert "parent report not found" in page and "data-parent-report" not in page
    edit(results(made), lambda data: row(data, "L-0a0005", "android").update(imported_from="not-a-run-id"))
    assert "parent report not found" in pages(generate(made, deployed))["results.html"]


# --- open points and known and accepted ------------------------------------------------------------

def test_open_points_list_every_open_row_with_reason_and_unblock(made, deployed):
    (made["run"] / "results/broken.json").write_text("{not json")
    (made["run"] / "results/other.json").write_text(json.dumps({"platform": "ios", "cases": "none"}))
    page = pages(generate(made, deployed))["open.html"]
    rows = section(page, "open-rows")
    order = re.findall(r'href="results.html#row-([^"]+)"', rows)
    assert order == ["L-0a0002-android", "L-0a0003-android", "L-0a0004-ios", "L-0a0004-android"]
    assert "A proxy rule for the settings response on Android (build step 8)" in rows
    assert "A fix and a retest of: ACME-31" in rows
    assert "Should Reminders show as off when system notifications are off?" in rows and "clarification_needed" in rows
    assert "Cut at the time box; risk recorded" in rows and "over_time" in rows
    assert "<li class=\"verbatim\">Tablet layouts were not covered: no tablet was available.</li>" in section(page, "open-risks")
    assert "Mocked FE rows prove frontend behaviour only." in section(page, "limitations")
    assert "Affects L-0a0004 (ACME-12-AC2)" in section(page, "clarification-questions")


def test_open_risks_are_verbatim_and_never_dropped(made, deployed):
    risk = 'Payments with <b>3-D Secure</b> & "saved cards"\n  were not exercised'

    def change(data):
        data["open_risks"] = [risk]
        data["limitations"] = []
        for item in data["scenarios"]:
            if item["status"] in gallery.OPEN_STATUSES:
                item.update(status="NOT_APPLICABLE", reason="Not on this platform")
                item.pop("subtype", None)
    edit(results(made), change)
    (made["run"] / "clarification-questions.md").unlink()
    page = pages(generate(made, deployed))["open.html"]
    assert html.escape(risk, quote=True) in section(page, "open-risks") and "<b>" not in page
    assert "None recorded" in section(page, "open-rows") and "None recorded" in section(page, "limitations")
    assert "clarification-questions" not in page
    edit(results(made), lambda data: data.update(open_risks=[]))
    assert "None recorded" in section(pages(generate(made, deployed))["open.html"], "open-risks")


def test_known_and_accepted_lists_rejected_findings_and_risk_acceptance_without_changing_statuses(made, deployed):
    with made["rejected"].open("a") as handle:
        handle.write(json.dumps({"run_id": demo.RUN, "summary": "Spinner flickers once", "reason": "Known platform behaviour"}) + "\n")
        handle.write(json.dumps(["not", "a", "record"]) + "\n")
    with_acceptance = generate(made, deployed)
    page = pages(with_acceptance)["accepted.html"]
    found = section(page, "rejected-findings")
    assert "Toggle labels use title case" in found and "Matches the design system" in found and "L-0a0001 · iOS" in found
    assert "Spinner flickers once" in found and "Another issue&#x27;s finding" not in page
    accepted = section(page, "risk-acceptance")
    assert "Risk acceptance never changes a test status" in accepted and "Product owner (example)" in accepted
    assert '<a data-external rel="noreferrer" href="https://example.com/acme/ACME-12#comment-1">' in accepted
    assert "<td>L-0a0001</td><td>Android</td>" in accepted

    edit(made["run"] / "risk-acceptance.json", lambda data: data["acceptances"][0].update(link="see the meeting notes"))
    assert "<td>see the meeting notes</td>" in pages(generate(made, deployed))["accepted.html"]
    edit(made["run"] / "risk-acceptance.json", lambda data: data.update(acceptances=[]))
    without = generate(made, deployed)
    strip = lambda text: re.sub(r'<p class="meta">.*?</p>', "", main_of(text))  # noqa: E731
    for name in ("index.html", "results.html", "open.html"):
        assert strip(pages(with_acceptance)[name]) == strip(pages(without)[name])
    assert "None recorded" in section(pages(without)["accepted.html"], "risk-acceptance")
    (made["run"] / "risk-acceptance.json").unlink()
    made["rejected"].unlink()
    accepted_page = pages(generate(made, deployed))["accepted.html"]
    assert "None recorded" in section(accepted_page, "rejected-findings") and "None recorded" in section(accepted_page, "risk-acceptance")


def test_rejected_findings_file_must_be_valid_json_lines(tmp_path):
    path = tmp_path / "rejected.jsonl"
    path.write_text('{"issue": "ACME-12", "fingerprint": "abc"}\n\nnot json\n')
    with pytest.raises(HarnessError, match="line 3: invalid JSON"):
        gallery.rejected_findings(path, "ACME-12", "x")
    assert gallery.rejected_findings(tmp_path / "missing.jsonl", "ACME-12", "x") == []
    assert gallery.finding_text({"fingerprint": "abc"}) == "abc" and gallery.finding_text({"text": " t "}) == "t"


# --- safety ----------------------------------------------------------------------------------------

def test_inputs_are_data_never_html(made, deployed):
    attack = '<script>alert("x")</script><img src=x onerror="boom"> & more'

    def change(data):
        data["scope"] = attack
        data["issue_title"] = attack
        row(data, "L-0a0001", "ios")["title"] = attack
        data["context"][0]["value"] = attack
        data["open_risks"].append(attack)
    edit(results(made), change)
    for name, page in pages(generate(made, deployed)).items():
        tags = Tags(page).tags
        assert not any(t == "script" or "onerror" in a for t, a in tags), name
        assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;" in page and "Content-Security-Policy" in page
        assert "default-src 'none'" in page


@pytest.mark.parametrize("where, text, kind", [
    ("scope", "Authorization: Bearer " + "a" * 30, "a possible secret"),
    ("open_risks", "see /Users/example/notes.png", "a local absolute path"),
    ("context", "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJlc2lnbmF0dXJl", "a possible secret"),
    ("rejected", '"client_secret": "value"', "a possible secret"),
    ("clarification", "Open file:///tmp/a.txt", "a local absolute path"),
])
def test_secrets_and_local_paths_in_delivered_data_are_refused(made, deployed, where, text, kind):
    if where == "scope":
        edit(results(made), lambda data: data.update(scope=text))
    elif where == "open_risks":
        edit(results(made), lambda data: data["open_risks"].append(text))
    elif where == "context":
        edit(results(made), lambda data: data["context"][0].update(value=text))
    elif where == "rejected":
        with made["rejected"].open("a") as handle:
            handle.write(json.dumps({"issue": "ACME-12", "title": "Leak", "reason": text}) + "\n")
    else:
        (made["run"] / "clarification-questions.md").write_text(text)
    with pytest.raises(HarnessError, match=kind):
        generate(made, deployed)
    assert gallery.report_versions(made["run"]) == [] and not [p for p in made["run"].iterdir() if p.name.startswith(".report")]


def test_text_evidence_is_scanned_for_secrets_paths_identifiers_and_size(made, deployed, monkeypatch):
    tree = made["run"] / f"a11y/L-0a0001-{demo.RUN}-ios-toggles.json"
    original = tree.read_text()
    tree.write_text('{"access_token": "' + "x" * 30 + '"}')
    with pytest.raises(HarnessError, match=r"a11y/L-0a0001-.*ios-toggles.json contains a possible secret"):
        generate(made, deployed)
    tree.write_text('{"path": "/home/qa/shot.png"}')
    with pytest.raises(HarnessError, match="a local absolute path"):
        generate(made, deployed)
    (deployed / "config/test-accounts.local.json").write_text(json.dumps({"accounts": [
        {"alias": "customer A", "identifier": "qa.member@example.com"}]}))
    tree.write_text('{"label": "Signed in as qa.member@example.com"}')
    with pytest.raises(HarnessError, match="test account identifier"):
        generate(made, deployed)
    tree.write_text(original)
    monkeypatch.setattr(gallery, "MAX_SCAN_BYTES", 10)
    with pytest.raises(HarnessError, match="5 MB safety scan"):
        generate(made, deployed)


@pytest.mark.parametrize("path, message", [
    ("/tmp/shot.png", "plain path"), ("../outside.png", "plain path"), ("screenshots/../x.png", "plain path"),
    ("screenshots/./x.png", "plain path"), ("screenshots/x.png?raw", "plain path"), ("screenshots\\x.png", "plain path"),
    ("screenshots/%2e%2e/x.png", "plain path"), ("", "plain path"), ("private/boot.log", "private run file"),
    ("source/raw/issue.json", "private run file"), ("run-results.json", "private run file"), (".env", "private run file"),
    ("payloads/raw.mitm", "private run file"), ("artifacts/local-overrides/a.json", "private run file"),
    ("traces/trace.zip", "export a supported format"),
])
def test_unsafe_or_private_evidence_paths_are_refused(made, deployed, path, message):
    edit(results(made), lambda data: row(data, "L-0a0001", "ios")["evidence"].append(path))
    with pytest.raises(HarnessError, match=re.escape(message)):
        generate(made, deployed)


def test_symlinks_may_not_leave_the_run_folder(made, deployed, tmp_path):
    outside = tmp_path / "outside.png"
    outside.write_bytes(demo.png(4, 4, (0, 0, 0), (255, 255, 255)))
    link = made["run"] / "screenshots/link.png"
    link.symlink_to(outside)
    edit(results(made), lambda data: row(data, "L-0a0001", "ios")["evidence"].append("screenshots/link.png"))
    with pytest.raises(HarnessError, match="symlink that leaves the run folder"):
        generate(made, deployed)
    link.unlink()
    link.symlink_to(made["run"] / f"screenshots/L-0a0001-{demo.RUN}-ios-toggles.png")
    assert generate(made, deployed).name == "report-v01"
    (made["run"] / "clarification-questions.md").unlink()
    (made["run"] / "clarification-questions.md").symlink_to(outside)
    with pytest.raises(HarnessError, match="clarification-questions.md is a symlink"):
        generate(made, deployed)


def test_scan_text_reports_kinds_only():
    assert gallery.scan_text("plain words") == []
    assert gallery.scan_text("ghp_" + "a" * 30) == ["a possible secret"]
    assert gallery.scan_text("screenshots/private/x.png and raw/tmp/clip.mp4") == []
    assert gallery.scan_text("C:\\Users\\qa\\shot.png") == ["a local absolute path"]
    assert gallery.scan_text("under /opt/harness here", extra=("/opt/harness",)) == ["a local absolute path"]
    assert gallery.scan_text("x@example.com", accounts=[{"alias": "a", "identifier": "x@example.com"}]) == ["a test account identifier"]


# --- labels and CLI --------------------------------------------------------------------------------

def test_profile_overrides_page_titles_and_headings(made, deployed):
    allow_report_labels(deployed)
    set_profile(deployed, report_labels={"coverage": "Overview", "open_risks": "Remaining risks"},
                validator_labels={"executed_by": "Run by", "unverified": "UNVERIFIED"})
    rendered = pages(generate(made, deployed))
    assert "<title>ACME-12 · Overview</title>" in rendered["index.html"] and '>Overview</a>' in rendered["results.html"]
    assert '<h2>Remaining risks</h2>' in rendered["open.html"] and "<h2>Open risks</h2>" not in rendered["open.html"]
    assert '<h2>Run by</h2>' in rendered["index.html"] and '<th scope="col">Run by</th>' in rendered["results.html"]


@pytest.mark.parametrize("overrides, message", [
    ({"open_risk": "Risks"}, "unknown label"), ({"open_risks": " "}, "non-empty string")])
def test_profile_label_overrides_are_checked(deployed, overrides, message):
    allow_report_labels(deployed)
    set_profile(deployed, report_labels=overrides)
    with pytest.raises(HarnessError, match=message):
        gallery.load_labels(deployed)
    with pytest.raises(HarnessError, match="must be an object"):
        gallery.load_labels(deployed, {"report_labels": ["Coverage"]})


def test_executed_by_labels_follow_the_status_dictionary(template):
    labels = gallery.executed_by_labels(template, {"tester": {"name": ""}})
    assert labels["tester"] == "Tester" and labels["api-framework"] == "API framework"
    assert gallery.executed_by_labels(template, {"tester": {"name": "Jane Example"}})["tester"] == "Jane Example"
    assert gallery.load_labels(template)["open_risks"] == "Open risks"


def test_cli_generates_and_reports_refusals(made, deployed, capsys):
    assert gallery.main([str(made["run"]), "--rejected", str(made["rejected"])], root=deployed) == 0
    assert "report-v01:" in capsys.readouterr().out
    edit(results(made), lambda data: data.update(scope="see ~/Desktop/notes"))
    assert gallery.main([str(made["run"])], root=deployed) == 1
    assert "local absolute path" in capsys.readouterr().err
