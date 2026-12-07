"""Exploration P2: a candidate the tester reproduced becomes a finding F-<n> (rule 22), so phase 1 writes its draft."""
import json

import pytest

from conftest import phone_charter_result, phone_evidence, phone_finding, write_json
from scripts import explore_intake, state
from scripts.common import HarnessError


@pytest.fixture
def merged_charter(ordered_charter, deployed):
    """ordered_charter after the merge of a result with two findings: CH-1-ios-1 and CH-1-ios-2 (its own screenshot)."""
    total = phone_evidence(ordered_charter)[2]
    second = phone_finding(steps=["Open the basket", "Add a second cake"], attempts="1 of 2", evidence=[total],
                           title="Second cake doubles the delivery fee")
    path = write_json(ordered_charter / "results/exec-ios-b1.json",
                      phone_charter_result(ordered_charter, [phone_finding(steps=["Open Rewards", "Scroll to Ways to earn"]),
                                                             second]))
    state.merge_result(ordered_charter, path, deployed)
    write_json(ordered_charter / "build-provenance.json", {"schema_version": 1, "platforms": {"ios": {"label": "1.0.2 (23)"}}})
    return ordered_charter


def test_promote_turns_a_candidate_into_a_finding(merged_charter, deployed):
    f = explore_intake.promote(merged_charter, "CH-1-ios-1", "Tester", deployed)
    assert (f["id"], f["found_by"], f["candidate"], f["reproduced_by"]) == ("F-1", "agent", "CH-1-ios-1", "Tester")
    assert f["answers"]["steps"] == "Open Rewards > Scroll to Ways to earn" and f["answers"]["frequency"] == "2 of 2"
    assert f["platform"] == "ios" and f["questions"] == [] and f["expected_source"] == "heuristic: CRUD"
    assert f["files"] == phone_evidence(merged_charter)[:2] and f["reproduced_at"]
    assert f["title"] == "Total ignores the removed item" and f["note"] == "The total stays at 30.00 after the swipe"
    assert json.loads((merged_charter / "findings/F-1.json").read_text()) == f


def test_promote_refuses_twice_and_unknown_and_reports_missing_evidence(merged_charter, deployed):
    explore_intake.promote(merged_charter, "CH-1-ios-1", "Tester", deployed)
    with pytest.raises(HarnessError, match="already F-1"):
        explore_intake.promote(merged_charter, "CH-1-ios-1", "Tester", deployed)
    for bad in ("CH-1-ios-9", "CH-7-ios-1", "F-1", "CH-1-android-1"):
        with pytest.raises(HarnessError):
            explore_intake.promote(merged_charter, bad, "Tester", deployed)
    (merged_charter / phone_evidence(merged_charter)[2]).unlink()
    f = explore_intake.promote(merged_charter, "CH-1-ios-2", "Tester", deployed)
    assert f["id"] == "F-2" and f["files"] == []
    assert f["deleted"] == [{"file": phone_evidence(merged_charter)[2], "reason": "missing at promotion"}]
    assert "attachments" in f["questions"]


def test_promote_needs_the_tester_who_reproduced_it(merged_charter, deployed):
    with pytest.raises(HarnessError, match="--reproduced-by"):
        explore_intake.promote(merged_charter, "CH-1-ios-1", " ", deployed)


def test_explore_promote_command(merged_charter, deployed, monkeypatch, capsys):
    from scripts import run_folder
    monkeypatch.setattr(explore_intake, "ROOT", deployed)
    monkeypatch.setattr(run_folder, "resolve_run", lambda root, ref: merged_charter)
    assert explore_intake.main(["promote", str(merged_charter), "--candidate", "CH-1-ios-1", "--reproduced-by", "Tester"]) == 0
    assert '"id": "F-1"' in capsys.readouterr().out



def test_promote_names_the_masking_reason_of_a_deleted_recording(ordered_charter, deployed, monkeypatch):
    from scripts import account_mask
    from test_explore_log import deleting_masker
    write_json(deployed / "config/test-accounts.local.json", {"accounts": [{"alias": "B", "identifier": "qa+b@example.com"}]})
    monkeypatch.setattr(account_mask, "check_tools", lambda *a, **k: None)
    monkeypatch.setattr(account_mask, "mask_recording", deleting_masker([]))
    path = write_json(ordered_charter / "results/exec-ios-b1.json", phone_charter_result(ordered_charter, [phone_finding()]))
    state.merge_result(ordered_charter, path, deployed)
    f = explore_intake.promote(ordered_charter, "CH-1-ios-1", "Tester", deployed)
    shot, video, _ = phone_evidence(ordered_charter)
    assert f["files"] == [shot] and f["deleted"] == [{"file": video, "reason": "could not be masked (ffmpeg)"}]
