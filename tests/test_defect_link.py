"""qa.py defect link for exploration findings (exploration P1)."""
import argparse
import json

import pytest

from scripts import defect_link, report_cli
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
