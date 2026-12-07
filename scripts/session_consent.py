"""qa.py consent: the tester's consent without a run, bound to one Claude session (rule 43, gate 24).

A subagent outside the role table or a new agent definition needs the tester's consent. Inside a run it is recorded with
`qa.py state consent <run>`; work without a run (harness work, a design review) records it here instead. A consent counts
only in the Claude session that recorded it (`CLAUDE_CODE_SESSION_ID`, compared with the hook input's `session_id`), only
for the superagent (guards.consented) and only until it expires. Only this command writes ledger/consents.jsonl; the
guards refuse direct writes (rule 61).
"""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timedelta
from pathlib import Path

from scripts.common import ROOT, HarnessError, iso, now_utc, parse_iso

CONSENT_FILE = "ledger/consents.jsonl"
ALLOWED_PREFIXES = ("subagent:", "agent-definition:")
DEFAULT_HOURS = 12
MAX_HOURS = 24
SESSION_ENV = "CLAUDE_CODE_SESSION_ID"


def add(root: Path, action: str, scope: str, by: str, session: str | None, hours: float = DEFAULT_HOURS,
        now: datetime | None = None) -> dict:
    """Append one consent for this session; refuse anything a session consent may not cover."""
    if not any(action.startswith(p) and len(action) > len(p) for p in ALLOWED_PREFIXES):
        raise HarnessError(f"A session consent covers only {' or '.join(p + '<name>' for p in ALLOWED_PREFIXES)}; "
                           f"record {action!r} with qa.py state consent <run>")
    if not scope.strip() or not by.strip():
        raise HarnessError("A consent needs its goal (--scope) and the tester who gave it (--by)")
    if not session:
        raise HarnessError(f"No Claude session: {SESSION_ENV} is not set, so the consent cannot be bound to a session")
    if not 0 < hours <= MAX_HOURS:
        raise HarnessError(f"A session consent lasts more than 0 and at most {MAX_HOURS} hours")
    moment = now or now_utc()
    entry = {"at": iso(moment), "action": action, "scope": scope.strip(), "by": by.strip(), "session": session,
             "expires_at": iso(moment + timedelta(hours=hours))}
    path = Path(root) / CONSENT_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def active(root: Path, session: str | None, now: datetime | None = None) -> list[dict]:
    """The unexpired consents of this session; a line that is not a complete consent is skipped, never fatal."""
    path = Path(root) / CONSENT_FILE
    if not session or not path.is_file():
        return []
    moment = now or now_utc()
    found = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
            if isinstance(entry, dict) and entry.get("session") == session and moment < parse_iso(entry["expires_at"]):
                found.append(entry)
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
    return found


def has(root: Path, action: str, session: str | None, now: datetime | None = None) -> bool:
    return any(entry.get("action") == action for entry in active(root, session, now))


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="qa.py consent", description=__doc__.splitlines()[0])
    ops = parser.add_subparsers(dest="op", required=True)
    o = ops.add_parser("add", help="Record the tester's consent for this Claude session")
    o.add_argument("--action", required=True, help="subagent:<type> or agent-definition:<name>")
    o.add_argument("--scope", required=True, help="The goal the tester consented to")
    o.add_argument("--by", required=True, help="The tester who gave the consent")
    o.add_argument("--hours", type=float, default=DEFAULT_HOURS, help=f"Validity, at most {MAX_HOURS} (default {DEFAULT_HOURS})")
    ops.add_parser("list", help="The active consents of this Claude session")
    args = parser.parse_args(argv)
    session = os.environ.get(SESSION_ENV)
    if args.op == "add":
        print(json.dumps(add(ROOT, args.action, args.scope, args.by, session, args.hours), ensure_ascii=False))
        return 0
    for entry in active(ROOT, session):
        print(f"{entry.get('action')}  {entry.get('scope')}  {entry.get('by')}  {entry.get('expires_at')}")
    return 0
