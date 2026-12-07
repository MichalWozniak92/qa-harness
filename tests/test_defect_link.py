"""qa.py defect link for exploration findings (exploration P1)."""
import argparse
import contextlib
import json
import sqlite3

import pytest

from conftest import PNG, inbox, no_mask
from scripts import defect_link, explore_intake, qa_db, report_cli
from scripts.common import HarnessError


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    report_cli.register(parser.add_subparsers(dest="command", required=True))
    return parser


def test_link_finding_writes_the_key(deployed, explore_run_with_finding):
    got = defect_link.link_finding(explore_run_with_finding, "F-1", "QAT-1", "Tester", deployed)
    data = json.loads((explore_run_with_finding / "findings/F-1.json").read_text())
    assert got["finding"] == "F-1" and got["key"] == "QAT-1"
    assert (data["jira_key"], data["linked_by"]) == ("QAT-1", "Tester") and data["linked_at"]
    with pytest.raises(HarnessError):
        defect_link.link_finding(explore_run_with_finding, "F-9", "QAT-2", "Tester", deployed)


def test_defect_link_takes_case_with_platform_or_finding(deployed, explore_run_with_finding, monkeypatch, capsys):
    monkeypatch.setattr(report_cli, "ROOT", deployed)
    run = str(explore_run_with_finding)
    args = _parser().parse_args(["defect", "link", run, "--finding", "F-1", "--key", "QAT-1", "--by", "Tester"])
    assert report_cli.cmd_defect(args) == 0 and '"finding": "F-1"' in capsys.readouterr().out
    for argv in (["--case", "L-1a2b3c", "--finding", "F-1"], []):
        with pytest.raises(SystemExit):
            _parser().parse_args(["defect", "link", run, *argv, "--key", "QAT-2", "--by", "Tester"])
    args = _parser().parse_args(["defect", "link", run, "--case", "L-1a2b3c", "--key", "QAT-2", "--by", "Tester"])
    with pytest.raises(HarnessError, match="--platform"):
        report_cli.cmd_defect(args)


def test_link_finding_refuses_an_unknown_platform_or_a_bad_key(deployed, explore_run):
    inbox(deployed, "No platform", {"x.png": PNG})
    explore_intake.import_inbox(explore_run, deployed, mask=no_mask)
    with pytest.raises(HarnessError, match="platform"):
        defect_link.link_finding(explore_run, "F-1", "QAT-1", "Tester", deployed)
    explore_intake.answer(explore_run, "F-1", "platform", "ios", root=deployed)
    with pytest.raises(HarnessError, match="not a Jira key"):
        defect_link.link_finding(explore_run, "F-1", "not a key", "Tester", deployed)
    assert "jira_key" not in json.loads((explore_run / "findings/F-1.json").read_text())


def test_link_finding_adds_a_defect_links_row(deployed, explore_run_with_finding):
    qa_db.init(deployed)
    got = defect_link.link_finding(explore_run_with_finding, "F-1", "QAT-1", "Tester", deployed)
    with contextlib.closing(sqlite3.connect(qa_db.db_path(deployed))) as conn:
        row = conn.execute("SELECT case_id, platform, run_id FROM defect_links WHERE jira_key = 'QAT-1'").fetchone()
    assert got["defect_links_rows"] == 1 and row == ("F-1", "ios", explore_run_with_finding.name)
