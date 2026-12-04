"""Project database (.local/db/qa.sqlite): schema, migrations and read-only statistics (qa.py stats).

Rules (brief section 7, rule 52): the model gets a number or a table of at most stats_max_rows (50)
rows with the data date and scope, never a list to count by itself. Ad hoc SQL must be a single
SELECT or WITH statement; it runs on a read-only connection with an authorizer that refuses writes.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
from pathlib import Path

from scripts.common import ROOT, HarnessError, iso, now_utc, parse_iso

DB_PATH = ".local/db/qa.sqlite"
SCHEMA = "config/db/schema.sql"
QUERIES = "config/db/queries"
MIGRATIONS = "migrations/db"
HARD_MAX_ROWS = 50
READ_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, getattr(sqlite3, "SQLITE_RECURSIVE", 33)}


def db_path(root: Path = ROOT) -> Path:
    return Path(root) / DB_PATH


def _migrations(root: Path) -> list[tuple[int, Path]]:
    found = []
    for path in sorted((Path(root) / MIGRATIONS).glob("*.sql")):
        match = re.match(r"^(\d{4})_[a-z0-9_]+\.sql$", path.name)
        if not match:
            raise HarnessError(f"Bad migration name {path.name}; use NNNN_name.sql")
        found.append((int(match.group(1)), path))
    numbers = [n for n, _ in found]
    if numbers != list(range(2, 2 + len(numbers))):
        raise HarnessError("Database migrations must be numbered 0002, 0003, ... without gaps (0001 is schema.sql)")
    return found


def init(root: Path = ROOT, path: Path | None = None) -> int:
    """Create the database if needed and apply pending migrations. Returns the schema version."""
    path = Path(path or db_path(root))
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)
    new = not path.exists()
    if new:
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    os.chmod(path, 0o600)
    with contextlib.closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            conn.executescript((Path(root) / SCHEMA).read_text(encoding="utf-8"))
            conn.execute("PRAGMA user_version = 1")
            version = 1
        for number, migration in _migrations(root):
            if number > version:
                conn.executescript(migration.read_text(encoding="utf-8"))
                conn.execute(f"PRAGMA user_version = {number}")
                version = number
    return version


READ_PRAGMAS = {"data_version"}  # FTS5 reads it internally


def _authorizer(action, arg1=None, arg2=None, *_rest):
    if action in READ_ACTIONS or (action == sqlite3.SQLITE_PRAGMA and arg1 in READ_PRAGMAS and arg2 is None):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def connect_readonly(path: Path) -> sqlite3.Connection:
    if not Path(path).is_file():
        raise HarnessError("The project database does not exist yet; it is created by qa.py db init and filled by Jira sync")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.execute("PRAGMA query_only = ON")
    conn.set_authorizer(_authorizer)
    return conn


def _strip_comments(sql: str) -> str:
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    return "\n".join(line.split("--", 1)[0] for line in sql.splitlines()).strip()


def check_sql(sql: str) -> str:
    """Accept exactly one SELECT or WITH statement."""
    body = _strip_comments(sql).rstrip().rstrip(";").strip()
    if not re.match(r"^(select|with)\b", body, re.I):
        raise HarnessError("qa.py stats accepts only SELECT or WITH queries")
    if ";" in body:
        raise HarnessError("qa.py stats accepts a single statement")
    return body


def load_query(root: Path, name: str) -> tuple[str, dict]:
    if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
        raise HarnessError("Query names are lowercase identifiers")
    path = Path(root) / QUERIES / f"{name}.sql"
    if not path.is_file():
        names = ", ".join(sorted(p.stem for p in (Path(root) / QUERIES).glob("*.sql")))
        raise HarnessError(f"Unknown query {name!r}; available: {names}")
    text = path.read_text(encoding="utf-8")
    meta = dict(re.findall(r"^-- (name|description|params): (.*)$", text, re.M))
    return text, meta


def list_queries(root: Path = ROOT) -> list[dict]:
    return [dict(load_query(root, p.stem)[1]) for p in sorted((Path(root) / QUERIES).glob("*.sql"))]


def fts_query(text: str) -> str:
    """Turn free text into an FTS5 OR query of quoted words, so user text cannot inject FTS syntax."""
    words = [w for w in re.findall(r"\w+", text.lower()) if len(w) > 2][:12]
    if not words:
        raise HarnessError("Duplicate search needs a few words of text")
    return " OR ".join(f'"{w}"' for w in words)


def default_params(name: str, data: dict, root: Path | None = None) -> dict:
    defaults = {
        "issue_types": json.dumps(data.get("enrich_issue_types", ["Bug"])),
        "statuses": json.dumps(data.get("retest_statuses", [])),
        "area": "",
    }
    if name == "escaped_defects":  # brief section 12: a release from jira_versions or a date the tester gives
        areas_file = Path(root or ROOT) / "config/areas.json"
        areas = (json.loads(areas_file.read_text(encoding="utf-8")).get("areas") or {}) if areas_file.is_file() else {}
        if isinstance(areas, list):
            areas = {a.get("id"): a for a in areas if isinstance(a, dict) and a.get("id")}
        defaults.update(release="", since="", area_suites=json.dumps({k: (v or {}).get("suite", "") for k, v in areas.items()
                                                                    if isinstance(v, dict)}))
    if name == "daily_facts":
        from scripts.daily_digest import window  # since the previous working day (Monday: since Friday), local time
        since, until = window()
        defaults.update(since=since.isoformat(), until=until.isoformat())
    return defaults


def as_of(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("SELECT MAX(synced_at) FROM sync_state WHERE source LIKE 'jira:%'").fetchone()
    return row[0] if row else None


def stats(root: Path, data: dict, name: str | None = None, sql: str | None = None, params: dict | None = None,
          path: Path | None = None) -> dict:
    """Run a named query or one ad hoc SELECT/WITH; return at most stats_max_rows rows, else only the count."""
    if bool(name) == bool(sql):
        raise HarnessError("Give either a query name or --sql")
    max_rows = min(int(data.get("stats_max_rows", HARD_MAX_ROWS)), HARD_MAX_ROWS)
    if name:
        text, meta = load_query(root, name)
        body = check_sql(text)
        merged = default_params(name, data, root)
        merged.update(params or {})
        if name == "possible_duplicates" and "text" in merged:
            merged["text"] = fts_query(merged["text"])
        used = set(re.findall(r":([a-z_]+)", body))
        missing = used - set(merged)
        if missing:
            raise HarnessError(f"Query {name} needs parameters: {', '.join(sorted(missing))}")
        bound = {k: merged[k] for k in used}
    else:
        body, bound, meta = check_sql(sql), dict(params or {}), {"name": "ad hoc"}
    conn = connect_readonly(Path(path or db_path(root)))
    try:
        try:
            count = conn.execute(f"SELECT COUNT(*) FROM ({body})", bound).fetchone()[0]
            data_date = as_of(conn)
            result = {
                "query": meta.get("name", name),
                "as_of": data_date,
                "scope": {"project": data.get("tracker", {}).get("project_key") or None,
                          "window_months": data.get("jira_sync_window_months")},
                "row_count": count,
                "approximate": False,
            }
            if count > max_rows:
                result.update(rows=None, message=f"{count} rows exceed stats_max_rows={max_rows}; aggregate the query (GROUP BY)")
            else:
                cursor = conn.execute(body, bound)
                columns = [c[0] for c in cursor.description]
                result.update(columns=columns, rows=[list(r) for r in cursor.fetchall()])
        except sqlite3.DatabaseError as exc:
            raise HarnessError(f"Query refused or failed: {exc}") from None
    finally:
        conn.close()
    result["stale"] = is_stale(result["as_of"], data)
    if result["stale"]:
        result["note"] = "Data older than db_max_staleness_hours; run the incremental Jira sync (jira_sync.py, build step 2) first"
    return result


def is_stale(data_date: str | None, data: dict) -> bool:
    if not data_date:
        return True
    hours = (now_utc() - parse_iso(data_date)).total_seconds() / 3600
    return hours > float(data.get("db_max_staleness_hours", 4))


def render(result: dict) -> str:
    """Compact text for the model: header line, then a pipe table or the count only."""
    head = (f"{result['query']}: {result['row_count']} rows; data as of {result['as_of'] or 'never synced'}"
            f"{' (STALE)' if result.get('stale') else ''}; scope {json.dumps(result['scope'])}")
    if result.get("rows") is None:
        return head + "\n" + result["message"]
    lines = [head, " | ".join(result["columns"])]
    lines += [" | ".join("" if v is None else str(v) for v in row) for row in result["rows"]]
    return "\n".join(lines)


def record_sync(path: Path, source: str, records: int, cursor: str | None = None, errors: str | None = None) -> None:
    """Used by sync scripts (and tests) to stamp the data date."""
    with contextlib.closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("INSERT INTO sync_state(source, cursor, synced_at, records, errors) VALUES (?,?,?,?,?) "
                     "ON CONFLICT(source) DO UPDATE SET cursor=excluded.cursor, synced_at=excluded.synced_at, "
                     "records=excluded.records, errors=excluded.errors", (source, cursor, iso(), records, errors))
