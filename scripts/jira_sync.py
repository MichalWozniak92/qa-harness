"""Jira project sync into the project database, without a model (brief sections 7 and 10, rule 51).

`POST /rest/api/3/search/jql` with an explicit field list, pages by `nextPageToken`, JQL
`project = <KEY> AND updated >= -<N>m` (relative minutes avoid the JQL time-zone trap). Descriptions are
converted from ADF to Markdown and sanitized; only the fields in config/db/schema.sql are stored, with a
content hash over the enrichment inputs. Comments are not stored, only their count. Every run also
removes records outside the sync window (`jira_sync_window_months`). Cost in tokens: zero.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import sqlite3
import sys
import time
from pathlib import Path

from scripts import adf, jira_api, profile as profile_mod, qa_db, sanitize
from scripts.common import ROOT, HarnessError, iso, now_utc, parse_iso, sha256_text

BASE_FIELDS = ["issuetype", "status", "priority", "reporter", "assignee", "components", "labels", "fixVersions",
               "parent", "created", "updated", "resolutiondate", "summary", "description", "environment", "comment",
               "issuelinks"]
SPRINT_SCHEMA = "com.pyxis.greenhopper.jira:gh-sprint"
OVERLAP_MINUTES = 10


def window_days(data: dict) -> int:
    return int(round(float(data.get("jira_sync_window_months", 24)) * 30.44))


def project_jql(data: dict) -> str:
    key = (data.get("tracker") or {}).get("project_key")
    if not key:
        raise HarnessError("tracker.project_key is empty in the profile; set it in /qa-init")
    scope = (data.get("tracker") or {}).get("jql_scope") or ""
    return f"project = {key}" + (f" AND ({scope})" if scope.strip() else "")


def _name(value) -> str | None:
    if isinstance(value, dict):
        return value.get("displayName") or value.get("name") or value.get("value")
    return value


def _sprint(value) -> str | None:
    if not value:
        return None
    items = value if isinstance(value, list) else [value]
    active = [s for s in items if isinstance(s, dict) and s.get("state") == "active"]
    chosen = (active or items)[-1]
    return chosen.get("name") if isinstance(chosen, dict) else str(chosen)


def to_row(issue: dict, rules: dict, sprint_field: str | None = None) -> tuple[dict, list[tuple[str, str, str]]]:
    """Map one search result to a jira_issues row and its links."""
    f = issue.get("fields") or {}
    status = f.get("status") or {}
    description = sanitize.sanitize(adf.to_markdown(f.get("description"), mentions="mask"), rules)
    environment = sanitize.sanitize(adf.to_markdown(f.get("environment"), mentions="mask"), rules) or None
    title = sanitize.sanitize((f.get("summary") or "").strip(), rules)
    components = sorted(c.get("name", "") for c in f.get("components") or [])
    comment = f.get("comment") or {}
    row = {
        "key": issue["key"],
        "issue_type": _name(f.get("issuetype")) or "Unknown",
        "status": status.get("name") or "Unknown",
        "status_category": ((status.get("statusCategory") or {}).get("name")) or None,
        "priority": _name(f.get("priority")),
        "reporter": (f.get("reporter") or {}).get("accountId"),
        "assignee": (f.get("assignee") or {}).get("accountId"),
        "components": json.dumps(components),
        "labels": json.dumps(sorted(f.get("labels") or [])),
        "versions": json.dumps(sorted(v.get("name", "") for v in f.get("fixVersions") or [])),
        "sprint": _sprint(f.get(sprint_field)) if sprint_field else None,
        "parent_key": (f.get("parent") or {}).get("key"),
        "created_at": f.get("created") or "",
        "updated_at": f.get("updated") or "",
        "resolved_at": f.get("resolutiondate"),
        "title": title,
        "description_md": description or None,
        "environment": environment,
        "comment_count": int(comment.get("total", len(comment.get("comments", [])))) if comment else 0,
    }
    row["content_hash"] = sha256_text(json.dumps([row["title"], row["description_md"], row["environment"], components]))
    links = []
    for link in f.get("issuelinks") or []:
        kind = (link.get("type") or {}).get("name", "relates")
        other = link.get("outwardIssue") or link.get("inwardIssue")
        if other and other.get("key"):
            direction = (link.get("type") or {}).get("outward" if link.get("outwardIssue") else "inward") or kind
            links.append((issue["key"], other["key"], direction))
    return row, links


COLUMNS = ["key", "issue_type", "status", "status_category", "priority", "reporter", "assignee", "components", "labels",
           "versions", "sprint", "parent_key", "created_at", "updated_at", "resolved_at", "title", "description_md",
           "environment", "comment_count", "content_hash"]


def upsert(conn: sqlite3.Connection, row: dict, links: list) -> str:
    current = conn.execute("SELECT content_hash, updated_at FROM jira_issues WHERE key = ?", (row["key"],)).fetchone()
    if current is None:
        conn.execute(f"INSERT INTO jira_issues({', '.join(COLUMNS)}) VALUES ({', '.join('?' for _ in COLUMNS)})",
                     [row[c] for c in COLUMNS])
        outcome = "inserted"
    elif current[1] == row["updated_at"] and current[0] == row["content_hash"]:
        outcome = "unchanged"
    else:
        conn.execute(f"UPDATE jira_issues SET {', '.join(f'{c} = ?' for c in COLUMNS[1:])} WHERE key = ?",
                     [row[c] for c in COLUMNS[1:]] + [row["key"]])
        outcome = "updated"
    conn.execute("DELETE FROM jira_links WHERE key = ?", (row["key"],))
    conn.executemany("INSERT OR IGNORE INTO jira_links(key, linked_key, link_type) VALUES (?,?,?)", links)
    return outcome


def prune(conn: sqlite3.Connection, data: dict) -> int:
    """Remove records outside the sync window (rule 46)."""
    cutoff = now_utc().timestamp() - window_days(data) * 86400
    removed = 0
    for key, updated in conn.execute("SELECT key, updated_at FROM jira_issues").fetchall():
        try:
            if parse_iso(updated.replace("+0000", "+00:00")).timestamp() < cutoff:
                conn.execute("DELETE FROM jira_links WHERE key = ?", (key,))
                conn.execute("DELETE FROM enrichment WHERE key = ?", (key,))
                conn.execute("DELETE FROM jira_issues WHERE key = ?", (key,))
                removed += 1
        except ValueError:
            continue
    return removed


def _norm(value: str) -> str:
    """Jira timestamps look like 2026-11-26T10:00:00.000+0100; make them ISO for comparisons."""
    if len(value) > 5 and value[-5] in "+-" and value[-3] != ":":
        value = value[:-2] + ":" + value[-2:]
    return value


def sync_versions(conn: sqlite3.Connection, client, project_key: str) -> int:
    """The project's Jira versions with their release dates (escaped_defects, brief section 12); one read, no model."""
    try:
        answer = client.call("GET", f"/rest/api/3/project/{project_key}/versions")
    except (HarnessError, AttributeError):
        return 0
    has_table = conn.execute("SELECT name FROM sqlite_master WHERE name = 'jira_versions'").fetchone() is not None
    if not has_table or not isinstance(answer, list):
        return 0
    for item in answer:
        if item.get("name"):
            conn.execute("INSERT OR REPLACE INTO jira_versions (name, release_date, released, archived) VALUES (?, ?, ?, ?)",
                         (item["name"], item.get("releaseDate"), int(bool(item.get("released"))), int(bool(item.get("archived")))))
    return len(answer)


def sync(root: Path = ROOT, data: dict | None = None, full: bool = False, client=None, db: Path | None = None,
         page_size: int = 100) -> dict:
    root = Path(root)
    data = data or profile_mod.load(root)
    if not (data.get("ai_policy") or {}).get("confirmed"):
        raise HarnessError("The client's AI and data policy is not confirmed; finish /qa-init first (rule 25)")
    path = Path(db or qa_db.db_path(root))
    qa_db.init(root, path)
    source = f"jira:{data['tracker']['project_key']}"
    started = time.monotonic()
    with contextlib.closing(sqlite3.connect(path)) as conn:
        row = conn.execute("SELECT cursor FROM sync_state WHERE source = ?", (source,)).fetchone()
        cursor = None if full or not row else row[0]
    client = client or jira_api.from_profile(data)
    sprint_field = jira_api.field_id(client.fields(), schema_custom=SPRINT_SCHEMA)
    fields = BASE_FIELDS + ([sprint_field] if sprint_field else [])
    if cursor:
        minutes = int((now_utc() - parse_iso(_norm(cursor))).total_seconds() // 60) + OVERLAP_MINUTES
        jql = f"{project_jql(data)} AND updated >= -{max(minutes, OVERLAP_MINUTES)}m ORDER BY updated ASC"
    else:
        jql = f"{project_jql(data)} AND updated >= -{window_days(data)}d ORDER BY updated ASC"
    rules = sanitize.rules_from_profile(data)
    counts = {"inserted": 0, "updated": 0, "unchanged": 0}
    newest = cursor
    with contextlib.closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for issue in client.search(jql, fields, page_size=page_size):
            record, links = to_row(issue, rules, sprint_field)
            counts[upsert(conn, record, links)] += 1
            if record["updated_at"] and (newest is None or parse_iso(_norm(record["updated_at"])) > parse_iso(_norm(newest))):
                newest = record["updated_at"]
        removed = prune(conn, data)
        total = conn.execute("SELECT COUNT(*) FROM jira_issues").fetchone()[0]
        versions = sync_versions(conn, client, data["tracker"]["project_key"])
    qa_db.record_sync(path, source, total, newest)
    report = {"source": source, "mode": "full" if not cursor else "incremental", "jql": jql, **counts,
              "removed_outside_window": removed, "records_in_db": total, "versions": versions, "requests": client.requests,
              "raw_bytes": client.bytes_received, "seconds": round(time.monotonic() - started, 1), "as_of": iso(),
              "model_tokens": 0}
    if not cursor and not sum(counts.values()):
        # Jira answers a search with a token it does not accept as the anonymous user: 200 and no issues (0.7.5)
        report["warning"] = (f"a full sync saw 0 issues updated in the last {window_days(data)} days: anonymous token "
                             "or no browse permission (python3 qa.py preflight --only jira checks the token), or a quiet "
                             "project")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", action="store_true", help="Ignore the cursor and sync the whole window")
    args = parser.parse_args(argv)
    try:
        report = sync(ROOT, full=args.full)
        print(json.dumps(report))
        if report.get("warning"):
            print(f"Warning: {report['warning']}", file=sys.stderr)
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
