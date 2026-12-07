"""Session-scoped consent without a run (rule 43, gate 24): the store behind qa.py consent."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from scripts import session_consent
from scripts.common import HarnessError, parse_iso

T = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)


def test_add_records_session_and_expiry(deployed):
    entry = session_consent.add(deployed, "subagent:Plan", "builder check", "Tester", "s1", now=T)
    assert set(entry) == {"at", "action", "scope", "by", "session", "expires_at"}
    assert entry["session"] == "s1" and parse_iso(entry["expires_at"]) == T + timedelta(hours=12)
    lines = (deployed / "ledger/consents.jsonl").read_text().splitlines()
    assert [json.loads(line)["action"] for line in lines] == ["subagent:Plan"]


@pytest.mark.parametrize("action", ["testomatio-publish", "jira-comment", "Plan", "", "subagent:", "agent-definition:"])
def test_add_refuses_other_actions(deployed, action):
    with pytest.raises(HarnessError):
        session_consent.add(deployed, action, "x", "Tester", "s1", now=T)


@pytest.mark.parametrize("session", [None, ""])
def test_add_refuses_missing_session(deployed, session):
    with pytest.raises(HarnessError, match="CLAUDE_CODE_SESSION_ID"):
        session_consent.add(deployed, "subagent:Plan", "x", "Tester", session, now=T)


@pytest.mark.parametrize("field", ["scope", "by"])
def test_add_refuses_an_empty_scope_or_tester(deployed, field):
    values = {"scope": "x", "by": "Tester", field: " "}
    with pytest.raises(HarnessError):
        session_consent.add(deployed, "subagent:Plan", values["scope"], values["by"], "s1", now=T)


@pytest.mark.parametrize("hours", [0, -1, 24.5, 25])
def test_hours_out_of_range_are_refused(deployed, hours):
    with pytest.raises(HarnessError):
        session_consent.add(deployed, "subagent:Plan", "x", "Tester", "s1", hours=hours, now=T)
    assert session_consent.add(deployed, "subagent:Plan", "x", "Tester", "s1", hours=24, now=T)


def test_active_matches_session_and_expiry(deployed):
    session_consent.add(deployed, "subagent:Plan", "x", "Tester", "s1", now=T)
    session_consent.add(deployed, "agent-definition:project-x", "y", "Tester", "s2", hours=1, now=T)
    assert [e["action"] for e in session_consent.active(deployed, "s1", now=T)] == ["subagent:Plan"]
    assert session_consent.has(deployed, "agent-definition:project-x", "s2", now=T + timedelta(minutes=59))
    assert not session_consent.has(deployed, "agent-definition:project-x", "s2", now=T + timedelta(hours=1))
    assert not session_consent.has(deployed, "subagent:Plan", "s2", now=T)
    assert session_consent.active(deployed, "s1", now=T + timedelta(hours=13)) == []


def test_active_skips_malformed_lines(deployed):
    session_consent.add(deployed, "subagent:Plan", "x", "Tester", "s1", now=T)
    with (deployed / "ledger/consents.jsonl").open("a") as handle:
        handle.write('{"action": "subagent:Plan", "session": "s1"\n')  # half-written
        handle.write("not json\n")
        handle.write("[1, 2]\n")
        handle.write('{"action": "subagent:Plan", "session": "s1", "expires_at": "garbage"}\n')
    assert session_consent.has(deployed, "subagent:Plan", "s1", now=T)
    assert len(session_consent.active(deployed, "s1", now=T)) == 1


def test_active_without_a_file_is_empty(deployed):
    assert session_consent.active(deployed, "s1", now=T) == []


@pytest.mark.parametrize("session", [None, ""])
def test_has_never_matches_without_a_session(deployed, session):
    session_consent.add(deployed, "subagent:Plan", "x", "Tester", "s1", now=T)
    assert not session_consent.has(deployed, "subagent:Plan", session, now=T)


def test_main_reads_the_session_from_the_environment(deployed, monkeypatch, capsys):
    monkeypatch.setattr(session_consent, "ROOT", deployed)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s9")
    assert session_consent.main(["add", "--action", "subagent:Plan", "--scope", "builder check", "--by", "Tester"]) == 0
    assert json.loads(capsys.readouterr().out)["session"] == "s9"
    assert session_consent.main(["list"]) == 0
    assert "subagent:Plan" in capsys.readouterr().out
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    with pytest.raises(HarnessError, match="CLAUDE_CODE_SESSION_ID"):
        session_consent.main(["add", "--action", "subagent:Plan", "--scope", "x", "--by", "Tester"])


def test_qa_py_routes_consent_to_the_module():
    import qa
    assert qa.PASSTHROUGH["consent"][1] == "scripts.session_consent"
