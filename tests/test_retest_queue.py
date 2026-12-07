"""retest_queue.py without network: fake Jira transport, a temporary database built with qa_db.init."""
import contextlib
import json
import sqlite3

import pytest

from scripts import jira_api, profile, qa_db, retest_queue
from scripts.common import HarnessError, iso

READY = "Ready for QA"
ACCOUNT = "acc-tester-1"


@pytest.fixture(autouse=True)
def _never_the_real_jira(monkeypatch):
    """Every Jira call goes through a fake client; building the real one (keychain, network) fails the test."""
    def refuse(*args, **kwargs):
        raise AssertionError("a test reached the real Jira client")
    monkeypatch.setattr(jira_api, "from_profile", refuse)


class FakeTransport:
    """Routes (method, path) to canned answers and records every call."""

    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def __call__(self, method, url, headers, body, timeout):
        path = url.split("/ex/jira/cloud-1", 1)[-1].split("?")[0]
        self.calls.append((method, path))
        status, data = self.routes.get((method, path), (404, {"errorMessages": ["no route"]}))
        return jira_api.Response(status, json.dumps(data).encode(), {"Retry-After": "0"})

    def count(self, path):
        return sum(1 for _, p in self.calls if p == path)


def fake_jira(**routes):
    table = {("GET", "/rest/api/3/myself"): (200, {"accountId": ACCOUNT, "displayName": "Tester"}),
             ("GET", "/rest/api/3/field"): (200, []),
             ("POST", "/rest/api/3/search/jql"): (200, {"issues": [], "isLast": True})}
    table.update({tuple(k.split(" ", 1)): v for k, v in routes.items()})
    transport = FakeTransport(table)
    client = jira_api.JiraClient("example.atlassian.net", "qa@example.com", "token", cloud_id="cloud-1",
                                 transport=transport, sleep=lambda s: None)
    return client, transport


def add_issue(path, key, status=READY, reporter=ACCOUNT, priority="High", updated="2026-11-30T10:00:00.000+0100",
              description="Steps: open the cart, apply the code. The total ignores the discount."):
    with contextlib.closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("INSERT INTO jira_issues(key, issue_type, status, status_category, priority, reporter, created_at, "
                     "updated_at, title, description_md, content_hash) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (key, "Bug", status, "In Progress", priority, reporter, "2026-11-20T10:00:00.000+0100", updated,
                      f"Discount problem {key}", description, "h"))


@pytest.fixture
def data(deployed):
    return dict(profile.load(deployed), retest_statuses=[READY, "In QA"])


@pytest.fixture
def db(deployed):
    qa_db.init(deployed)
    path = qa_db.db_path(deployed)
    add_issue(path, "ACME-12", updated="2026-11-30T12:00:00.000+0100")
    add_issue(path, "ACME-7", priority="Low", updated="2026-11-29T12:00:00.000+0100")
    add_issue(path, "ACME-3", updated="2026-11-28T12:00:00.000+0100", description=None)
    add_issue(path, "ACME-40", reporter="someone-else")
    add_issue(path, "ACME-41", status="Open")
    with contextlib.closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("INSERT INTO defect_links(jira_key, case_id, run_id, platform, build, linked_at, evidence_path) "
                     "VALUES ('ACME-12','L-1a2b3c','20261127T130236Z-ab12','android','1.4.0 (812)','2026-11-27T15:00:00Z',"
                     "'runs/task-ACME-10/20261127T130236Z-ab12/screenshots/L-1a2b3c-android-total.png')")
        conn.execute("INSERT INTO enrichment(key, summary, repro_steps, area, symptom, platforms, confidence, model, "
                     "prompt_version, content_hash, enriched_at) VALUES ('ACME-7','Discount ignored at checkout',"
                     "'[\"Open the cart\", \"Apply the code\"]','checkout','data','[\"ios\"]',8,'haiku','v1','h',?)", (iso(),))
    qa_db.record_sync(path, "jira:QAT", 5, cursor="2026-11-30T12:00:00.000+0100")
    return path


def test_empty_retest_statuses_returns_a_clear_message_without_jira(deployed):
    result = retest_queue.queue(deployed, data=dict(profile.load(deployed), retest_statuses=[]))
    assert result["status"] == "no_statuses" and result["rows"] == [] and result["row_count"] == 0
    assert "no retest_statuses" in result["message"] and result["scope"]["statuses"] == []
    assert "no retest_statuses" in retest_queue.render(result)


def test_linked_and_unlinked_rows_with_basis_and_the_myself_cache(deployed, data, db):
    client, transport = fake_jira()
    first = retest_queue.queue(deployed, client, data=data, db=db)
    assert first["status"] == "ok" and first["account_source"] == "jira" and "sync" not in first
    assert [r["key"] for r in first["rows"]] == ["ACME-12", "ACME-7", "ACME-3"]  # newest update first, only the tester's
    assert first["row_count"] == 3 and first["as_of"] and first["stale"] is False
    assert first["scope"]["project"] == "QAT" and first["scope"]["statuses"] == [READY, "In QA"]
    linked, enriched, bare = (r["basis"] for r in first["rows"])
    assert linked["kind"] == "linked_run" and linked["links"][0] == {
        "run": "20261127T130236Z-ab12", "case": "L-1a2b3c", "platform": "android", "build": "1.4.0 (812)",
        "evidence": "runs/task-ACME-10/20261127T130236Z-ab12/screenshots/L-1a2b3c-android-total.png",
        "linked_at": "2026-11-27T15:00:00Z"}
    assert "L-1a2b3c on android" in linked["proposal"]
    assert enriched["kind"] == "enrichment" and enriched["steps"] == ["Open the cart", "Apply the code"]
    assert enriched["summary"] == "Discount ignored at checkout" and enriched["description_excerpt"].startswith("Steps:")
    assert bare["kind"] == "description" and bare["steps"] == [] and "ask the tester" in bare["proposal"]
    assert transport.count("/rest/api/3/myself") == 1
    assert all(method == "GET" for method, _ in transport.calls)  # nothing written to Jira

    second = retest_queue.queue(deployed, client, data=data, db=db)
    assert second["account_source"] == "cache" and [r["key"] for r in second["rows"]] == ["ACME-12", "ACME-7", "ACME-3"]
    assert transport.count("/rest/api/3/myself") == 1  # the cached account ID is used
    with contextlib.closing(sqlite3.connect(db)) as conn:
        cached = conn.execute("SELECT cursor FROM sync_state WHERE source = ?", (retest_queue.myself_source(data),)).fetchone()
        assert cached == (ACCOUNT,) and qa_db.as_of(conn) is not None
        assert conn.execute("SELECT COUNT(*) FROM sync_state WHERE source LIKE 'jira:%'").fetchone()[0] == 1
    text = retest_queue.render(second)
    assert "ACME-12 [Ready for QA, High]" in text and "evidence: runs/task-ACME-10" in text and "1. Open the cart" in text


def test_stale_data_is_synced_first_with_one_client(deployed, data, db):
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE sync_state SET synced_at = '2026-01-01T00:00:00Z' WHERE source = 'jira:QAT'")
    client, transport = fake_jira()
    result = retest_queue.queue(deployed, client, data=data, db=db)
    assert result["sync"] == "synced first: 0 new, 0 updated" and not result["stale"]
    assert transport.count("/rest/api/3/search/jql") == 1 and transport.count("/rest/api/3/myself") == 1
    again = retest_queue.queue(deployed, client, data=data, db=db)
    assert "sync" not in again and transport.count("/rest/api/3/search/jql") == 1


def test_failed_sync_is_reported_and_the_queue_still_runs(deployed, data, db):
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("DELETE FROM sync_state")
    client, _ = fake_jira(**{"POST /rest/api/3/search/jql": (400, {"errorMessages": ["bad JQL"]})})
    result = retest_queue.queue(deployed, client, data=data, db=db)
    assert result["sync"].startswith("incremental sync failed") and "bad JQL" in result["sync"]
    assert result["stale"] is True and "note" in result and len(result["rows"]) == 3
    skipped, transport = fake_jira()
    retest_queue.queue(deployed, skipped, data=data, db=db, sync=False)
    assert transport.count("/rest/api/3/search/jql") == 0


def test_no_sync_without_a_project_key_or_database(deployed, data, tmp_path):
    no_key = dict(data, tracker=dict(data["tracker"], project_key=""))
    assert retest_queue.sync_if_stale(deployed, no_key, tmp_path / "missing.sqlite") is None
    assert retest_queue.sync_if_stale(deployed, data, tmp_path / "missing.sqlite") is None


def test_more_rows_than_stats_max_rows_returns_only_the_count(deployed, data, db):
    client, _ = fake_jira()
    result = retest_queue.queue(deployed, client, data=dict(data, stats_max_rows=2), db=db)
    assert result["status"] == "too_many" and result["rows"] == [] and result["row_count"] == 3
    assert "more than stats_max_rows" in retest_queue.render(result)


def test_errors_missing_database_and_myself_without_account(deployed, data, db, tmp_path):
    with pytest.raises(HarnessError, match="does not exist yet"):
        retest_queue.queue(deployed, fake_jira()[0], data=data, db=tmp_path / "missing.sqlite")
    client, _ = fake_jira(**{"GET /rest/api/3/myself": (200, {"displayName": "Tester"})})
    with pytest.raises(HarnessError, match="no accountId"):
        retest_queue.queue(deployed, client, data=data, db=db)
    with pytest.raises(AssertionError, match="real Jira"):
        retest_queue.tester_account(db, data)  # no client given: the lazy client would build the real one
    lazy = retest_queue.LazyJira(data, client)
    assert retest_queue._lazy(data, lazy) is lazy and lazy() is client


def test_cli_prints_the_queue_or_the_error(deployed, capsys):
    project = deployed / "config/project.json"
    config = json.loads(project.read_text())
    assert retest_queue.main(["--json"], root=deployed) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "no_statuses"
    project.write_text(json.dumps(dict(config, retest_statuses=[READY])))
    assert retest_queue.main(["--no-sync"], root=deployed) == 2
    assert "does not exist yet" in capsys.readouterr().err
    qa_db.init(deployed)
    path = qa_db.db_path(deployed)
    add_issue(path, "ACME-12")
    qa_db.record_sync(path, retest_queue.myself_source(profile.load(deployed)), 0, cursor=ACCOUNT)
    assert retest_queue.main(["--no-sync"], root=deployed) == 0
    out = capsys.readouterr().out
    assert "retest_queue: 1 issues" in out and "(STALE)" in out and "ACME-12" in out


def test_a_finding_link_proposes_a_retest_from_the_finding(deployed, data, db):
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("INSERT INTO defect_links(jira_key, case_id, run_id, platform, build, linked_at, evidence_path) "
                     "VALUES ('ACME-3','F-1','20261207T120000Z-ab12','ios',NULL,'2026-12-07T12:00:00Z',"
                     "'screenshots/F-1-20261207T120000Z-ab12-ios-cart.png')")
    basis = retest_queue.with_basis(db, [{"key": "ACME-3"}])[0]["basis"]
    assert basis["kind"] == "finding" and "findings/F-1.json" in basis["proposal"]
    assert not basis["proposal"].startswith("retest F-1 on")
    assert retest_queue.with_basis(db, [{"key": "ACME-12"}])[0]["basis"]["kind"] == "linked_run"
