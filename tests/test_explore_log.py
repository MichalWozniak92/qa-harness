"""Exploration P2: mobile charter results and the exploration log (design 7.3 and 7.6)."""
import json

import pytest

from conftest import phone_charter_result, phone_finding, write_json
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
