"""Gate 1, connection preflight: one small read per integration, results in docs/integrations.json.

Jira: the token's identity (`GET /myself`: an anonymous answer fails), then the approximate count of the project scope
(no issue content; 0 visible issues fail, 0.7.5). testomat.io: `system_ping` and `project_info`
(the token must belong to the project ID) through the read-only MCP server. Postman: `GET /me`. Codemagic: one
builds read per Codemagic provenance source (0.7.5). Proxyman:
`get_proxy_status` through its bundled MCP server. Miro and Lucid use OAuth that only an interactive session
can complete, so the superagent records their one read itself (`--record miro=ok`). Optionally the incremental
Jira sync runs first (gate 1 requires it at run start). Failures are recorded as limitations, never hidden; no
response content is stored.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from scripts import profile as profile_mod
from scripts.common import ROOT, HarnessError, dumps, iso, read_json, write_text_atomic

FILE = "docs/integrations.json"
PROXYMAN_MCP = "/Applications/Proxyman.app/Contents/MacOS/mcp-server"


ANONYMOUS_UNBLOCK = ("Jira takes the token for anonymous: re-add qa-harness.<slug>.jira from the clipboard without "
                     "hidden characters (README, Troubleshooting: Jira answers but shows 0 issues) and check "
                     "GET /rest/api/3/myself; a scoped token needs read:jira-work and, for this check, read:jira-user")


def check_jira(data: dict) -> tuple:
    """Identity first: a search without valid credentials answers 200 as the anonymous user, so a count alone proves
    only that the count call answered (0.7.5, found in a deployment whose token had a hidden trailing byte)."""
    from scripts import jira_api, jira_sync
    client = jira_api.from_profile(data)
    identity = client.identity()
    if identity == "anonymous":
        detail = ("GET /rest/api/3/myself answered 401 on the API gateway and the site URL: Jira treats the token as "
                  "anonymous")
        return "failed", detail, ANONYMOUS_UNBLOCK
    count = client.approximate_count(jira_sync.project_jql(data))
    if count == 0:
        unblock = ("a token whose account may browse the project (Browse projects), or check the project key and JQL "
                   "scope")
        return "failed", "0 issues visible: anonymous token or no browse permission", unblock
    who = "account authenticated" if identity == "user" else "identity not checked: the token lacks read:jira-user"
    return "ok", f"count call answered: about {count} issues in the project scope; {who}"


def check_testomat(data: dict) -> tuple[str, str]:
    from scripts import testomat
    with testomat.mcp(data, "read") as client:
        if testomat.api_error(client.call("system_ping")):
            return "failed", "system_ping returned an error"
        # A ping answers for any valid token; the project read proves the token belongs to the project ID (step 2).
        error = testomat.api_error(client.call("project_info"))
    return ("failed", f"project_info: {error}") if error else ("ok", "project_info answered for the project")


def check_postman(data: dict) -> tuple[str, str]:
    from scripts import postman_api
    client = postman_api.from_profile(data)
    client.call("GET", "/me")
    return "ok", "API key accepted"


def check_codemagic(data: dict) -> tuple | None:
    """One small builds read per Codemagic provenance source (0.7.5); nothing to check without such a source."""
    from scripts import provenance
    sources = [s for s in data.get("provenance_sources", []) if s.get("type") == "codemagic"]
    if not sources:
        return None
    for source in sources:
        provenance.codemagic_builds(data, source, pages=1, page_size=1)
    return "ok", f"builds listed for {len(sources)} Codemagic source(s)"


def check_proxyman(data: dict) -> tuple[str, str]:
    from scripts.mcp_stdio import StdioClient
    if not Path(PROXYMAN_MCP).exists():
        return "failed", "Proxyman is not installed"
    with StdioClient([PROXYMAN_MCP], timeout=20) as client:
        result = client.call("get_proxy_status")
    return ("failed", "get_proxy_status returned an error (is Proxyman running with MCP on?)") if result["is_error"] \
        else ("ok", "get_proxy_status answered")


CHECKS = {"jira": (check_jira, "core"), "testomat": (check_testomat, "core"), "postman": (check_postman, "postman"),
          "proxyman": (check_proxyman, "proxy"), "codemagic": (check_codemagic, "core")}
OAUTH = {"miro": "miro", "lucid": "lucid"}
UNBLOCK = {
    "jira": "a scoped read token in qa-harness.<slug>.jira for the project's site (API gateway), or the Atlassian MCP fallback",
    "testomat": "the project API key (tstmt_) in qa-harness.<slug>.testomat with the project ID as account",
    "postman": "a Postman API key in qa-harness.<slug>.postman",
    "proxyman": "Proxyman running with MCP enabled and a licence that unlocks MCP",
    "codemagic": ("the personal API token of a member of the app's team (Codemagic: Teams > Personal Account > "
                  "Integrations > Codemagic API) in qa-harness.<slug>.codemagic, and team_id and the app ID in the "
                  "provenance source; plan B: the tester states the build or commit"),
    "miro": "one board read through the Miro MCP after the OAuth login in an interactive session",
    "lucid": "one document read through the Lucid MCP after the OAuth login in an interactive session",
}


def run(root: Path = ROOT, only: list[str] | None = None, record: dict | None = None, sync: bool = False,
        checks: dict | None = None) -> dict:
    root = Path(root)
    data = profile_mod.load(root)
    path = root / FILE
    current = read_json(path) if path.is_file() else {"schema_version": 1, "services": {}}
    checks = checks or CHECKS
    modules = set(data.get("modules", []))
    for name, (check, module) in checks.items():
        if (only and name not in only) or module not in modules:
            continue
        unblock = UNBLOCK.get(name, "")
        try:
            result = check(data)
            if result is None:  # nothing to check in this project (a Codemagic check without a Codemagic source)
                continue
            status, detail, *hint = result  # a check may name its own unblock as a third item (0.7.5)
            unblock = hint[0] if hint else unblock
        except HarnessError as exc:
            status, detail = "failed", str(exc).splitlines()[0][:200]
        except Exception as exc:  # network stacks raise many types; record, do not crash the preflight
            status, detail = "failed", f"{type(exc).__name__}: {str(exc)[:160]}"
        current["services"][name] = {"status": status, "detail": detail, "checked_at": iso(), "unblock": unblock}
    for name, module in OAUTH.items():
        if module in modules and name not in current["services"]:
            current["services"][name] = {"status": "not_checked", "detail": "needs an interactive OAuth session",
                                         "checked_at": iso(), "unblock": UNBLOCK[name]}
    for name, status in (record or {}).items():
        current["services"][name] = {"status": status, "detail": "recorded by the superagent after one MCP read",
                                     "checked_at": iso(), "unblock": UNBLOCK.get(name, "")}
    if sync:
        try:
            from scripts import jira_sync
            report = jira_sync.sync(root, data)
            detail = f"{report['inserted']} new, {report['updated']} updated"
            detail += f"; {report['warning']}" if report.get("warning") else ""
            current["sync"] = {"status": "ok", "at": report["as_of"], "detail": detail}
        except HarnessError as exc:
            current["sync"] = {"status": "failed", "at": iso(), "detail": str(exc).splitlines()[0][:200]}
    current["checked_at"] = iso()
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, dumps(current), 0o644)
    return current


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", action="append")
    parser.add_argument("--record", action="append", metavar="SERVICE=STATUS")
    parser.add_argument("--sync", action="store_true")
    args = parser.parse_args(argv)
    try:
        record = dict(item.split("=", 1) for item in args.record or [])
        result = run(ROOT, args.only, record, args.sync)
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    for name, entry in sorted(result["services"].items()):
        print(f"{entry['status'].upper():11} {name}: {entry['detail']}")
    if result.get("sync"):
        print(f"{result['sync']['status'].upper():11} jira sync: {result['sync']['detail']}")
    return 0 if all(e["status"] == "ok" for e in result["services"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
