"""Exploration P1: the tester's inbox findings become run evidence and findings files (design 7.2)."""
import json
from pathlib import Path

import pytest

from conftest import PNG, inbox, no_mask, write_json
from scripts import explore_intake, state
from scripts.common import HarnessError


def test_import_copies_masks_and_writes_findings(deployed, explore_run):
    inbox(deployed, "Basket: total wrong after removing an item", {"cart.png": PNG, "flow.mp4": b"v"},
          note="platform: ios\nfrequency: 2 of 2\nTotal stays at 30.")
    calls = []
    found = explore_intake.import_inbox(explore_run, deployed, mask=lambda run, root: calls.append(run) or {"deleted": []})
    f = found[0]
    assert f["id"] == "F-1" and f["title"] == "Basket: total wrong after removing an item" and f["platform"] == "ios"
    assert sorted(Path(p).parent.name for p in f["files"]) == ["recordings", "screenshots"]
    assert all(Path(p).name.startswith(f"F-1-{explore_run.name}-ios-") for p in f["files"])
    assert all((explore_run / p).is_file() for p in f["files"]) and calls == [explore_run]
    assert f["questions"] == ["build"]  # recording present, frequency given, no provenance yet
    assert f["answers"]["frequency"] == "2 of 2" and f["found_by"] == "tester"
    assert json.loads((explore_run / "findings/F-1.json").read_text()) == f
    assert f["source_folder"] == f"exploration-inbox/imported/{explore_run.name}/F-1 {f['title']}"
    assert (deployed / f["source_folder"]).is_dir()
    assert not (deployed / "exploration-inbox" / f["title"]).exists()
    assert state.load(explore_run, "run.json", deployed)["steps"][2]["status"] == "in_progress"


def test_titles_with_diacritics_and_spaces_give_safe_labels():
    taken = set()
    assert explore_intake.label("Zrzut ekranu – koszyk ŻÓŁTY", taken) == "zrzut-ekranu-koszyk-zolty"
    assert len(explore_intake.label("x" * 200, taken)) == 40
    assert explore_intake.label("§§§", taken) == "evidence"


def test_colliding_labels_get_unique_names(deployed, explore_run):
    inbox(deployed, "Two shots", {"screen 1.png": PNG, "screen-1.png": PNG}, note="platform: android")
    f = explore_intake.import_inbox(explore_run, deployed, mask=no_mask)[0]
    assert sorted(Path(p).name.rsplit("-android-", 1)[1] for p in f["files"]) == ["screen-1-2.png", "screen-1.png"]


def test_unsupported_files_are_refused_and_listed(deployed, explore_run):
    inbox(deployed, "Odd files", {"a.heic": b"x", "b.zip": b"x", "c.png": PNG, ".DS_Store": b"x"}, note="platform: ios")
    f = explore_intake.import_inbox(explore_run, deployed, mask=no_mask)[0]
    assert sorted(f["refused"]) == ["a.heic", "b.zip"] and len(f["files"]) == 1
    assert not list(explore_run.rglob("*heic*")) and not list(explore_run.rglob("*zip*"))


def test_masking_deletions_update_the_finding(deployed, explore_run):
    inbox(deployed, "Account screen", {"me.png": PNG}, note="platform: ios\nsteps: open Account\nfrequency: always")

    def mask(run, root):
        shot = next((run / "screenshots").glob("F-1-*"))
        shot.unlink()
        return {"deleted": [{"file": shot.relative_to(run).as_posix(), "reason": "identifier could not be masked"}]}
    f = explore_intake.import_inbox(explore_run, deployed, mask=mask)[0]
    assert f["files"] == [] and f["deleted"][0]["reason"] == "identifier could not be masked"
    assert f["questions"][0] == "attachments"


def test_platform_question_when_unknown(deployed, explore_run):
    inbox(deployed, "No platform", {"x.png": PNG}, note=None)
    f = explore_intake.import_inbox(explore_run, deployed, mask=no_mask)[0]
    assert f["platform"] is None and f["questions"][:1] == ["platform"]
    assert Path(f["files"][0]).parts[:2] == ("findings", "F-1")


def test_platform_from_a_file_name(deployed, explore_run):
    inbox(deployed, "Named", {"android-cart.png": PNG}, note=None)
    assert explore_intake.import_inbox(explore_run, deployed, mask=no_mask)[0]["platform"] == "android"


def test_answering_the_platform_moves_files_to_evidence_names(deployed, explore_run, monkeypatch):
    from scripts import account_mask
    inbox(deployed, "No platform", {"x.png": PNG}, note=None)
    explore_intake.import_inbox(explore_run, deployed, mask=no_mask)
    # waiting files were masked at import (account_mask covers findings/): moving them never needs a second pass
    monkeypatch.setattr(account_mask, "mask_run", lambda *a, **k: pytest.fail("masked again after the move"))
    f = explore_intake.answer(explore_run, "F-1", "platform", "android", root=deployed)
    assert f["platform"] == "android" and "platform" not in f["questions"]
    assert f["files"] == [f"screenshots/F-1-{explore_run.name}-android-x.png"]
    assert (explore_run / f["files"][0]).is_file() and not list((explore_run / "findings/F-1").glob("*"))
    with pytest.raises(HarnessError):
        explore_intake.answer(explore_run, "F-1", "platform", "windows", root=deployed)


def test_import_twice_and_empty_inbox_add_nothing(deployed, explore_run):
    assert explore_intake.import_inbox(explore_run, deployed, mask=no_mask) == []  # no inbox at all
    inbox(deployed, "Once", {"x.png": PNG}, note="platform: ios")
    assert len(explore_intake.import_inbox(explore_run, deployed, mask=no_mask)) == 1
    assert explore_intake.import_inbox(explore_run, deployed, mask=no_mask) == []
    inbox(deployed, "Second", {"y.png": PNG}, note="platform: ios")
    assert [f["id"] for f in explore_intake.import_inbox(explore_run, deployed, mask=no_mask)] == ["F-2"]
    assert [f["id"] for f in explore_intake.findings(explore_run)] == ["F-1", "F-2"]


def test_answer_records_and_closes_a_question(deployed, explore_run):
    inbox(deployed, "Q", {"x.png": PNG}, note="platform: ios")
    explore_intake.import_inbox(explore_run, deployed, mask=no_mask)
    f = explore_intake.answer(explore_run, "F-1", "frequency", "3 of 3", root=deployed)
    assert f["answers"]["frequency"] == "3 of 3" and "frequency" not in f["questions"]
    for finding, field, text in (("F-9", "frequency", "x"), ("F-1", "colour", "x"), ("F-1", "steps", " ")):
        with pytest.raises(HarnessError):
            explore_intake.answer(explore_run, finding, field, text, root=deployed)


def test_import_refuses_a_task_run(run_dir, deployed):
    with pytest.raises(HarnessError, match="explore run"):
        explore_intake.import_inbox(run_dir, deployed, mask=no_mask)


def test_main_lists_findings_with_open_questions(deployed, explore_run_with_finding, monkeypatch, capsys):
    monkeypatch.setattr(explore_intake, "ROOT", deployed)
    assert explore_intake.main(["list", str(explore_run_with_finding)]) == 0
    out = capsys.readouterr().out
    assert "F-1" in out and "Basket total" in out and "steps" in out


def test_qa_py_routes_explore_to_the_module():
    import qa
    assert qa.PASSTHROUGH["explore"][1] == "scripts.explore_intake"


def test_same_title_twice_keeps_both_source_folders(deployed, explore_run):
    for _ in range(3):
        inbox(deployed, "Same title", {"x.png": PNG}, note="platform: ios")
        explore_intake.import_inbox(explore_run, deployed, mask=no_mask)
    found = explore_intake.findings(explore_run)
    folders = [f["source_folder"] for f in found]
    assert [f["id"] for f in found] == ["F-1", "F-2", "F-3"] and len(set(folders)) == 3
    assert all((deployed / folder / "x.png").is_file() for folder in folders)


def test_findings_never_hold_an_account_identifier(deployed, explore_run):
    identifier = "qa+b@example.com"
    write_json(deployed / "config/test-accounts.local.json", {"accounts": [{"alias": "B", "identifier": identifier}]})
    inbox(deployed, f"Signed in as {identifier}", {"x.png": PNG}, note=f"platform: ios\nsteps: sign in as {identifier}")
    created = explore_intake.import_inbox(explore_run, deployed, mask=no_mask)
    answered = explore_intake.answer(explore_run, "F-1", "frequency", f"always for {identifier}", root=deployed)
    text = (explore_run / "findings/F-1.json").read_text()
    assert identifier not in text and "[account:B]" in text
    assert identifier not in json.dumps(created) and identifier not in json.dumps(answered)


def test_start_names_the_explore_procedure(deployed, monkeypatch, capsys):
    import qa
    monkeypatch.setattr(qa, "ROOT", deployed)
    assert qa.main(["start", "--mode", "explore"]) == 0
    out = capsys.readouterr().out
    assert "/qa-explore" in out and "/qa-ticket" not in out
