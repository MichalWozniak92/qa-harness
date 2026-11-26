"""Counts outside the sync window: `POST /rest/api/3/search/approximate-count` (rule 52, gate 29).

Returns only a number. The endpoint refuses unbounded JQL (step 0, E6), so the project restriction from
the profile is always added. The answer is approximate and may miss the newest changes; it says so.
"""
from __future__ import annotations

import argparse
import json
import re
import sys

from scripts import jira_api, jira_sync, profile as profile_mod
from scripts.common import ROOT, HarnessError, iso

PROJECT_CLAUSE = re.compile(r"\bproject\s*(=|in\b)", re.I)


def bounded(jql: str, data: dict) -> str:
    jql = jql.strip()
    if not jql:
        return jira_sync.project_jql(data)
    if PROJECT_CLAUSE.search(jql):
        return jql
    order = re.search(r"\border\s+by\b.*$", jql, re.I)
    body = jql[:order.start()].strip() if order else jql
    return f"{jira_sync.project_jql(data)} AND ({body})"


def count(jql: str, data: dict | None = None, client=None) -> dict:
    data = data or profile_mod.load(ROOT)
    query = bounded(jql, data)
    client = client or jira_api.from_profile(data)
    return {"count": client.approximate_count(query), "approximate": True, "jql": query, "as_of": iso(),
            "note": "Approximate count from Jira; it may not include the newest changes."}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("jql", nargs="?", default="")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(count(args.jql)))
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
