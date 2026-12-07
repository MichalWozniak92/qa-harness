"""Exploration P2: mobile charter results and the exploration log (design 7.3 and 7.6)."""
import json
from pathlib import Path

import pytest

from conftest import phone_charter_result, phone_evidence, phone_finding, write_json
from scripts import state
from scripts.common import HarnessError


def _merge(run, result, root):
    path = write_json(run / "results/exec-ios-b1.json", result)
    return state.merge_result(run, path, root)


def _rows(root):
    return [json.loads(line) for line in (root / "ledger/exploration.jsonl").read_text().splitlines()]


def test_mobile_charter_merge_writes_exploration_and_one_log_row(ordered_charter, deployed):
    got = _merge(ordered_charter, phone_charter_result(ordered_charter, [phone_finding()]), deployed)
    assert got["kind"] == "charter" and got["findings"] == 1
    rows = _rows(deployed)
    assert len(rows) == 1
    row = rows[0]
    assert row["candidates"] == ["CH-1-ios-1"] and row["variant"] == "B" and row["trigger"] == "attended"
    assert row["hypotheses"] == {"confirmed": 1, "refuted": 0, "not_checked": 0}
    assert (row["run"], row["platform"], row["charter"], row["area"], row["build"]) == \
        (ordered_charter.name, "ios", "CH-1", "basket", "1.0.2 (23)")
    assert (row["screens"], row["heuristics"], row["data_variants"], row["minutes"]) == (["Basket"], ["CRUD"], ["two items"], 20)
    assert row["cost_usd"] is None and row["critical_path"] is None
    view = (ordered_charter / "exploration.md").read_text()
    assert "CH-1-ios-1" in view and "Swipe an item away" in view and "2 of 2" in view


def test_mobile_charter_finding_needs_steps_and_attempts(ordered_charter, deployed):
    for finding in (phone_finding(steps=None), phone_finding(attempts=None)):
        with pytest.raises(HarnessError, match="steps.*attempts"):
            _merge(ordered_charter, phone_charter_result(ordered_charter, [finding]), deployed)
    assert not (deployed / "ledger/exploration.jsonl").exists()
    assert not (ordered_charter / "exploration").exists() or not list((ordered_charter / "exploration").glob("CH-*"))


def test_attempts_have_the_form_n_of_m(ordered_charter, deployed):
    with pytest.raises(HarnessError):
        _merge(ordered_charter, phone_charter_result(ordered_charter, [phone_finding(attempts="twice")]), deployed)


# --- coverage (Task 5) --------------------------------------------------------------------------------

from datetime import datetime, timezone  # noqa: E402

from scripts import explore_log  # noqa: E402

DEC_7 = datetime(2026, 12, 7, tzinfo=timezone.utc)


def _profile(paths=("Purchase", "Sign-in"), max_age=14) -> dict:
    return {"critical_paths": [{"path": p, "failure_impact": "x", "weight": "high"} for p in paths],
            "explore": {"critical_path_max_age_days": max_age}}


def _row(area, date, critical_path=None, build="1.0 (1)", heuristics=(), data_variants=()):
    return {"date": date, "area": area, "critical_path": critical_path, "build": build, "heuristics": list(heuristics),
            "data_variants": list(data_variants)}


def test_coverage_counts_areas_and_ages_critical_paths(deployed):
    for entry in (_row("basket", "2026-12-01T10:00:00Z", "Purchase", heuristics=["CRUD"]),
                  _row("basket", "2026-12-05T00:00:00Z", "Purchase", build="1.0 (2)", heuristics=["boundaries"],
                       data_variants=["empty basket"]),
                  _row("loyalty", "2026-11-01T00:00:00Z")):
        explore_log.append(deployed, entry)
    cov = explore_log.coverage(deployed, _profile(), now=DEC_7)
    assert [a["area"] for a in cov["areas"]] == ["loyalty", "basket"]
    basket = cov["areas"][1]
    assert (basket["sessions"], basket["last"], basket["last_build"]) == (2, "2026-12-05T00:00:00Z", "1.0 (2)")
    assert basket["heuristics"] == ["CRUD", "boundaries"] and basket["data_variants"] == ["empty basket"]
    paths = {p["name"]: p for p in cov["critical_paths"]}
    assert paths["Purchase"]["age_days"] == 2 and paths["Purchase"]["stale"] is False
    assert paths["Sign-in"]["last"] is None and paths["Sign-in"]["age_days"] is None and paths["Sign-in"]["stale"] is True
    assert explore_log.coverage(deployed, _profile(max_age=1), now=DEC_7)["critical_paths"][0]["stale"] is True
    text = explore_log.render(cov)
    assert "loyalty" in text and "Sign-in" in text and "never" in text


def test_coverage_survives_missing_and_malformed_log(deployed):
    cov = explore_log.coverage(deployed, _profile(), now=DEC_7)
    assert cov["areas"] == [] and cov["skipped_lines"] == 0 and all(p["stale"] for p in cov["critical_paths"])
    (deployed / "ledger").mkdir(exist_ok=True)
    (deployed / "ledger/exploration.jsonl").write_text('{"area": "x", "date": "2026-12-01T00:00:00Z"}\nnot json\n\n[]\n')
    cov = explore_log.coverage(deployed, _profile(), now=DEC_7)
    assert cov["skipped_lines"] == 2 and [a["area"] for a in cov["areas"]] == ["x"]
    assert all(p["stale"] for p in cov["critical_paths"])


def test_explore_coverage_prints_the_summary(deployed, monkeypatch, capsys):
    from scripts import explore_intake
    monkeypatch.setattr(explore_intake, "ROOT", deployed)
    explore_log.append(deployed, _row("basket", "2026-12-05T00:00:00Z"))
    assert explore_intake.main(["coverage"]) == 0
    assert "basket" in capsys.readouterr().out



# --- masking of charter recordings (final review C1) ----------------------------------------------------

def deleting_masker(calls):
    def fake(path, accounts, runner=None, fps=2):
        calls.append(Path(path).name)
        Path(path).unlink()
        return {"path": str(path), "status": "deleted", "reason": "could not be masked (ffmpeg)"}
    return fake


def test_charter_recordings_are_masked_at_merge(ordered_charter, deployed, monkeypatch):
    from scripts import account_mask
    write_json(deployed / "config/test-accounts.local.json", {"accounts": [{"alias": "B", "identifier": "qa+b@example.com"}]})
    calls = []
    monkeypatch.setattr(account_mask, "check_tools", lambda *a, **k: None)
    monkeypatch.setattr(account_mask, "mask_recording", deleting_masker(calls))
    _merge(ordered_charter, phone_charter_result(ordered_charter, [phone_finding()]), deployed)
    video = phone_evidence(ordered_charter)[1]
    assert calls == [Path(video).name]
    stored = json.loads((ordered_charter / "exploration/CH-1-ios.json").read_text())
    assert stored["deleted"] == [{"file": video, "reason": "could not be masked (ffmpeg)"}]


def test_charter_merge_without_accounts_opens_no_recording(ordered_charter, deployed, monkeypatch):
    from scripts import account_mask
    monkeypatch.setattr(account_mask, "mask_recording", lambda *a, **k: pytest.fail("no test accounts: nothing to mask"))
    _merge(ordered_charter, phone_charter_result(ordered_charter, [phone_finding()]), deployed)
