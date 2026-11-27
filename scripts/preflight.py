"""Gate 1, connection preflight: one small read per integration, results in docs/integrations.json.

Jira: approximate count of the project (no issue content). testomat.io: `system_ping` and `project_info`
(the token must belong to the project ID) through the read-only MCP server. Postman: `GET /me`. Proxyman:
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


def check_jira(data: dict) -> tuple[str, str]:
    from scripts import jira_api, jira_sync
    client = jira_api.from_profile(data)
    count = client.approximate_count(jira_sync.project_jql(data))
    return "ok", f"project visible, about {count} issues"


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


def check_proxyman(data: dict) -> tuple[str, str]:
    from scripts.mcp_stdio import StdioClient
    if not Path(PROXYMAN_MCP).exists():
        return "failed", "Proxyman is not installed"
    with StdioClient([PROXYMAN_MCP], timeout=20) as client:
        result = client.call("get_proxy_status")
    return ("failed", "get_proxy_status returned an error (is Proxyman running with MCP on?)") if result["is_error"] \
        else ("ok", "get_proxy_status answered")


CHECKS = {"jira": (check_jira, "core"), "testomat": (check_testomat, "core"), "postman": (check_postman, "postman"),
          "proxyman": (check_proxyman, "proxy")}
OAUTH = {"miro": "miro", "lucid": "lucid"}
UNBLOCK = {
    "jira": "a scoped read token in qa-harness.<slug>.jira for the project's site (API gateway), or the Atlassian MCP fallback",
    "testomat": "the project API key (tstmt_) in qa-harness.<slug>.testomat with the project ID as account",
    "postman": "a Postman API key in qa-harness.<slug>.postman",
    "proxyman": "Proxyman running with MCP enabled and a licence that unlocks MCP",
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
        try:
            status, detail = check(data)
        except HarnessError as exc:
            status, detail = "failed", str(exc).splitlines()[0][:200]
        except Exception as exc:  # network stacks raise many types; record, do not crash the preflight
            status, detail = "failed", f"{type(exc).__name__}: {str(exc)[:160]}"
        current["services"][name] = {"status": status, "detail": detail, "checked_at": iso(), "unblock": UNBLOCK.get(name, "")}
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
            current["sync"] = {"status": "ok", "at": report["as_of"], "detail": f"{report['inserted']} new, {report['updated']} updated"}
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
