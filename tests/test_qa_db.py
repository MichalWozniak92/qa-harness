from pathlib import Path
import contextlib
import json
import sqlite3
import stat

import pytest

from scripts import profile, qa_db
from scripts.common import HarnessError, iso

LATEST = 1 + len(list((Path(__file__).resolve().parents[1] / "migrations/db").glob("*.sql")))  # schema.sql is 1


@pytest.fixture
def db(deployed):
    qa_db.init(deployed)
    return qa_db.db_path(deployed)


def add_issues(path, count, status_category="To Do", priority="P2", issue_type="Bug", title="Checkout total is wrong"):
    with contextlib.closing(sqlite3.connect(path)) as conn, conn:
        start = conn.execute("SELECT COUNT(*) FROM jira_issues").fetchone()[0]
        for n in range(start, start + count):
            conn.execute("INSERT INTO jira_issues(key, issue_type, status, status_category, priority, reporter, created_at, "
                         "updated_at, title, content_hash) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (f"QAT-{n + 1}", issue_type, "Open", status_category, priority, "tester", iso(), iso(), f"{title} {n}", "h"))


def test_init_creates_private_database_with_fts(db, deployed):
    assert stat.S_IMODE(db.stat().st_mode) == 0o600 and stat.S_IMODE(db.parent.stat().st_mode) == 0o700
    assert qa_db.init(deployed) == LATEST  # idempotent
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
    assert {"jira_issues", "jira_links", "enrichment", "issues_fts", "testcases", "executions", "run_results",
            "defect_links", "sync_state"} <= tables


def test_migrations_apply_in_order(deployed):
    folder = deployed / "migrations/db"
    (folder / f"{LATEST + 1:04d}_add_note.sql").write_text("ALTER TABLE testcases ADD COLUMN note TEXT;")
    assert qa_db.init(deployed) == LATEST + 1
    (folder / f"{LATEST + 3:04d}_gap.sql").write_text("SELECT 1;")
    with pytest.raises(HarnessError, match="without gaps"):
        qa_db.init(deployed)
    (folder / f"{LATEST + 3:04d}_gap.sql").unlink()
    (folder / "bad name.sql").write_text("")
    with pytest.raises(HarnessError, match="Bad migration name"):
        qa_db.init(deployed)


def test_named_query_returns_rows_with_data_date_and_scope(db, deployed):
    data = profile.load(deployed)
    add_issues(db, 3, priority="P1")
    add_issues(db, 2, priority="P2")
    add_issues(db, 4, status_category="Done")
    qa_db.record_sync(db, "jira:QAT", 9, cursor="2026-11-26")
    result = qa_db.stats(deployed, data, "open_bugs_by_priority")
    assert result["rows"] == [["P1", 3], ["P2", 2]] and result["columns"] == ["priority", "open_issues"]
    assert result["as_of"] and not result["stale"] and result["scope"]["project"] == "QAT"
    assert "open_bugs_by_priority: 2 rows" in qa_db.render(result)


def test_more_than_50_rows_returns_only_the_count(db, deployed):
    data = profile.load(deployed)
    add_issues(db, 60)
    result = qa_db.stats(deployed, data, sql="SELECT key, title FROM jira_issues")
    assert result["rows"] is None and result["row_count"] == 60 and "GROUP BY" in result["message"]
    assert "60 rows exceed" in qa_db.render(result)
    capped = dict(data, stats_max_rows=10)
    assert qa_db.stats(deployed, capped, sql="SELECT key FROM jira_issues LIMIT 11")["rows"] is None
    assert len(qa_db.stats(deployed, data, sql="SELECT key FROM jira_issues LIMIT 50")["rows"]) == 50


@pytest.mark.parametrize("sql", [
    "DELETE FROM jira_issues",
    "PRAGMA user_version = 3",
    "SELECT 1; DELETE FROM jira_issues",
    "ATTACH DATABASE 'x.db' AS x",
    "/* hidden */ UPDATE jira_issues SET title = 'x'",
])
def test_only_select_and_with_are_accepted(db, deployed, sql):
    with pytest.raises(HarnessError):
        qa_db.stats(deployed, profile.load(deployed), sql=sql)


def test_with_wrapping_a_write_is_refused_by_the_read_only_connection(db, deployed):
    add_issues(db, 1)
    with pytest.raises(HarnessError, match="refused or failed"):
        qa_db.stats(deployed, profile.load(deployed), sql="WITH x AS (SELECT 1) DELETE FROM jira_issues")
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        assert conn.execute("SELECT COUNT(*) FROM jira_issues").fetchone()[0] == 1
    result = qa_db.stats(deployed, profile.load(deployed), sql="WITH x AS (SELECT key FROM jira_issues) SELECT COUNT(*) AS n FROM x -- note")
    assert result["rows"] == [[1]]


def test_duplicates_fts_and_parameters(db, deployed):
    data = profile.load(deployed)
    add_issues(db, 1, title="Payment screen freezes")
    add_issues(db, 1, title="Profile avatar missing")
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("INSERT INTO enrichment(key, summary, repro_steps, area, symptom, confidence, model, prompt_version, "
                     "content_hash, enriched_at) VALUES ('QAT-1','App freezes on payment','[\"open\"]','checkout','ui',8,'haiku','v1','h',?)", (iso(),))
    result = qa_db.stats(deployed, data, "possible_duplicates", params={"text": "payment freezes; DROP"})
    assert [row[0] for row in result["rows"]] == ["QAT-1"]
    narrowed = qa_db.stats(deployed, data, "possible_duplicates", params={"text": "payment", "area": "profile"})
    assert narrowed["rows"] == []
    with pytest.raises(HarnessError, match="needs parameters"):
        qa_db.stats(deployed, data, "affected_by_requirement")
    with pytest.raises(HarnessError, match="few words"):
        qa_db.fts_query("a b")
    assert qa_db.stats(deployed, data, "affected_by_requirement", params={"requirement_id": "QAT-1-AC1"})["rows"] == []


def test_every_named_query_runs_on_an_empty_database(db, deployed):
    data = profile.load(deployed)
    params = {"text": "checkout total", "reporter": "tester", "requirement_id": "QAT-1-AC1"}
    names = [q["name"] for q in qa_db.list_queries(deployed)]
    assert {"open_bugs_by_priority", "bugs_by_area", "possible_duplicates", "retest_queue", "affected_by_requirement"} <= set(names)
    for name in names:
        result = qa_db.stats(deployed, data, name, params=params)
        assert result["stale"] is True and result["as_of"] is None and "jira_sync" in result["note"]


def test_errors_for_unknown_queries_missing_database_and_bad_calls(deployed):
    data = profile.load(deployed)
    with pytest.raises(HarnessError, match="does not exist"):
        qa_db.stats(deployed, data, sql="SELECT 1")
    qa_db.init(deployed)
    with pytest.raises(HarnessError, match="Unknown query"):
        qa_db.stats(deployed, data, "nope")
    with pytest.raises(HarnessError, match="lowercase"):
        qa_db.load_query(deployed, "../x")
    with pytest.raises(HarnessError, match="either"):
        qa_db.stats(deployed, data)
    old = "2020-01-01T00:00:00Z"
    assert qa_db.is_stale(old, data) and not qa_db.is_stale(iso(), data)
    assert json.dumps(qa_db.stats(deployed, data, sql="SELECT 1 AS one"))
