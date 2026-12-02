"""daily_digest.py and daily.py without a model or Jira: run folders written in tmp, a temporary database, fake runners."""
import contextlib
import json
import os
import re
import sqlite3
import stat
import subprocess
from datetime import date, datetime

import pytest

from conftest import REPO
from scripts import claude_print, daily, daily_digest, jira_api, profile, qa_db, retest_queue
from scripts.common import HarnessError, parse_iso, read_json
from scripts.jsonschema_lite import validate

MONDAY = date(2026, 11, 30)
IN_WINDOW = "2026-11-28T12:00:00Z"   # Saturday noon: inside the Monday window in any time zone
LATER = "2026-11-30T12:00:00Z"
BEFORE = "2026-11-20T12:00:00Z"


@pytest.fixture(autouse=True)
def _never_the_real_model_or_jira(monkeypatch):
    """A model call without a fake runner, or a real Jira client, fails the test instead of spending money."""
    real = claude_print.run

    def guarded(*args, **kwargs):
        if "runner" not in kwargs:
            raise AssertionError("a test reached the real claude -p")
        return real(*args, **kwargs)
    monkeypatch.setattr(claude_print, "run", guarded)

    def refuse(*args, **kwargs):
        raise AssertionError("a test reached the real Jira client")
    monkeypatch.setattr(jira_api, "from_profile", refuse)


def touch(path, moment):
    ts = parse_iso(moment).timestamp()
    os.utime(path, (ts, ts))


def write(path, text, moment=IN_WINDOW):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if isinstance(text, str) else json.dumps(text))
    touch(path, moment)
    return path


def step(step_id, status, note=None):
    entry = {"id": step_id, "name": step_id.replace("_", " ").title(), "status": status, "owner": "superagent",
             "started_at": None, "finished_at": None, "outputs": []}
    if note:
        entry["note"] = note
    return entry


TASK_STEPS = ["scope", "prepare", "plan", "execute", "verify_report", "maintain", "close"]


def task_steps(done=4, blocked=None):
    steps = [step(s, "done" if i < done else "pending") for i, s in enumerate(TASK_STEPS)]
    if blocked:
        steps[done] = step(TASK_STEPS[done], "blocked", note=blocked)
    return steps


def scenario(case, status, executed_by, platform="ios", **extra):
    return {"id": case, "platform": platform, "title": f"Case {case[-2:]}", "classification": "requirement",
            "status": status, "data_mode": "Live", "assertion_scope": "ui", "evidence": [], "executed_by": executed_by, **extra}


def make_run(root, key, run_id, *, mode="lite", status="active", created=IN_WINDOW, updated=IN_WINDOW, steps=None,
             consents=(), writes=(), scenarios=(), verdict=None, plan_status="accepted", moment=IN_WINDOW):
    folder = root / "runs" / f"task-{key}" / run_id
    run = {"schema_version": 1, "revision": 3, "run_id": run_id, "kind": "task", "mode": mode, "issue": key,
           "created_at": created, "updated_at": updated, "status": status, "steps": steps or task_steps(),
           "consents": list(consents), "external_writes": list(writes)}
    write(folder / "run.json", run, moment)
    results = {"schema_version": 2, "revision": 2, "run_id": run_id, "issue": key, "scenarios": list(scenarios)}
    if verdict:
        results["verdict"] = {"status": verdict}
    write(folder / "run-results.json", results, moment)
    write(folder / "plan.json", {"status": plan_status}, moment)
    return folder


def consent(action, granted_at=LATER):
    return {"id": "C1", "action": action, "scope": "accepted change list", "granted_by": "Tester", "granted_at": granted_at}


@pytest.fixture
def data(deployed):
    return profile.load(deployed)


@pytest.fixture
def db(deployed):
    qa_db.init(deployed)
    path = qa_db.db_path(deployed)
    with contextlib.closing(sqlite3.connect(path)) as conn, conn:
        for key, priority, created, resolved, status in (
                ("ACME-30", "High", "2026-11-28T12:00:00.000+0100", None, "Open"),
                ("ACME-31", "High", "2026-11-29T09:00:00.000-0500", None, "Open"),
                ("ACME-32", "Low", "2026-11-10T12:00:00.000+0100", "2026-11-28T12:00:00.000+0100", "Done"),
                ("ACME-33", "Low", "2026-11-10T12:00:00.000+0100", None, "Open")):
            conn.execute("INSERT INTO jira_issues(key, issue_type, status, status_category, priority, reporter, created_at, "
                         "updated_at, resolved_at, title, description_md, content_hash) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                         (key, "Bug", status, "To Do", priority, "acc-1", created, created, resolved,
                          f"Checkout issue {key} in gate 4 run 20261127T130236Z-ab12", "Steps: open the cart.", "h"))
        conn.execute("INSERT INTO run_results(case_id, run_id, issue, platform, status, executed_by, classification, data_mode, "
                     "recorded_at) VALUES ('L-1a2b3c','r1','ACME-12','ios','PASS','agent','requirement','Live',?)", (IN_WINDOW,))
    qa_db.record_sync(path, "jira:QAT", 4, cursor="2026-11-30T12:00:00.000+0100")
    return path


@pytest.fixture
def runs(deployed):
    """ACME-12 worked on and still open, ACME-7 retest closed in the window, ACME-5 paused and idle, others excluded."""
    main = make_run(deployed, "ACME-12", "20261128T090000Z-ab12", updated=LATER,
                    steps=task_steps(done=4, blocked="Phone disconnected in run 20261128T090000Z-ab12 (gate 31)"),
                    consents=[consent("testomatio-publish")],
                    writes=[{"key": "w1", "system": "jira", "action": "comment", "target": "ACME-12", "status": "planned",
                             "planned_at": LATER}],
                    scenarios=[scenario("L-1a2b01", "PASS", "agent"), scenario("L-1a2b02", "PASS", "agent", "android"),
                               scenario("L-1a2b03", "PASS", "maestro"), scenario("L-1a2b04", "FAIL", "agent"),
                               scenario("L-1a2b05", "BLOCKED", "tester", "android", reason="Phone L-1a2b05 offline, see gate 31"),
                               scenario("L-1a2b06", "NOT_RUN", "agent", open_questions=["Is the cap per order?"])])
    write(main / "defect-handoff/bug-draft.md", "# Discount applied twice on L-1a2b04\n\n## Steps\n")
    write(main / "defect-handoff/old-draft.md", "# Old defect\n", BEFORE)
    write(main / "testcase-changes.md", "# Test case changes\n\n- Update L-1a2b01\n- Add a boundary case\n")
    write(main / "automation/flows/discount.yaml", "appId: x\n")
    write(main / "automation/flows/old.yaml", "appId: y\n", BEFORE)
    write(main / "requirements-review.md", "# Review\n")
    write(main / "static-findings.md", "# Findings\n", BEFORE)
    write(main / "design-review.md", "# Design review\n\n## Button colour\n\n## Spacing\n")
    write(main / "clarification-questions.md", "# Questions\n\n- Does the discount stack?\n- Who owns the copy?\n")
    write(main / "requests/static.json", {"status": "open", "role": "static-analysis", "reason": "Check the diff for gate 21"})
    write(main / "requests/done.json", {"status": "done", "role": "planner", "reason": "x"})
    make_run(deployed, "ACME-7", "retest_20261120T090000Z-ab07_20261129T090000Z-cd07", mode="retest", status="closed",
             steps=task_steps(done=7), scenarios=[scenario("L-2b3c01", "PASS", "agent", "android")], verdict="PASS")
    make_run(deployed, "ACME-5", "20261120T090000Z-ab05", status="paused", created=BEFORE, updated=BEFORE,
             steps=task_steps(done=2), plan_status="proposed", moment=BEFORE)
    make_run(deployed, "ACME-3", "20261119T090000Z-ab03", status="closed", created=BEFORE, updated=BEFORE,
             steps=task_steps(done=7), moment=BEFORE)
    make_run(deployed, "ACME-9", "20261202T090000Z-ab09", created="2026-12-02T12:00:00Z", updated="2026-12-02T12:00:00Z")
    write(deployed / "runs/task-ACME-8/20261128T090000Z-ab08/run.json", "{broken")
    write(deployed / "runs/discovery/20261128T090000Z-ab01/run.json", {"issue": None, "status": "active"})
    return main


def facts_of(deployed, data, **kwargs):
    return daily_digest.collect(deployed, MONDAY, data=data, **kwargs)


# --- window and text --------------------------------------------------------------------------------

def test_monday_window_starts_on_friday_midnight_local():
    start, end = daily_digest.window(MONDAY)
    assert start.weekday() == 4 and (start.date(), start.hour, start.minute) == (date(2026, 11, 27), 0, 0)
    assert (end.date(), end.hour) == (date(2026, 12, 1), 0) and start.tzinfo is not None and end > start
    assert daily_digest.window("2026-12-02")[0].date() == date(2026, 12, 1)            # Wednesday: since Tuesday
    assert daily_digest.window(date(2026, 11, 29))[0].date() == date(2026, 11, 27)     # Sunday: since Friday
    assert daily_digest.window(datetime(2026, 11, 28, 15))[0].date() == date(2026, 11, 27)
    assert daily_digest.window()[1].date() == date.today().fromordinal(date.today().toordinal() + 1)
    with pytest.raises(HarnessError, match="YYYY-MM-DD"):
        daily_digest.window("2026-13-01")


def test_plain_removes_harness_jargon():
    assert daily_digest.plain("Plan and acceptance (gate 4)") == "Plan and acceptance"
    assert daily_digest.plain("Blocked in 20261127T130236Z-5d65 on L-1a2b3c, rules 3 and 5") == "Blocked in on"
    assert daily_digest.plain("Stuck in retest_20261120T090000Z-ab07_20261129T090000Z-cd07 (gate 31)") == "Stuck in"
    assert daily_digest.jargon("see run-results.json and gate 12") == ["gate or rule number", "file name"]
    assert daily_digest.plain(None) == "" and daily_digest.jargon("ACME-12 retest passed") == []


# --- facts -----------------------------------------------------------------------------------------

def test_facts_follow_the_schema_without_run_ids_or_gate_numbers(deployed, data, db, runs):
    facts = facts_of(deployed, data)
    assert validate(facts, read_json(REPO / "config/daily-facts.schema.json")) == []
    assert daily_digest.check_facts(facts, deployed) == []
    dumped = json.dumps(facts)
    assert not re.search(r"\d{8}T\d{6}Z|L-[0-9a-f]{6}|\bgate \d|\.md\b|\.json\b", dumped)
    assert facts["date"] == "2026-11-30" and facts["language"] == "en"
    assert [t["key"] for t in facts["tickets"]] == ["ACME-12", "ACME-7", "ACME-5"]

    main, retest, idle = facts["tickets"]
    assert main["mode"] == "lite" and main["worked_in_window"] and main["run_status"] == "active"
    assert main["results"] == {"PASS": 3, "FAIL": 1, "BLOCKED": 1, "INCONCLUSIVE": 0, "NOT_RUN": 1, "NOT_APPLICABLE": 0}
    assert main["executed_by"] == {"agent": 4, "maestro": 1, "tester": 1}
    assert main["defect_drafts"] == ["Discount applied twice on"]
    assert main["testomat_changes"] == {"state": "accepted", "items": 2}
    assert main["automation_written"] == 1 and main["analyses"] == ["requirements review", "design review"]
    assert main["design_differences"] == 2 and main["open_questions"] == 3
    assert main["blockers"] == ["Case 05 on android is blocked: Phone offline, see",
                                "verification and report is blocked: Phone disconnected in run"]
    assert main["open_steps"] == ["verification and report", "test case maintenance", "closure"]
    assert main["waiting"] == ["Jira comment planned", "pending static-analysis work: Check the diff for"]
    assert main["consents_granted"] == ["testomat.io publication of the test case changes"]

    assert retest["mode"] == "retest" and retest["verdict"] == "PASS" and retest["open_steps"] == [] and retest["waiting"] == []
    assert idle["worked_in_window"] is False and idle["waiting"] == ["test plan waiting for the tester's acceptance"]
    assert idle["open_steps"][0] == "test plan and its acceptance"

    rows = {(r["fact"], r["priority"]): r["issues"] for r in facts["database"]["rows"]}
    assert rows == {("defects_created", "High"): 2, ("defects_resolved", "Low"): 1, ("results_recorded", "PASS"): 1}
    assert facts["database"]["available"] and facts["database"]["stale"] is False
    assert facts["retest_queue"] == {"status": "no_statuses", "as_of": None, "items": [],
                                     "message": "The project profile names no Jira statuses that mean ready for a retest"}


def test_testomat_change_list_states(deployed):
    lo, hi = (t.timestamp() for t in daily_digest.window(MONDAY))
    folder = make_run(deployed, "ACME-20", "20261128T090000Z-ab20")
    run = read_json(folder / "run.json")
    assert daily_digest._testomat_changes(folder, run, lo, hi) == {"state": "none", "items": 0}
    write(folder / "testcase-changes.md", "| Case | Change |\n| --- | --- |\n| A | update |\n| B | new |\n")
    assert daily_digest._testomat_changes(folder, run, lo, hi) == {"state": "waiting_for_acceptance", "items": 2}
    write(folder / "testcase-changes.md", "No changes: the feature is unchanged.\n")
    assert daily_digest._testomat_changes(folder, run, lo, hi) == {"state": "no_changes", "items": 0}
    touch(folder / "testcase-changes.md", BEFORE)
    assert daily_digest._testomat_changes(folder, run, lo, hi)["state"] == "none"
    old = dict(run, consents=[consent("testomat_publish", BEFORE)])
    assert daily_digest._testomat_changes(folder, old, lo, hi) == {"state": "none", "items": 0}
    assert daily_digest._consent_label("budget-limits") == "budget limits"


def test_database_and_retest_queue_states_in_the_facts(deployed, data, monkeypatch, tmp_path):
    facts = facts_of(deployed, data, db=tmp_path / "missing.sqlite")
    assert facts["database"] == {"available": False, "message": "No project database yet (run the Jira sync)"}
    assert facts["tickets"] == [] and facts["retest_queue"]["status"] == "no_statuses"

    with_statuses = dict(data, retest_statuses=["Ready for QA"], ai_policy=dict(data["ai_policy"], ticket_text="denied"))
    unavailable = facts_of(deployed, with_statuses, db=tmp_path / "missing.sqlite")
    assert unavailable["retest_queue"]["status"] == "unavailable" and "does not exist" in unavailable["retest_queue"]["message"]

    qa_db.init(deployed)
    path = qa_db.db_path(deployed)
    qa_db.record_sync(path, "jira:QAT", 0)
    monkeypatch.setattr(qa_db, "stats", lambda *a, **k: (_ for _ in ()).throw(HarnessError("Query refused or failed: x")))
    refused = facts_of(deployed, data)
    assert refused["database"] == {"available": False, "message": "Query refused or failed: x"}
    monkeypatch.setattr(qa_db, "stats", lambda *a, **k: {"as_of": None, "stale": True, "rows": None,
                                                         "message": "60 rows exceed stats_max_rows=50; aggregate"})
    assert facts_of(deployed, data)["database"]["message"].startswith("60 rows exceed")


def test_retest_items_and_sync_note_reach_the_facts(deployed, data, db, runs, monkeypatch):
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE jira_issues SET status = 'Ready for QA', reporter = 'acc-1' WHERE key = 'ACME-33'")
        conn.execute("UPDATE sync_state SET synced_at = '2026-01-01T00:00:00Z'")
    qa_db.record_sync(db, retest_queue.myself_source(data), 0, cursor="acc-1")
    synced = []
    monkeypatch.setattr(retest_queue.jira_sync, "sync", lambda *a, **k: synced.append(k["client"]) or {"inserted": 1, "updated": 2})
    client = object()  # the stand-in client reaches the (patched) sync; the account comes from the cache
    hidden = facts_of(deployed, dict(data, retest_statuses=["Ready for QA"], ai_policy=dict(data["ai_policy"], ticket_text="denied")),
                      jira=client)
    assert synced == [client]
    assert hidden["retest_queue"]["items"] == [{"key": "ACME-33", "status": "Ready for QA", "priority": "Low", "basis": "description"}]
    assert hidden["database"]["sync"] == "synced first: 1 new, 2 updated"
    shown = facts_of(deployed, dict(data, retest_statuses=["Ready for QA"]), jira=client)
    assert shown["retest_queue"]["items"][0]["title"] == "Checkout issue ACME-33 in run"
    assert daily_digest.check_facts(shown, deployed) == []


def test_facts_check_reports_jargon_and_ticket_cap(deployed, data, runs, monkeypatch):
    facts = facts_of(deployed, data)
    facts["tickets"][0]["blockers"].append("stuck at gate 4")
    assert any("gate or rule number" in e for e in daily_digest.check_facts(facts, deployed))
    monkeypatch.setattr(daily_digest, "MAX_TICKETS", 1)
    capped = facts_of(deployed, data)
    assert len(capped["tickets"]) == 1 and capped["runs_not_listed"] == 2
    monkeypatch.setattr(daily_digest, "check_facts", lambda facts, root: ["bad"])
    with pytest.raises(HarnessError, match="failed their check"):
        facts_of(deployed, data)


def test_digest_cli_prints_json(deployed, capsys):
    assert daily_digest.main(["--date", "2026-11-30"], root=deployed) == 0
    assert json.loads(capsys.readouterr().out)["date"] == "2026-11-30"
    assert daily_digest.main(["--date", "30.11.2026"], root=deployed) == 2
    assert "YYYY-MM-DD" in capsys.readouterr().err


# --- summary ---------------------------------------------------------------------------------------

def payload(summary, cost=0.0012, error=False, subtype="success"):
    return {"is_error": error, "subtype": subtype, "total_cost_usd": cost, "structured_output": summary,
            "modelUsage": {"claude-haiku-5-5": {}}, "usage": {"input_tokens": 1500, "output_tokens": 90}, "duration_ms": 900}


def runner_for(*answers):
    calls = []

    def run(cmd, input=None, **kwargs):
        calls.append({"cmd": cmd, "input": json.loads(input), "kwargs": kwargs})
        answer = answers[min(len(calls), len(answers)) - 1]
        if isinstance(answer, str):
            return subprocess.CompletedProcess(cmd, 1, answer, "")
        return subprocess.CompletedProcess(cmd, 0, json.dumps(answer), "")
    run.calls = calls
    return run


GOOD = {
    "yesterday": [{"key": "ACME-12", "text": "Checkout discount tested on iOS and Android, 3 cases passed and 1 defect drafted."},
                  {"key": "ACME-7", "text": "ACME-7: Retest of the discount fix passed on Android."}],
    "today": [{"key": "ACME-12", "text": "Verification and report of the checkout discount results."}],
    "blockers": [{"key": "ACME-12", "text": "The Android payment case is blocked because the phone is offline."}],
}


def test_summary_is_written_checked_and_saved_privately(deployed, data, db, runs):
    runner = runner_for(payload(GOOD))
    result = daily.run(deployed, MONDAY, runner, data=data)
    assert result["status"] == "model" and result["attempts"] == 1 and result["errors"] == []
    assert result["text"].splitlines()[:3] == ["**Yesterday**", "- ACME-12: Checkout discount tested on iOS and Android, "
                                               "3 cases passed and 1 defect drafted.", "- ACME-7: Retest of the discount fix passed on Android."]
    assert "**Blockers**" in result["text"] and result["cost_usd"] == 0.0012 and result["model"] == "claude-haiku-5-5"
    path = deployed / "runs/daily/2026-11-30.md"
    assert result["path"] == str(path) and path.read_text().startswith("# Daily 2026-11-30\n\n**Yesterday**")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    cmd = runner.calls[0]["cmd"]
    assert cmd[cmd.index("--model") + 1] == "haiku" and cmd[cmd.index("--tools") + 1] == ""
    assert cmd[cmd.index("--max-budget-usd") + 1] == "0.0500" and "--no-session-persistence" in cmd
    assert "--json-schema" in cmd and runner.calls[0]["kwargs"]["cwd"] != str(deployed)
    assert runner.calls[0]["input"]["facts"]["tickets"][0]["key"] == "ACME-12"
    assert "prompt-version: daily-1" in cmd[cmd.index("--system-prompt") + 1]
    log = (deployed / "docs/token-log.md").read_text()
    assert "| daily | claude-haiku-5-5 | 1 |" in log and "model, 4 bullets, 1 attempts" in log


def test_bullet_with_an_unknown_key_is_refused_then_retried(deployed, data, db, runs):
    bad = dict(GOOD, today=[{"key": "ACME-99", "text": "Start the payment epic."}])
    runner = runner_for(payload(bad), payload(GOOD))
    result = daily.run(deployed, MONDAY, runner, data=data)
    assert result["status"] == "model" and result["attempts"] == 2 and "ACME-99" not in result["text"]
    assert runner.calls[1]["input"]["previous_answer_refused_because"] == ["today: ACME-99 is not in the facts"]
    assert result["cost_usd"] == 0.0024


def test_two_refusals_show_the_facts_table(deployed, data, db, runs):
    bad = dict(GOOD, today=[{"key": "ACME-99", "text": "Start the payment epic."}])
    runner = runner_for(payload(bad))
    result = daily.run(deployed, MONDAY, runner, data=data)
    assert result["status"] == "facts_table" and result["attempts"] == 2
    assert result["errors"] == ["today: ACME-99 is not in the facts"]
    text = result["text"]
    assert "here are the facts themselves" in text and "| ACME-12 | lite | 3 PASS, 1 FAIL, 1 BLOCKED, 1 NOT_RUN |" in text
    assert "| ACME-7 | retest | 1 PASS | agent 1 | - | - |" in text and "ACME-99" not in text
    assert (deployed / "runs/daily/2026-11-30.md").read_text().endswith(text)
    assert "facts_table, 0 bullets, 2 attempts" in (deployed / "docs/token-log.md").read_text()


@pytest.mark.parametrize("summary, error", [
    (dict(GOOD, today=[{"key": "ACME-7", "text": "Plan more retests."}]), "today: ACME-7 has no open step"),
    (dict(GOOD, yesterday=[{"key": "ACME-5", "text": "Plan written."}]), "yesterday: ACME-5 was not worked on"),
    (dict(GOOD, blockers=[{"key": "ACME-7", "text": "Waiting for a build."}]), "blockers: ACME-7 has no blocker"),
    (dict(GOOD, today=[{"key": "ACME-12", "text": "Report run 20261128T090000Z-ab12 results."}]), "contains a run ID"),
    (dict(GOOD, today=[{"key": "ACME-12", "text": "Pass gate 10 for the release."}]), "contains a gate or rule number"),
    (dict(GOOD, today=[{"key": "ACME-12", "text": "Verify results. Then write the report."}]), "more than one sentence"),
    (dict(GOOD, today=[{"key": "ACME-12", "text": "Compare with ACME-404 before the report."}]), "names ACME-404"),
    (dict(GOOD, yesterday=GOOD["yesterday"] * 3), "at most 6 in total"),
    ({"yesterday": [], "today": []}, "blockers"),
    ("just text", "no structured summary"),
])
def test_check_summary_refuses_bullets_not_covered_by_the_facts(deployed, data, runs, summary, error):
    facts = facts_of(deployed, data)
    assert daily.check_summary(GOOD, facts) == []
    assert any(error in e for e in daily.check_summary(summary, facts)), daily.check_summary(summary, facts)


def test_retest_queue_items_are_today_work(deployed, data, runs):
    facts = facts_of(deployed, data)
    facts["retest_queue"]["items"] = [{"key": "ACME-33", "status": "Ready for QA", "priority": "Low", "basis": "enrichment"}]
    assert daily.check_summary(dict(GOOD, today=[{"key": "ACME-33", "text": "Retest the fixed discount."}]), facts) == []
    assert "Ready for a retest: ACME-33 (Ready for QA)" in daily.facts_table(facts, "Facts:")


def test_model_failures_fall_back_to_the_facts_table(deployed, data, db, runs):
    budget = runner_for(payload(None, error=True, subtype="error_max_budget_usd"))
    result = daily.run(deployed, MONDAY, budget, data=data)
    assert result["status"] == "facts_table" and result["attempts"] == 2 and "error_max_budget_usd" in result["errors"][0]
    limit = runner_for("Claude usage limit reached|1764600000")
    stopped = daily.run(deployed, MONDAY, limit, data=data)
    assert stopped["status"] == "facts_table" and len(limit.calls) == 1 and "usage limit" in stopped["errors"][0]
    broken = runner_for("not json")
    failed = daily.run(deployed, MONDAY, broken, data=data)
    assert len(broken.calls) == 2 and failed["attempts"] == 0 and failed["cost_usd"] == 0


def test_other_language_uses_the_model_headings(deployed, data, db, runs):
    summary = dict(GOOD, blockers=[], headings={"yesterday": "Wczoraj", "today": "Dzisiaj", "blockers": "Blokery",
                                                "none": "Brak."})
    result = daily.run(deployed, MONDAY, runner_for(payload(summary)), data=dict(data, artifact_language="pl"))
    assert result["text"].startswith("**Wczoraj**") and "**Blokery**\n- Brak." in result["text"]
    english = daily.render(summary, "en")
    assert "**Yesterday**" in english and "- Nothing to report." in english
    # step 5 demo: the tester wants the daily in Polish while Jira comments stay English (artifact_language)
    runner = runner_for(payload(summary))
    result = daily.run(deployed, MONDAY, runner, data=dict(data, artifact_language="en", daily_language="pl"))
    assert result["text"].startswith("**Wczoraj**")


def test_nothing_to_report_needs_no_model_call(deployed, data, capsys):
    runner = runner_for(payload(GOOD))
    result = daily.run(deployed, MONDAY, runner, data=data)
    assert result["status"] == "empty" and runner.calls == [] and result["cost_usd"] == 0
    assert result["text"].startswith("Nothing recorded in the run folders since 2026-11-2")
    assert stat.S_IMODE((deployed / "runs/daily/2026-11-30.md").stat().st_mode) == 0o600
    assert not (deployed / "docs/token-log.md").exists()
    with pytest.raises(HarnessError, match="not confirmed"):
        daily.run(deployed, MONDAY, runner, data=dict(data, ai_policy={"confirmed": False}))
    assert daily.model_name(deployed) == "haiku" and daily.model_name(deployed / "nowhere") == "haiku"
    assert daily.main(["--date", "2026-11-30"], root=deployed) == 0
    out = capsys.readouterr().out
    assert "Nothing recorded" in out and "Saved to" in out and "cost USD 0.0000" in out
    assert daily.main(["--date", "2026-11-30", "--json"], root=deployed) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "empty"
    assert daily.main(["--date", "bad"], root=deployed) == 2


def test_cli_notes_a_refused_text(deployed, monkeypatch, capsys):
    monkeypatch.setattr(daily, "run", lambda root, day: {"text": "table\n", "status": "facts_table", "errors": ["x: y"],
                                                         "path": "runs/daily/d.md", "cost_usd": 0.002})
    assert daily.main([], root=deployed) == 0
    assert "model text refused: x: y" in capsys.readouterr().out
