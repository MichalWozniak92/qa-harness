"""Jira data pipeline without network or model: ADF, sanitizer, REST client, sync, count, fetch, enrichment."""
import contextlib
import json
import sqlite3
import subprocess

import pytest

from conftest import REPO
from scripts import adf, claude_print, enrich, jira_api, jira_count, jira_fetch, jira_sync, keychain, qa_db, sanitize
from scripts.common import HarnessError, read_json


# --- ADF and sanitizer ------------------------------------------------------------------------------

def doc(*content):
    return {"type": "doc", "version": 1, "content": list(content)}


def para(*parts):
    return {"type": "paragraph", "content": list(parts)}


def text(value, *marks):
    node = {"type": "text", "text": value}
    if marks:
        node["marks"] = [m if isinstance(m, dict) else {"type": m} for m in marks]
    return node


def test_adf_to_markdown_covers_common_nodes():
    tree = doc(
        {"type": "heading", "attrs": {"level": 2}, "content": [text("Acceptance Criteria")]},
        {"type": "bulletList", "content": [
            {"type": "listItem", "content": [para(text("Total is "), text("10.00", "strong"))]},
            {"type": "listItem", "content": [para(text("link", {"type": "link", "attrs": {"href": "https://example.com"}}))]}]},
        {"type": "orderedList", "attrs": {"order": 1}, "content": [{"type": "listItem", "content": [para(text("Open the cart"))]}]},
        para(text("Hi "), {"type": "mention", "attrs": {"text": "@Ann Smith"}}, {"type": "hardBreak"}, text("x", "code"),
             text("y", "em"), text("z", "strike"), {"type": "emoji", "attrs": {"shortName": ":ok:"}},
             {"type": "status", "attrs": {"text": "DONE"}}, {"type": "date", "attrs": {"timestamp": "1764115200000"}},
             {"type": "inlineCard", "attrs": {"url": "https://example.com/card"}}),
        {"type": "codeBlock", "attrs": {"language": "json"}, "content": [text('{"a": 1}')]},
        {"type": "blockquote", "content": [para(text("quoted"))]},
        {"type": "rule"},
        {"type": "table", "content": [
            {"type": "tableRow", "content": [{"type": "tableHeader", "content": [para(text("Col | A"))]}]},
            {"type": "tableRow", "content": [{"type": "tableCell", "content": [para(text("v"))]}]}]},
        {"type": "panel", "attrs": {"panelType": "warning"}, "content": [para(text("careful"))]},
        {"type": "expand", "attrs": {"title": "More"}, "content": [para(text("hidden"))]},
        {"type": "mediaSingle", "content": [{"type": "media", "attrs": {"id": "abc", "alt": "shot.png"}}]},
        {"type": "taskList", "content": [{"type": "taskItem", "attrs": {"state": "DONE"}, "content": [text("done")]}]},
        {"type": "unknownBlock", "content": [para(text("inner"))]},
    )
    md = adf.to_markdown(tree)
    for expected in ("## Acceptance Criteria", "- Total is **10.00**", "[link](https://example.com)", "1. Open the cart",
                     "@Ann Smith", "`x`", "*y*", "~~z~~", ":ok:", "[DONE]", "2025-11-26", "<https://example.com/card>",
                     "```json", "> quoted", "---", "| Col \\| A |", "| --- |", "**WARNING:** careful", "**More**",
                     "[attachment: shot.png]", "- [x] done", "inner"):
        assert expected in md, expected
    assert "@user" in adf.to_markdown(tree, mentions="mask") and "Ann" not in adf.to_markdown(tree, mentions="mask")
    assert adf.to_markdown(None) == "" and adf.to_markdown(" plain ") == "plain" and adf.plain_length(tree) == len(md)


def test_sanitizer_redacts_secrets_always_and_personal_data_by_rule():
    raw = ("token=abc123secret password: \"hunter22\" Authorization: Bearer abcdefghijklmnopqrstuvwxyz123 "
           "https://user:pass@example.com/x?api_key=zzz&x=1 eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N "
           "card 4111 1111 1111 1111 not-a-card 1234 5678 9012 3456 tstmt_abcdefghijklmn mail ann@client.com keep a@example.com "
           "call +48 600 700 800 on 2026-11-26 iban PL61 1090 1014 0000 0712 1981 2874 order ORD-77")
    report = sanitize.Report()
    out = sanitize.sanitize(raw, {"keep_email_domains": ["example.com"], "extra_patterns": [{"name": "order", "pattern": r"ORD-\d+"},
                                                                                                {"name": "bad", "pattern": "("}]}, report)
    for secret in ("abc123secret", "hunter22", "abcdefghijklmnopqrstuvwxyz123", "user:pass", "zzz", "eyJhbGci", "4111 1111",
                   "tstmt_abcdefghijklmn", "ann@client.com", "600 700 800", "PL61", "ORD-77"):
        assert secret not in out, secret
    assert "a@example.com" in out and "2026-11-26" in out and "1234 5678 9012 3456" in out
    assert report.total >= 10 and report.counts["email"] == 1 and report.counts["order"] == 1
    kept = sanitize.sanitize("ann@client.com +48 600 700 800", {"redact_emails": False, "redact_phones": False})
    assert kept == "ann@client.com +48 600 700 800"
    assert sanitize.sanitize(None) == "" and sanitize.rules_from_profile({"data_rules": {"redact_emails": False}}) == {"redact_emails": False}


# --- REST client ------------------------------------------------------------------------------------

class FakeJira:
    """Transport double: routes (method, path) to canned answers and records calls."""

    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def __call__(self, method, url, headers, body, timeout):
        assert "Authorization" in headers
        if "/ex/jira/" in url:
            path = url.split("/ex/jira/cloud-1")[-1].split("?")[0]
        elif ".atlassian.net/" in url and "tenant_info" not in url:
            path = "site:" + url.split(".atlassian.net")[-1].split("?")[0]
        else:
            path = url
        payload = json.loads(body) if body else None
        self.calls.append((method, path, payload, url))
        if path.endswith("/versions") and (method, path) not in self.routes:
            self.routes[(method, path)] = []  # project versions (escaped_defects, build step 6): none unless a test gives some
        answer = self.routes.get((method, path), (401, {})) if path.startswith("site:") else self.routes[(method, path)]
        answer = answer(payload, url) if callable(answer) else answer
        status, data = answer if isinstance(answer, tuple) else (200, answer)
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        return jira_api.Response(status, raw, {"Retry-After": "0"})


def client_with(routes, **kwargs):
    return jira_api.JiraClient("example.atlassian.net", "qa@example.com", "token", cloud_id="cloud-1",
                               transport=FakeJira(routes), sleep=lambda s: None, **kwargs)


def test_client_pages_retries_and_refuses_writes():
    pages = {None: {"issues": [{"key": "QAT-1"}], "nextPageToken": "p2", "isLast": False}, "p2": {"issues": [{"key": "QAT-2"}], "isLast": True}}
    attempts = []

    def search(payload, url):
        attempts.append(payload.get("nextPageToken"))
        if len(attempts) == 1:
            return 503, {}
        return pages[payload.get("nextPageToken")]
    client = client_with({("POST", "/rest/api/3/search/jql"): search, ("GET", "/rest/api/3/field"): [{"id": "customfield_1", "name": "Sprint",
                          "schema": {"custom": jira_sync.SPRINT_SCHEMA}}],
                          ("POST", "/rest/api/3/search/approximate-count"): {"count": 7},
                          ("GET", "/rest/api/3/issue/QAT-1/comment"): lambda p, url: {"comments": [{"id": "1"}] if "startAt=0" in url else [], "total": 1},
                          ("POST", "/rest/api/3/changelog/bulkfetch"): lambda p, url: {"issueChangeLogs": [{"id": 1}]} if not p.get("nextPageToken") and not attempts.append("c") and attempts.count("c") == 1 else {"issueChangeLogs": []},
                          ("GET", "/rest/api/3/attachment/content/9"): b"PNG",
                          ("GET", "/rest/api/3/myself"): (401, {}),
                          ("GET", "/rest/api/3/issue/BAD-1"): (404, {"errorMessages": ["Issue does not exist"], "errors": {"f": "x"}})})
    assert [i["key"] for i in client.search("project = QAT", ["summary"])] == ["QAT-1", "QAT-2"]
    assert client.approximate_count("project = QAT") == 7 and client.comments("QAT-1") == [{"id": "1"}]
    assert client.changelog(["QAT-1"], ["description"]) == [{"id": 1}]
    assert jira_api.field_id(client.fields(), schema_custom=jira_sync.SPRINT_SCHEMA) == "customfield_1"
    assert jira_api.field_id(client.fields(), name="sprint") == "customfield_1" and jira_api.field_id([], name="x") is None
    assert client.attachment("9") == b"PNG" and client.requests >= 7 and client.bytes_received > 0
    with pytest.raises(HarnessError, match="401 on the API gateway and on the site URL"):
        client.call("GET", "/rest/api/3/myself")
    assert client.use_site is False
    classic = client_with({("GET", "/rest/api/3/myself"): (401, {}), ("GET", "site:/rest/api/3/myself"): {"accountId": "a"}})
    assert classic.call("GET", "/rest/api/3/myself") == {"accountId": "a"} and classic.use_site is True
    with pytest.raises(HarnessError, match="Issue does not exist; f: x"):
        client.issue("BAD-1", ["summary"])
    with pytest.raises(HarnessError, match="never write"):
        client.call("POST", "/rest/api/3/issue", body={})
    with pytest.raises(HarnessError, match="never write"):
        client.call("PUT", "/rest/api/3/issue/QAT-1")


def test_cloud_id_discovery_and_profile_credentials(monkeypatch):
    seen = []

    def transport(method, url, headers, body, timeout):
        seen.append(url)
        return jira_api.Response(200, b'{"cloudId": "cid-9"}', {}) if "tenant_info" in url else jira_api.Response(500, b"", {})
    client = jira_api.JiraClient("https://site.atlassian.net/", "a", "b", transport=transport)
    assert client.cloud_id == "cid-9" and client.base.endswith("/ex/jira/cid-9") and seen[0] == "https://site.atlassian.net/_edge/tenant_info"
    bad = lambda *a: jira_api.Response(404, b"", {})
    with pytest.raises(HarnessError, match="cloud ID"):
        jira_api.JiraClient("site.atlassian.net", "a", "b", transport=bad)

    def runner(args, **kwargs):
        if "-w" in args:
            return subprocess.CompletedProcess(args, 0, "secret-token\n", "")
        return subprocess.CompletedProcess(args, 0, 'keychain: "x"\n    "acct"<blob>="qa@example.com"\n', "")
    data = {"project_slug": "shop", "tracker": {"site": "shop.atlassian.net", "cloud_id": "cid-1"}}
    client = jira_api.from_profile(data, runner=runner, transport=transport)
    assert client.cloud_id == "cid-1"
    with pytest.raises(HarnessError, match="tracker.site"):
        jira_api.from_profile({"project_slug": "shop", "tracker": {}})
    hex_runner = lambda args, **k: subprocess.CompletedProcess(args, 0, '"acct"<blob>=0x51C3A3  "Q\\303\\243"\n', "")
    assert keychain.read_account({"project_slug": "shop"}, "jira", runner=hex_runner) == "Qã"
    missing = lambda args, **k: subprocess.CompletedProcess(args, 44, "", "not found")
    with pytest.raises(HarnessError, match="missing"):
        keychain.read_account({"project_slug": "shop"}, "jira", runner=missing)
    def slow(args, **k):
        raise subprocess.TimeoutExpired(args, 20)
    with pytest.raises(HarnessError, match="Always Allow"):
        keychain.read_secret({"project_slug": "shop"}, "jira", runner=slow)
    empty = lambda args, **k: subprocess.CompletedProcess(args, 0, "keychain: x\n", "")
    with pytest.raises(HarnessError, match="no account"):
        keychain.read_account({"project_slug": "shop"}, "jira", runner=empty)


def test_urllib_transport_maps_errors(monkeypatch):
    import urllib.error

    def raise_http(*a, **k):
        raise urllib.error.HTTPError("https://x", 403, "no", {}, None)
    class Opener:  # the client opens URLs without the system proxy (build step 4)
        def __init__(self, fn):
            self.open = fn
    monkeypatch.setattr(jira_api, "direct_opener", lambda: Opener(raise_http))
    assert jira_api.urllib_transport("GET", "https://x", {}, None, 1).status == 403

    def raise_url(*a, **k):
        raise urllib.error.URLError("offline")
    monkeypatch.setattr(jira_api, "direct_opener", lambda: Opener(raise_url))
    with pytest.raises(HarnessError, match="not reachable"):
        jira_api.urllib_transport("GET", "https://x", {}, None, 1)

    class Handle:
        status = 200
        headers = {"a": "b"}

        def read(self):
            return b"{}"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    monkeypatch.setattr(jira_api, "direct_opener", lambda: Opener(lambda *a, **k: Handle()))
    response = jira_api.urllib_transport("GET", "https://x", {}, None, 1)
    assert response.status == 200 and response.json() == {} and jira_api.Response(200, b"", {}).json() is None


# --- sync and counts ----------------------------------------------------------------------------------

def issue(key, updated, summary="Checkout total wrong", kind="Bug", status="To Do", category="To Do", description=None,
          created="2026-11-01T10:00:00.000+0100"):
    return {"key": key, "fields": {
        "issuetype": {"name": kind}, "status": {"name": status, "statusCategory": {"name": category}},
        "priority": {"name": "High"}, "reporter": {"accountId": "r1"}, "assignee": None,
        "components": [{"name": "Checkout"}], "labels": ["ios"], "fixVersions": [{"name": "1.2"}], "parent": {"key": "QAT-100"},
        "created": created, "updated": updated, "resolutiondate": None, "summary": summary,
        "description": description or doc(para(text("Steps: open the cart. Mail ann@client.com"))), "environment": "iOS 27",
        "comment": {"comments": [], "total": 3}, "customfield_9": [{"name": "Sprint 4", "state": "active"}],
        "issuelinks": [{"type": {"name": "Blocks", "outward": "blocks"}, "outwardIssue": {"key": "QAT-2"}},
                       {"type": {"name": "Blocks", "inward": "is blocked by"}, "inwardIssue": {"key": "QAT-3"}}]}}


@pytest.fixture
def profile_data():
    return {"project_slug": "shop", "ai_policy": {"confirmed": True, "ticket_text": "sanitized_only", "documents": "allowed",
            "screenshots": "denied", "recordings": "allowed"}, "tracker": {"project_key": "QAT", "jql_scope": "type != Epic"},
            "jira_sync_window_months": 24, "db_max_staleness_hours": 4, "enrich_issue_types": ["Bug"], "enrich_batch_size": 2,
            "enrich_backfill_limit": 10, "enrich_budget_usd": None, "data_rules": {},
            "ac_location": {"type": "description_section", "value": "Acceptance Criteria"}}


def sync_client(issues):
    return client_with({("GET", "/rest/api/3/field"): [{"id": "customfield_9", "name": "Sprint", "schema": {"custom": jira_sync.SPRINT_SCHEMA}}],
                        ("POST", "/rest/api/3/search/jql"): {"issues": issues, "isLast": True}})


def test_sync_full_then_incremental_with_window_prune(tmp_path, template, profile_data):
    db = tmp_path / "qa.sqlite"
    recent = "2026-11-25T10:00:00.000+0100"
    first = jira_sync.sync(template, profile_data, client=sync_client([issue("QAT-1", recent), issue("QAT-5", recent, kind="Story")]), db=db)
    assert first["mode"] == "full" and first["inserted"] == 2 and first["model_tokens"] == 0 and "updated >= -731d" in first["jql"]
    assert "project = QAT AND (type != Epic)" in first["jql"]
    with contextlib.closing(sqlite3.connect(db)) as conn:
        row = conn.execute("SELECT sprint, comment_count, description_md, components, status_category FROM jira_issues WHERE key='QAT-1'").fetchone()
        links = conn.execute("SELECT linked_key, link_type FROM jira_links WHERE key='QAT-1' ORDER BY linked_key").fetchall()
        conn.execute("INSERT INTO jira_issues(key, issue_type, status, created_at, updated_at, title, content_hash) "
                     "VALUES ('QAT-OLD', 'Bug', 'Done', '2020-01-01T00:00:00.000+0000', '2020-01-01T00:00:00.000+0000', 'old', 'h')")
        conn.commit()
    assert row[0] == "Sprint 4" and row[1] == 3 and "[REDACTED:email]" in row[2] and json.loads(row[3]) == ["Checkout"] and row[4] == "To Do"
    assert links == [("QAT-2", "blocks"), ("QAT-3", "is blocked by")]
    second = jira_sync.sync(template, profile_data, client=sync_client([issue("QAT-1", recent), issue("QAT-1", "2026-11-26T09:00:00.000+0100", summary="Checkout total wrong after coupon")]), db=db)
    assert second["mode"] == "incremental" and "updated >= -" in second["jql"] and second["jql"].endswith("m ORDER BY updated ASC")
    assert second["unchanged"] == 1 and second["updated"] == 1 and second["removed_outside_window"] == 1
    with pytest.raises(HarnessError, match="AI and data policy"):
        jira_sync.sync(template, dict(profile_data, ai_policy={"confirmed": False}), db=db)
    with pytest.raises(HarnessError, match="project_key"):
        jira_sync.project_jql({"tracker": {}})
    assert jira_sync._sprint(None) is None and jira_sync._sprint(["Sprint 1"]) == "Sprint 1" and jira_sync._name("x") == "x"
    result = qa_db.stats(template, profile_data, "bugs_by_area", path=db)
    assert result["rows"] == [["unenriched", "High", 1]] and result["stale"] is False


ANONYMOUS = (401, b"Client must be authenticated to access this resource.")  # plain text, as Jira answers it
SCOPE = (401, {"code": 401, "message": "Unauthorized; scope does not match"})  # the API gateway's answer


def test_identity_tells_anonymous_from_a_missing_scope():
    """0.7.5: a token with a hidden byte made Jira answer searches as anonymous (200, 0 issues); only /myself showed 401."""
    myself, site = ("GET", "/rest/api/3/myself"), ("GET", "site:/rest/api/3/myself")
    assert client_with({myself: {"accountId": "a"}}).identity() == "user"
    classic = client_with({myself: ANONYMOUS, site: {"accountId": "a"}})
    assert classic.identity() == "user" and classic.use_site is True  # a classic token works on the site URL only
    anonymous = client_with({myself: ANONYMOUS, site: ANONYMOUS})
    assert anonymous.identity() == "anonymous" and anonymous.use_site is False
    assert client_with({myself: (401, {})}).identity() == "anonymous"  # the site answers 401 too
    scoped = client_with({myself: SCOPE, site: ANONYMOUS})  # a scoped token never works on the site URL
    assert scoped.identity() == "scope_missing" and scoped.use_site is False
    assert client_with({myself: (403, {"errorMessages": ["forbidden"]})}).identity() == "scope_missing"
    with pytest.raises(HarnessError, match="HTTP 404"):
        client_with({myself: (404, {})}).identity()


@pytest.mark.parametrize("routes, status, detail", [
    ({("GET", "/rest/api/3/myself"): ANONYMOUS}, "failed", "treats the token as anonymous"),
    ({("GET", "/rest/api/3/myself"): {"accountId": "a"}, ("POST", "/rest/api/3/search/approximate-count"): {"count": 0}},
     "failed", "0 issues visible: anonymous token or no browse permission"),
    ({("GET", "/rest/api/3/myself"): SCOPE, ("POST", "/rest/api/3/search/approximate-count"): {"count": 12}},
     "ok", "about 12 issues in the project scope; identity not checked: the token lacks read:jira-user"),
    ({("GET", "/rest/api/3/myself"): {"accountId": "a"}, ("POST", "/rest/api/3/search/approximate-count"): {"count": 7}},
     "ok", "count call answered: about 7 issues in the project scope; account authenticated"),
])
def test_preflight_jira_checks_the_identity_before_the_count(monkeypatch, profile_data, routes, status, detail):
    from scripts import preflight
    client = client_with(routes)
    monkeypatch.setattr(jira_api, "from_profile", lambda data: client)
    result = preflight.check_jira(profile_data)
    assert result[0] == status and detail in result[1] and "project visible" not in result[1]
    if status == "failed":
        assert len(result) == 3 and ("myself" in result[2] or "browse" in result[2].lower())
    called = [c[1] for c in client.transport.calls]
    assert called[0] == "/rest/api/3/myself"  # identity first
    assert ("/rest/api/3/search/approximate-count" in called) is (detail != "treats the token as anonymous")


def test_preflight_records_the_unblock_a_check_names(deployed):
    from scripts import preflight
    checks = {"jira": (lambda d: ("failed", "anonymous", "re-add the token"), "core")}
    entry = preflight.run(deployed, only=["jira"], checks=checks)["services"]["jira"]
    assert entry["status"] == "failed" and entry["unblock"] == "re-add the token"
    checks = {"jira": (lambda d: ("ok", "fine"), "core")}
    assert preflight.run(deployed, only=["jira"], checks=checks)["services"]["jira"]["unblock"] == preflight.UNBLOCK["jira"]


def test_full_sync_that_sees_no_issue_warns(tmp_path, template, profile_data, monkeypatch, capsys):
    db = tmp_path / "qa.sqlite"
    empty = jira_sync.sync(template, profile_data, client=sync_client([]), db=db)
    assert empty["mode"] == "full" and "0 issues" in empty["warning"] and "anonymous token" in empty["warning"]
    recent = "2026-11-25T10:00:00.000+0100"
    first = jira_sync.sync(template, profile_data, client=sync_client([issue("QAT-1", recent)]), db=db, full=True)
    assert first["inserted"] == 1 and "warning" not in first
    assert "warning" not in jira_sync.sync(template, profile_data, client=sync_client([]), db=db)  # incremental: quiet is fine
    monkeypatch.setattr(jira_sync, "sync", lambda root, full=False: {"mode": "full", "warning": "a full sync saw 0 issues"})
    assert jira_sync.main(["--full"]) == 0 and "Warning: a full sync saw 0 issues" in capsys.readouterr().err
    import qa
    monkeypatch.setattr(qa, "ROOT", template)
    assert qa.main(["sync", "--full"]) == 0 and "Warning: a full sync saw 0 issues" in capsys.readouterr().err


def test_sync_stores_project_versions_for_escaped_defects(tmp_path, template, profile_data):
    db = tmp_path / "qa.sqlite"
    client = sync_client([issue("QAT-1", "2026-11-25T10:00:00.000+0100", created="2026-11-22T10:00:00.000+0100")])
    client.transport.routes[("GET", "/rest/api/3/project/QAT/versions")] = [
        {"name": "1.0.2", "releaseDate": "2026-11-20", "released": True}, {"name": "1.1.0", "released": False}]
    assert jira_sync.sync(template, profile_data, client=client, db=db)["versions"] == 2
    with contextlib.closing(sqlite3.connect(db)) as conn:
        rows = conn.execute("SELECT name, release_date, released FROM jira_versions ORDER BY name").fetchall()
    assert rows == [("1.0.2", "2026-11-20", 1), ("1.1.0", None, 0)]
    result = qa_db.stats(template, profile_data, "escaped_defects", params={"release": "1.0.2"}, path=db)
    assert result["columns"][:3] == ["area", "escaped_defects", "since"] and result["rows"][0][1] == 1
    assert result["rows"][0][2] == "2026-11-20"
    assert qa_db.stats(template, profile_data, "escaped_defects", path=db)["row_count"] == 0  # no release, no date


def test_sync_main_and_count(monkeypatch, capsys, profile_data):
    monkeypatch.setattr(jira_sync, "sync", lambda root, full=False: {"mode": "full" if full else "incremental"})
    assert jira_sync.main(["--full"]) == 0 and '"full"' in capsys.readouterr().out
    monkeypatch.setattr(jira_sync, "sync", lambda root, full=False: (_ for _ in ()).throw(HarnessError("no token")))
    assert jira_sync.main([]) == 2 and "no token" in capsys.readouterr().err

    counter = client_with({("POST", "/rest/api/3/search/approximate-count"): lambda p, url: {"count": len(p["jql"])}})
    result = jira_count.count("status = Open ORDER BY created", profile_data, counter)
    assert result["approximate"] and result["jql"] == "project = QAT AND (type != Epic) AND (status = Open)"
    assert jira_count.bounded("project = QAT AND x = 1", profile_data) == "project = QAT AND x = 1"
    assert jira_count.bounded("", profile_data) == "project = QAT AND (type != Epic)"
    monkeypatch.setattr(jira_count, "count", lambda jql: {"count": 3, "jql": jql})
    assert jira_count.main(["status = Open"]) == 0 and '"count": 3' in capsys.readouterr().out
    monkeypatch.setattr(jira_count, "count", lambda jql: (_ for _ in ()).throw(HarnessError("bad")))
    assert jira_count.main([]) == 2


# --- fetch --------------------------------------------------------------------------------------------

def fetch_routes():
    body = doc({"type": "heading", "attrs": {"level": 2}, "content": [text("Context")]}, para(text("Users pay at checkout.")),
               {"type": "heading", "attrs": {"level": 2}, "content": [text("Acceptance Criteria")]},
               {"type": "bulletList", "content": [{"type": "listItem", "content": [para(text("Total shows 10.00 EUR"))]}]},
               {"type": "heading", "attrs": {"level": 2}, "content": [text("Notes")]}, para(text("token=abcdef123")))
    main = issue("QAT-7", "2026-11-20T10:00:00.000+0100", description=body, kind="Story")
    main["fields"]["attachment"] = [
        {"id": "9", "filename": "spec v1.pdf", "mimeType": "application/pdf", "size": 10, "created": "2026-11-02T10:00:00.000+0100"},
        {"id": "10", "filename": "shot.png", "mimeType": "image/png", "size": 10, "created": "2026-11-02T10:00:00.000+0100"},
        {"id": "11", "filename": "huge.mp4", "mimeType": "video/mp4", "size": 10 ** 9, "created": "2026-11-02T10:00:00.000+0100"},
        {"id": "12", "filename": "late.txt", "mimeType": "text/plain", "size": 1, "created": "2026-11-19T10:00:00.000+0100"}]
    main["fields"]["subtasks"] = [{"key": "QAT-8"}]
    linked = {"fields": {"summary": "Linked", "status": {"name": "Done"}, "description": doc(para(text("linked text")))}}
    late = {"fields": {"summary": "Late defect found in testing", "status": {"name": "Done"}, "created": "2026-11-20T10:00:00.000+0100",
                       "description": doc(para(text("found after the snapshot")))}}
    comments = [{"author": {"displayName": "Ann PO"}, "created": "2026-11-03T10:00:00.000+0100", "body": doc(para(text("Old note")))},
                {"author": {"displayName": "Ann PO"}, "created": "2026-11-12T10:00:00.000+0100", "body": doc(para(text("Decision: 12.00 EUR")))}]
    changelog = [{"issueId": "1", "changeHistories": [
        {"author": {"displayName": "Bob BA"}, "created": 1794200000000,
         "items": [{"fieldId": "description", "fromString": "Old description text", "toString": "New description text, longer"}]}]}]
    return {("GET", "/rest/api/3/field"): [], ("GET", "/rest/api/3/issue/QAT-7"): main,
            ("GET", "/rest/api/3/issue/QAT-7/comment"): lambda p, url: {"comments": comments if "startAt=0" in url else [], "total": 2},
            ("POST", "/rest/api/3/changelog/bulkfetch"): {"issueChangeLogs": changelog},
            ("GET", "/rest/api/3/issue/QAT-2"): linked, ("GET", "/rest/api/3/issue/QAT-3"): late,
            ("GET", "/rest/api/3/issue/QAT-100"): linked, ("GET", "/rest/api/3/issue/QAT-8"): linked,
            ("GET", "/rest/api/3/attachment/content/9"): b"%PDF", ("GET", "/rest/api/3/attachment/content/12"): b"late"}


def test_fetch_writes_raw_and_filtered_ticket(tmp_path, profile_data):
    summary = jira_fetch.fetch(tmp_path, "QAT-7", profile_data, client=client_with(fetch_routes()), max_attachment_mb=1)
    ticket = (tmp_path / "source/ticket.md").read_text()
    assert summary["ac_found"] and summary["comments"] == 2 and summary["attachments_saved"] == 2 and summary["linked"] == 4
    assert "Total shows 10.00 EUR" in ticket.split("## Acceptance criteria")[1] and "## Notes" not in ticket.split("## Acceptance criteria\n")[1].split("## Acceptance criteria change history")[0]
    assert "[REDACTED:key_value_secret]" in ticket and "abcdef123" not in ticket
    assert "### C2: Ann PO" in ticket and "(after last AC change)" in ticket and "Bob BA" in ticket and "-> 28 characters" in ticket
    assert "shot.png: not saved (client policy: screenshots denied)" in ticket and "huge.mp4: not saved (larger than 1 MB)" in ticket
    assert (tmp_path / "source/raw/issue.json").is_file() and summary["raw_json_bytes"] > summary["ticket_md_bytes"] / 10
    assert "parent QAT-100" in ticket and "subtask QAT-8" in ticket
    snapshot = jira_fetch.fetch(tmp_path / "golden", "QAT-7", profile_data, client=client_with(fetch_routes()),
                                out_dir=tmp_path / "golden/source", as_of="2026-11-05", attachments=False)
    old = (tmp_path / "golden/source/ticket.md").read_text()
    assert snapshot["comments"] == 1 and "Decision: 12.00 EUR" not in old and "Snapshot as of 2026-11-05" in old
    assert "Old description text" in old and "reconstructed" in old and "late.txt" not in old and "attachments not requested" in old
    # Step 2: the snapshot listed defects linked after the as_of date, which are the golden ticket's answers.
    assert "Late defect found in testing" in ticket and "Late defect" not in old and "found after the snapshot" not in old
    assert "- Status:" in ticket and "- Status:" not in old and "- Resolved:" not in old and "[Done]" not in old
    assert "1 linked issue created after the snapshot date left out" in old
    with pytest.raises(HarnessError, match="AI and data policy"):
        jira_fetch.fetch(tmp_path, "QAT-7", dict(profile_data, ai_policy={}), client=client_with(fetch_routes()))
    # Golden tickets: one folder per key (step 2: a run folder kept only the last ticket.md).
    for key in ("QAT-7", "QAT-7"):
        jira_fetch.fetch_golden(tmp_path / "root", key, profile_data, "2026-11-05", client=client_with(fetch_routes()),
                                attachments=False)
    assert "Snapshot as of 2026-11-05" in (tmp_path / "root/evals/golden/QAT-7/source/ticket.md").read_text()
    # A new snapshot replaces source/ entirely: files of a later date must not survive an earlier --as-of (step 2).
    stale = tmp_path / "root/evals/golden/QAT-7/source/attachments/later-screenshot.png"
    stale.write_bytes(b"x")
    (tmp_path / "root/evals/golden/QAT-7/expected.json").write_text("{}")
    jira_fetch.fetch_golden(tmp_path / "root", "QAT-7", profile_data, "2026-11-04", client=client_with(fetch_routes()),
                            attachments=False)
    assert not stale.exists() and (tmp_path / "root/evals/golden/QAT-7/expected.json").read_text() == "{}"
    assert (tmp_path / "root/evals/golden/QAT-7/source/raw/issue.json").is_file()
    with pytest.raises(HarnessError, match="YYYY-MM-DD"):
        jira_fetch.fetch_golden(tmp_path / "root", "QAT-7", profile_data, "2026-11-05T10:00", client=client_with(fetch_routes()))


def test_wiki_markup_from_history_becomes_markdown_with_its_ac():
    """Step 2: a description reconstructed from the change history is Jira wiki markup; `# item` is a numbered list
    item there, not a heading, so the AC section was not found."""
    wiki = ("h2. Story\n*As a* customer\n----\n*Acceptance criteria:*\n\n_Hearts_\n\n# *Given* a product, *when* I tap, "
            "*then* it fills.\n## nested {{code}} step\n# Second criterion with [design|https://example.com/x]\n\n"
            "*Definition of Ready:*\n\n* Story Acceptance Criteria are present\n** nested bullet")
    md = jira_fetch.wiki_to_markdown(wiki)
    assert md.splitlines()[0] == "## Story" and "**As a** customer" in md and "\n---\n" in md
    assert "1. **Given** a product, **when** I tap, **then** it fills." in md and "   1. nested `code` step" in md
    assert "2. Second criterion with [design](https://example.com/x)" in md
    assert "- Story Acceptance Criteria are present" in md and "  - nested bullet" in md
    # Numbering runs on across italic group titles (the team cites "AC 10" in a grouped list) and restarts at the next
    # bold title, heading or rule.
    grouped = jira_fetch.wiki_to_markdown("*Acceptance criteria:*\n_Hearts_\n# a\n# b\n_Page_\n# c\n----\n*Testing:*\n# t")
    assert [l for l in grouped.splitlines() if l[:1].isdigit()] == ["1. a", "2. b", "3. c", "1. t"]
    ac = jira_fetch.extract_ac(md, "Acceptance Criteria")
    assert ac.startswith("_Hearts_") and "Second criterion" in ac and "Definition of Ready" not in ac
    assert jira_fetch.wiki_to_markdown("2 * 3 = 6 and a*b") == "2 * 3 = 6 and a*b"


def test_extract_ac_variants():
    assert jira_fetch.extract_ac("**Acceptance Criteria**\n- a\n- b\n**Notes**\n- c", "Acceptance Criteria") == "- a\n- b"
    assert jira_fetch.extract_ac("Acceptance criteria:\nGiven x\n", "Acceptance Criteria") == "Given x"
    assert jira_fetch.extract_ac("# Other\ntext", "Acceptance Criteria") is None
    assert jira_fetch.extract_ac("## Acceptance Criteria\n### Sub\nkept\n## Next\n", "Acceptance Criteria") == "### Sub\nkept"
    data = {"customfield_5": doc(para(text("AC in a field"))), "customfield_6": ["one", doc(para(text("two")))]}
    assert jira_fetch._ac_value(data, {"type": "custom_field", "value": "customfield_5"}, "", {})[0] == "AC in a field"
    assert jira_fetch._ac_value(data, {"type": "custom_field", "value": "customfield_6"}, "", {})[0] == "- one\n- two"
    assert jira_fetch._ac_value({}, {"type": "custom_field", "value": "customfield_7"}, "", {})[0] is None


# --- enrichment ---------------------------------------------------------------------------------------

def fake_print(records_for, cost=0.002, fail_keys=()):
    calls = []

    def runner(cmd, input=None, **kwargs):
        calls.append((cmd, json.loads(input), kwargs))
        batch = json.loads(input)["issues"]
        if any(i["key"] in fail_keys for i in batch):
            out = {"is_error": True, "subtype": "error_max_budget_usd", "total_cost_usd": cost}
        else:
            out = {"is_error": False, "subtype": "success", "total_cost_usd": cost, "structured_output": {"records": records_for(batch)},
                   "modelUsage": {"claude-haiku-5-5": {}}, "usage": {"input_tokens": 100, "output_tokens": 20}, "duration_ms": 5}
        return subprocess.CompletedProcess(cmd, 0, json.dumps(out), "")
    runner.calls = calls
    return runner


def good_records(batch):
    out = []
    for item in batch:
        out.append({"key": item["key"], "summary": "Total wrong after coupon", "repro_steps": ["Open the cart"] if item["description"] else [],
                    "area": "checkout", "symptom": "data", "platforms": ["ios"], "confidence": 7})
    return out


@pytest.fixture
def enrich_root(template, profile_data, tmp_path):
    (template / "config/areas.json").write_text(json.dumps({"schema_version": 1, "areas": {"checkout": {"description": "Cart and payment"}}}))
    db = template / ".local/db/qa.sqlite"
    recent = "2026-11-25T10:00:00.000+0100"
    issues = [issue(f"QAT-{n}", recent, created=f"2026-11-{10 + n}T10:00:00.000+0100") for n in range(1, 6)]
    issues.append(issue("QAT-9", recent, description=doc(para(text("short")))))
    jira_sync.sync(template, profile_data, client=sync_client(issues), db=db)
    return template, db


def test_enrich_pilot_validates_and_proposes_budget(enrich_root, profile_data):
    root, db = enrich_root

    def mixed(batch):
        records = good_records(batch)
        records[0] = dict(records[0], area="payments")              # not in the dictionary
        if len(records) > 1:
            records[1] = dict(records[1], summary="word " * 30)     # too long
        return records + [dict(records[-1], key="QAT-404")]          # not in the batch
    runner = fake_print(mixed)
    report = enrich.run(root, profile_data, backfill=True, runner=runner, db=db)
    assert report["pilot"] and report["calls"] == 2 and report["batches_planned"] == 2 and report["candidates"] == 6
    assert report["stored"] == 0 and len(report["rejected"]) == 6 and report["proposed_enrich_budget_usd"] == 0.05
    cmd = runner.calls[0][0]
    for flag in ("--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence", "--json-schema", "--tools"):
        assert flag in cmd
    assert cmd[cmd.index("--tools") + 1] == "" and cmd[cmd.index("--model") + 1] == "haiku"
    assert set(runner.calls[0][1]["issues"][0]) == {"key", "title", "description", "environment", "components"}
    assert runner.calls[0][2]["cwd"] != str(root) and runner.calls[0][2]["env"]["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
    log = (root / "docs/token-log.md").read_text()
    assert "enrich (pilot)" in log and "claude-haiku-5-5" in log
    assert enrich.run(root, profile_data, runner=fake_print(good_records), db=db, dry_run=True)["input_chars"] > 0


def test_enrich_budgeted_run_is_idempotent_and_stops_at_budget(enrich_root, profile_data):
    root, db = enrich_root
    data = dict(profile_data, enrich_budget_usd=0.003)
    first = enrich.run(root, data, backfill=True, runner=fake_print(good_records), db=db)
    assert first["stopped"] == "enrich_budget_usd reached" and first["stored"] == 4 and not first["pilot"]
    data["enrich_budget_usd"] = 1.0
    second = enrich.run(root, data, backfill=True, runner=fake_print(good_records), db=db)
    assert second["stored"] == 1 and [r["key"] for r in second["rejected"]] == ["QAT-9"]  # steps without a description
    idle = fake_print(good_records)
    third = enrich.run(root, data, runner=idle, db=db)
    assert third["candidates"] == 1 and idle.calls[0][1]["issues"][0]["key"] == "QAT-9"
    with contextlib.closing(sqlite3.connect(db)) as conn:
        conn.execute("INSERT OR REPLACE INTO enrichment(key, summary, area, symptom, confidence, model, prompt_version, content_hash, enriched_at) "
                     "SELECT key, 's', 'checkout', 'ui', 5, 'm', 'v', content_hash, 'now' FROM jira_issues WHERE key = 'QAT-9'")
        conn.commit()
    nothing = fake_print(good_records)
    assert enrich.run(root, data, runner=nothing, db=db)["candidates"] == 0 and nothing.calls == []
    result = qa_db.stats(root, data, "bugs_by_area", path=db)
    assert result["rows"] == [["checkout", "High", 6]]
    sheet = enrich.sample(root, 3, seed=1, db=db)
    assert sheet.is_file() and sheet.read_text().count("## QAT-") == 3 and ".local/review" in str(sheet)


def test_enrich_failures_and_guards(enrich_root, profile_data, tmp_path):
    root, db = enrich_root
    report = enrich.run(root, dict(profile_data, enrich_budget_usd=1.0), runner=fake_print(good_records, fail_keys=("QAT-9",)), db=db, backfill=True)
    assert report["stopped"] == "per-call budget cap reached"
    with pytest.raises(HarnessError, match="ticket_text"):
        enrich.run(root, dict(profile_data, ai_policy={"confirmed": True, "ticket_text": "denied"}), db=db)
    with pytest.raises(HarnessError, match="qa.py sync"):
        enrich.run(root, profile_data, db=tmp_path / "missing.sqlite")
    (root / "config/areas.json").unlink()
    with pytest.raises(HarnessError, match="areas.json"):
        enrich.run(root, profile_data, db=db)
    assert enrich.prompt_version(REPO).startswith("enrich-1+")
    empty_db = tmp_path / "empty.sqlite"
    qa_db.init(root, empty_db)
    with pytest.raises(HarnessError, match="No enriched"):
        enrich.sample(root, db=empty_db)


def test_claude_print_errors_and_token_log(tmp_path):
    bad = lambda cmd, **k: subprocess.CompletedProcess(cmd, 1, "not json", "boom")
    with pytest.raises(HarnessError, match="no JSON"):
        claude_print.run("haiku", "p", "{}", None, 0.1, runner=bad)
    empty = lambda cmd, **k: subprocess.CompletedProcess(cmd, 1, "", "auth")
    with pytest.raises(HarnessError, match="failed"):
        claude_print.run("haiku", "p", "{}", None, 0.1, runner=empty)
    assert "--json-schema" not in claude_print.command("haiku", "p", None, 0.1)
    claude_print.append_token_log(tmp_path, "judge", [])
    assert (tmp_path / "docs/token-log.md").read_text().count("|") > 10
    # The prompt of an isolated call is written to the cache, so input counts uncached plus cache-write tokens (step 2:
    # the enrichment rows showed 4 input tokens).
    row = claude_print.PrintResult(None, "", 0.01, "claude-haiku-5-5", usage={
        "input_tokens": 2, "output_tokens": 50, "cache_read_input_tokens": 600, "cache_creation_input_tokens": 9000})
    claude_print.append_token_log(tmp_path, "enrich", [row, row])
    assert "| enrich | claude-haiku-5-5 | 2 | 18004 | 100 | 1200 | 0.0200 |" in (tmp_path / "docs/token-log.md").read_text()


def test_claude_print_schema_drops_meta_keywords():
    """The CLI validates --json-schema with a draft-07 validator that rejects a 2020-12 `$schema` (step 2 pilot)."""
    for name in ("enrichment", "judge"):
        schema = read_json(REPO / f"config/{name}.schema.json")
        cmd = claude_print.command("haiku", "p", schema, 0.1)
        sent = json.loads(cmd[cmd.index("--json-schema") + 1])
        assert not {"$schema", "$id", "$comment"} & set(sent)
        assert sent["properties"] == schema["properties"]
    assert "$schema" in read_json(REPO / "config/enrichment.schema.json")  # the file itself stays a 2020-12 schema


def test_enrichment_schema_is_valid():
    from scripts.jsonschema_lite import check_schema
    check_schema(read_json(REPO / "config/enrichment.schema.json"))
