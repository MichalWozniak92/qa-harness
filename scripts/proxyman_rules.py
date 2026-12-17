"""proxyman_rules.py: Proxyman rules and SSL proxying of a run, recorded and restored (brief section 10, rules 4 and 14,
gates 6 and 12; decision 2026-12-04, 0.5.10; mocks and network conditions in build step 8, 0.8.0, skill qa-mocks).

`python3 qa.py proxy rule|ssl ...` replaces direct Proxyman MCP writes (the first project's superagent created and
toggled rules through MCP, so nothing recorded or restored them). Everything a run changes in Proxyman goes into
`<run>/proxy/proxyman.json`:

- rules, always named `qa-<run_id>-<scenario>` and created only with the tester's consent `proxyman-rule` in run.json.
  Mocks (the case's data mode is Mocked FE, rule 4):
  - `map`: a Map Local rule that answers one exact request (method, scheme, host, path and the full query as the app
    sends it, no wildcard; step 8 live check: Proxyman matches the query string exactly, order included) with a body
    from `payloads/mocked/<scenario>.json` and a status (default 200), without reaching the server;
  - `patch`: a Scripting rule that changes one JSON subtree of the real response (`--pointer`, `--op set|remove`,
    `--value`): the script checks the method, path and query again, keeps the value's JSON type unless `--shape-change`
    names why not, and marks what it did in the `X-QA-Mock` header (or `X-QA-Mock-Skip` with the reason, the response
    unchanged); every other request passes as it is (the baseline);
  - `status`: a Map Local rule that answers with the given status code and body (a payload file of the run, default
    `{}`): the HTTP error case of a mocked frontend;
  - `once`: a Scripting rule that answers only the first matching request with the status code and body; later ones
    pass unchanged (a one-time 5xx). Switching it on again re-arms it (a new `sharedState` key).
  Network conditions (Live data; the case's data mode stays Live):
  - `block`: a Block List rule (`create_blacklist`, action block): matching requests get a dropped connection
    (Proxyman shows status 999 "Dropped Connection due to Block List");
  - `delay`: a Scripting rule that holds the matching response for `--delay-ms` (a loading state); with `--status` the
    held response becomes that error (then it is a mock);
  - `network`: a Network Condition rule with a `--profile` (3g, very_bad_network, 100_percent_loss ...). Proxyman keeps
    only the host of its URL (every path of the host is throttled) and only one condition is active at a time.
- Rules of cases (`--case`, repeatable) are created switched off: Proxyman rules act on the traffic of every phone, so
  the executor switches a case's rule on only inside its case, and the queue runs the cases with rules in groups of one
  platform after the other groups (exec_queue). `--on` keeps a rule on (a rule of the whole run).
- Proxyman tools a rule needs (Block List, Map Local, Scripting, Network Throttling) and their state before: a rule of
  a disabled tool never fires, so `add` switches the tool on and cleanup switches it off again unless rules of another
  run still use it.
- SSL proxying of a domain (`ssl add`): absent, enabled or disabled before; cleanup restores it.

Proof of use (`rule proof`, gate 6): `get_flow_detail` names the rules that handled a flow in
`flowDetail.summary.debuggingTools[]` (`ruleName`, `toolName`; D2). The proof file
`proxy/<case>-<platform>-<scenario>-rule-proof.json` lists those flows (method, host, path without query, status, time;
never the tool's notes, which hold local paths) and `effect_seen`: the rule's status for map, status and once, the
mark of the script and the new value read back from the recorded body for patch (`query_flow_body`), the mark for delay.
A network condition names no rule in the flow detail: its proof lists the host's flows while the rule was on.

Payloads (`payload`): `payloads/mocked/<scenario>.json` from a flow captured in Proxyman with one subtree changed
(mock_payloads.py); Proxyman saves the body to a temporary folder, the script derives, masks and deletes it, so the
real response never reaches a model. `flows` lists the captured requests of a host (method, URL with secrets redacted,
status, time) so the superagent copies the exact URL of a `map` or `patch` rule and the flow of a payload.

Who: the superagent adds and removes rules, SSL domains and payloads (guard); an executor switches a rule of its run on
or off (`rule on|off`) inside its case and writes proofs. Before every order the queue switches off the case rules of
other cases (`quiesce`). Cleanup (`rule cleanup`, also called by `qa.py stop`) deletes the run's rules, restores tools
and SSL domains and reads Proxyman back.

Usage:
  python3 qa.py proxy rule add <run> --scenario <name> --kind map|patch|status|once|block|delay|network --url <url>
                                [--method GET] [--status 500] [--body-file payloads/mocked/<file>.json]
                                [--pointer /data/items --op set|remove --value '<json>' [--shape-change "<why>"]]
                                [--delay-ms 5000] [--profile 3g] [--case L-x ...] [--on] --by <who>
  python3 qa.py proxy rule on|off|remove <run> --scenario <name> --by <who>
  python3 qa.py proxy rule list|check|cleanup <run> [--by <who>]
  python3 qa.py proxy rule proof <run> --scenario <name> --case L-x --platform <p> [--start <iso>] [--end <iso>]
  python3 qa.py proxy ssl add <run> <domain> --by <who>
  python3 qa.py proxy flows <run> --host <host> [--path <part>] [--method GET] [--limit 20]
  python3 qa.py proxy payload <run> --scenario <name> --flow <id> --pointer /data/items --op set|remove [--value '<json>']
                                [--shape-change "<why>"] --by <who>
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from scripts.common import (
    ROOT,
    HarnessError,
    iso,
    parse_iso,
    read_json,
    write_json_atomic,
)

CONSENT = "proxyman-rule"
RECORD = "proxy/proxyman.json"
SCENARIO = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
KINDS = {
    # kind: (Proxyman tool for toggle_tool, rule_type for list/toggle/delete_rule, create tool)
    "block": ("blacklist", "blacklist", "create_blacklist"),
    "status": ("map_local", "maplocal", "create_map_local"),
    "once": ("scripting", "scripting", "create_scripting_rule"),
    "map": ("map_local", "maplocal", "create_map_local"),
    "patch": ("scripting", "scripting", "create_scripting_rule"),
    "delay": ("scripting", "scripting", "create_scripting_rule"),
    "network": ("network_throttling", "network_condition", "create_network_condition"),
}
MOCK_KINDS = {"map", "patch", "status", "once"}  # Mocked FE (rule 4); delay with a status is one too
EXACT_KINDS = {"map", "patch"}  # the lesson of the original engine: an exact matcher
PROFILES = ("100_percent_loss", "very_bad_network", "2g", "3g", "4g", "5g", "wifi", "wifi_802", "slow", "medium")
METHODS = {"ANY", "GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"}
MAX_BODY = 256 * 1024
MAX_DELAY_MS = 25_000
RULE_ID = re.compile(r"Rule ID:\s*(\S+)")
SSL_LINE = re.compile(r"^\s*\[(.)\]\s+(\S+)\s*$")
PROOF_FLOWS = 20
MARK = "X-QA-Mock"
SKIP_MARK = "X-QA-Mock-Skip"


# --- record ---------------------------------------------------------------------------------------

def record_path(run_dir: Path) -> Path:
    return Path(run_dir) / RECORD


def load_record(run_dir: Path) -> dict:
    path = record_path(run_dir)
    if path.is_file():
        return read_json(path)
    return {"schema_version": 1, "rules": [], "tools": {}, "ssl": []}


def _save(run_dir: Path, record: dict) -> None:
    path = record_path(run_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(path, record)


def _run(run_dir: Path, root: Path) -> dict:
    from scripts import state
    return state.load(Path(run_dir), "run.json", root)


def _require_consent(run: dict) -> None:
    from scripts import state
    if not state.has_consent(run, CONSENT):
        raise HarnessError(f"Proxyman rules need the tester's consent first: python3 qa.py state consent <run> --action "
                           f"{CONSENT} --scope \"<rules, cases, platforms>\" --by <tester> (rule 14)")


def rule_name(run_id: str, scenario: str) -> str:
    if not SCENARIO.match(scenario or ""):
        raise HarnessError("A scenario is lowercase letters, digits and hyphens (up to 41 characters), e.g. checkout-500")
    return f"qa-{run_id}-{scenario}"


def rule_cases(entry: dict) -> list[str]:
    """The cases of a rule (0.8.0 `cases`; a 0.5.10 record has one `case`)."""
    return list(entry.get("cases") or ([entry["case"]] if entry.get("case") else []))


def data_mode(entry: dict) -> str:
    """Mocked FE for a rule that answers with data or an error the server did not send; Live for a network condition."""
    return "Mocked FE" if entry["kind"] in MOCK_KINDS or (entry["kind"] == "delay" and entry.get("status_code")) else "Live"


def case_rules(run_dir: Path, case_id: str | None = None) -> list[dict]:
    """Open rules of the run that belong to cases (all of them, or the rules of one case)."""
    return [r for r in load_record(run_dir)["rules"] if not r.get("deleted_at") and rule_cases(r)
            and (case_id is None or case_id in rule_cases(r))]


def mocked_cases(run_dir: Path) -> set[str]:
    return {c for r in case_rules(run_dir) for c in rule_cases(r)}


def _open_rule(record: dict, name: str) -> dict | None:
    return next((r for r in record["rules"] if r["name"] == name and not r.get("deleted_at")), None)


def _client(mcp_factory=None):
    from scripts.proxy_ctl import _mcp
    return (mcp_factory or _mcp)()


def _answer_error(answer: dict) -> str | None:
    if answer.get("is_error"):
        return (answer.get("text") or "error").strip()[:300]
    return None


def _call(client, tool: str, arguments: dict | None = None) -> dict:
    answer = client.call(tool, arguments or {})
    error = _answer_error(answer)
    if error:
        raise HarnessError(f"Proxyman {tool}: {error}")
    return answer


def _rules(client) -> list[dict]:
    from scripts.proxy_ctl import _rules as parse
    return parse(_call(client, "list_rules"))


def _tool_states(client) -> dict[str, bool]:
    data = _call(client, "list_tool_status").get("data") or {}
    return {t.get("name"): bool(t.get("is_enabled")) for t in data.get("tools") or [] if t.get("name")}


# --- validation -----------------------------------------------------------------------------------

def check_url(url: str) -> str:
    """A pattern that names a host and is not a catch-all: a rule acts on every app and project behind Proxyman (the
    session is shared, rule 64), so `*` or a bare wildcard host is refused."""
    url = (url or "").strip()
    host = urlsplit(url if "://" in url else f"http://{url.lstrip('*')}").hostname or ""
    if not host or host.strip("*.") == "" or len(host.replace("*", "").strip(".")) < 4 or "." not in host.strip("*."):
        raise HarnessError(f"The URL pattern {url!r} must name a host (e.g. https://api.example.com/v1/orders*); "
                           "a catch-all pattern would change the traffic of every app behind Proxyman")
    return url


def exact_url(url: str, method: str) -> str:
    """map and patch answer one request: scheme, host, path and the full query as the app sends it (copied from
    `python3 qa.py proxy flows`), one method, no wildcard."""
    url = check_url(url)
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or "*" in url or parts.fragment:
        raise HarnessError(f"{url!r}: an exact URL with http or https, the path and the full query the app sends, no * "
                           "(copy it from python3 qa.py proxy flows <run> --host <host>)")
    if method == "ANY":
        raise HarnessError("--method names the request's method (GET, POST ...): an exact rule never matches ANY")
    return url


def _body(run_dir: Path, body_file: str | None, kind: str, status: int) -> str:
    if not body_file:
        if kind == "map":
            raise HarnessError("--kind map needs --body-file payloads/mocked/<scenario>.json (python3 qa.py proxy payload, "
                               "or the API executor's mock_payload)")
        return json.dumps({"error": f"qa {kind} {status}"}) if kind in {"once", "delay"} else "{}"
    path = (Path(run_dir) / body_file).resolve()
    if not path.is_relative_to(Path(run_dir).resolve()) or not path.is_file():
        raise HarnessError(f"{body_file}: the body is a file inside the run folder (payloads/mocked/<scenario>.json)")
    if path.stat().st_size > MAX_BODY:
        raise HarnessError(f"{body_file} is larger than {MAX_BODY // 1024} KB")
    return path.read_text(encoding="utf-8")


def _js_body(body: str) -> str:
    try:
        return json.dumps(json.loads(body))
    except ValueError:
        return json.dumps(body)


def once_script(name: str, status: int, body: str, generation: int = 0) -> str:
    """Scripting rule: the first matching response gets the status and body, later ones pass (sharedState per rule and
    generation: switching the rule on again re-arms it)."""
    key = json.dumps(f"{name}#{generation}" if generation else name)
    return ("async function onResponse(context, url, request, response) {\n"
            f"  if (!sharedState[{key}]) {{\n"
            f"    sharedState[{key}] = true;\n"
            f"    response.statusCode = {int(status)};\n"
            f"    response.body = {_js_body(body)};\n"
            f"    response.headers[{json.dumps(MARK)}] = {json.dumps(name)};\n"
            "  }\n"
            "  return response;\n"
            "}\n")


def delay_script(name: str, delay_ms: int, status: int | None = None, body: str | None = None) -> str:
    """Scripting rule: the matching response is held for delay_ms (a loading state), optionally turned into an error."""
    error = (f"  response.statusCode = {int(status)};\n  response.body = {_js_body(body or '{}')};\n" if status else "")
    return ("async function onResponse(context, url, request, response) {\n"
            f"  await sleep({int(delay_ms)});\n{error}"
            f"  response.headers[{json.dumps(MARK)}] = {json.dumps(name)};\n"
            "  return response;\n"
            "}\n")


def patch_script(name: str, url: str, method: str, pointer: str, op: str, value=None, shape_change: str | None = None,
                 status: int | None = None) -> str:
    """Scripting rule: one JSON subtree of the real response changes; the request must match the method, the path and
    the full query again (the rule's own match is already exact, step 8 live check); a missing path or another JSON type
    leaves the response unchanged with the reason in X-QA-Mock-Skip."""
    from scripts import mock_payloads
    parts = urlsplit(url)
    from urllib.parse import parse_qsl
    queries = dict(parse_qsl(parts.query, keep_blank_values=True))
    tokens = mock_payloads.tokens(pointer)
    if not tokens:
        raise HarnessError("--pointer names a subtree of the response (e.g. /data/items), never the whole document")
    lines = [
        "function qaType(v) { if (v === null) return \"null\"; if (Array.isArray(v)) return \"array\"; return typeof v; }",
        "function qaSkip(response, why) { response.headers[" + json.dumps(SKIP_MARK) + "] = why; return response; }",
        "async function onResponse(context, url, request, response) {",
        f"  const want = {json.dumps(queries, sort_keys=True)};",
        "  const got = request.queries || {};",
        f"  if (request.method !== {json.dumps(method)} || request.path !== {json.dumps(parts.path or '/')}) {{ return response; }}",
        "  const gotKeys = Object.keys(got).sort(); const wantKeys = Object.keys(want).sort();",
        "  if (JSON.stringify(gotKeys) !== JSON.stringify(wantKeys)) { return response; }",
        "  for (const k of wantKeys) { if (String(got[k]) !== want[k]) { return response; } }",
        "  let body = response.body;",
        "  if (typeof body === \"string\") { try { body = JSON.parse(body); } catch (e) { return qaSkip(response, \"not JSON\"); } }",
        "  if (body === null || typeof body !== \"object\") { return qaSkip(response, \"not JSON\"); }",
        f"  const path = {json.dumps(tokens)};",
        "  let parent = body;",
        "  for (let i = 0; i < path.length - 1; i++) {",
        "    if (parent === null || typeof parent !== \"object\" || !(path[i] in parent)) { return qaSkip(response, \"path missing\"); }",
        "    parent = parent[path[i]];",
        "  }",
        "  if (parent === null || typeof parent !== \"object\") { return qaSkip(response, \"path missing\"); }",
        "  const last = Array.isArray(parent) ? Number(path[path.length - 1]) : path[path.length - 1];",
        "  const exists = last in parent;",
        f"  const shapeChange = {json.dumps(bool(shape_change))};",
    ]
    if op == "remove":
        lines += ["  if (!exists) { return qaSkip(response, \"path missing\"); }",
                  "  if (Array.isArray(parent)) { parent.splice(last, 1); } else { delete parent[last]; }"]
    else:
        lines += [f"  const value = {json.dumps(value)};",
                  "  if (!exists && !shapeChange) { return qaSkip(response, \"path missing\"); }",
                  "  if (exists && !shapeChange && qaType(parent[last]) !== qaType(value)) { return qaSkip(response, \"type differs\"); }",
                  "  parent[last] = value;"]
    lines += [*([f"  response.statusCode = {int(status)};"] if status else []),
              "  response.body = body;",
              f"  response.headers[{json.dumps(MARK)}] = {json.dumps(name)};",
              "  return response;",
              "}"]
    return "\n".join(lines) + "\n"


# --- operations -----------------------------------------------------------------------------------

def _ensure_tool(client, record: dict, tool: str) -> None:
    """Switch the rule's tool on; the state before is recorded once per run and restored at cleanup."""
    states = _tool_states(client)
    entry = record["tools"].get(tool)
    if entry is None:
        entry = {"before": states.get(tool, False), "recorded_at": iso(), "restored_at": None}
        record["tools"][tool] = entry
    if not states.get(tool, False):
        _call(client, "toggle_tool", {"tool": tool, "enabled": True})
        entry.setdefault("enabled_at", iso())


def _network_conditions(client) -> list[dict]:
    answer = _call(client, "list_network_conditions")
    data = answer.get("data") or {}
    return list(data.get("network_conditions") or []) if isinstance(data, dict) else []


def _other_active_condition(client, name: str) -> str | None:
    """Proxyman keeps one network condition active at a time (step 8 live check)."""
    active = [c for c in _network_conditions(client) if c.get("isEnabled") and c.get("name") != name]
    return active[0].get("name") if active else None


def add(run_dir: Path, scenario: str, kind: str, url: str, by: str, method: str = "ANY", status: int | None = None,
        body_file: str | None = None, case: str | None = None, root: Path = ROOT, mcp_factory=None, *,
        cases: list[str] | None = None, pointer: str | None = None, op: str = "set", value: str | None = None,
        shape_change: str | None = None, delay_ms: int | None = None, profile: str | None = None,
        enabled: bool | None = None) -> dict:
    from scripts import mock_payloads, state
    run_dir = Path(run_dir).resolve()
    run = _run(run_dir, root)
    _require_consent(run)
    if kind not in KINDS:
        raise HarnessError(f"--kind is one of {', '.join(KINDS)}")
    method = (method or "ANY").upper()
    if method not in METHODS:
        raise HarnessError(f"--method is one of {', '.join(sorted(METHODS))}")
    if kind in {"status", "once"} and not status:
        raise HarnessError(f"--kind {kind} needs --status (e.g. 500)")
    if status is not None and not 100 <= int(status) <= 599:
        raise HarnessError("--status is an HTTP status code between 100 and 599")
    if kind == "map":
        status = status or 200
    url = exact_url(url, method) if kind in EXACT_KINDS else check_url(url)
    cases = sorted({c for c in [*(cases or []), *([case] if case else [])] if c})
    for case_id in cases:
        if not re.fullmatch(r"L-[0-9a-f]{6,12}", case_id):
            raise HarnessError(f"--case {case_id!r}: a local case ID L-<hex>")
    parsed_value = None
    if kind == "patch":
        if not pointer:
            raise HarnessError("--kind patch needs --pointer (the JSON subtree to change, e.g. /data/items) and --op set|remove")
        if op not in mock_payloads.OPS:
            raise HarnessError("--op is set or remove")
        mock_payloads.tokens(pointer)
        if op == "set":
            if value is None:
                raise HarnessError("--op set needs --value with the new JSON value (e.g. [] or \"\" or 0)")
            parsed_value = mock_payloads.parse_value(value)
    if kind == "delay" and (not delay_ms or not 100 <= int(delay_ms) <= MAX_DELAY_MS):
        raise HarnessError(f"--kind delay needs --delay-ms between 100 and {MAX_DELAY_MS}")
    if kind == "network":
        if profile not in PROFILES:
            raise HarnessError(f"--kind network needs --profile, one of {', '.join(PROFILES)}")
        if urlsplit(url if "://" in url else f"https://{url}").path not in {"", "/"}:
            raise HarnessError("--kind network throttles a whole host (Proxyman keeps only the host of the URL): give "
                               "https://<host> without a path")
    name = rule_name(run["run_id"], scenario)
    tool, rule_type, create = KINDS[kind]
    body = _body(run_dir, body_file, kind, int(status or 0)) if kind in {"status", "once", "map"} or \
        (kind == "delay" and status) else None
    on = enabled if enabled is not None else not cases  # a case's rule waits for its case (isolation of the phones)
    with state.locked(run_dir):
        record = load_record(run_dir)
        if _open_rule(record, name):
            raise HarnessError(f"{name} already exists in this run; switch it with rule on|off or remove it first")
        with _client(mcp_factory) as client:
            if any(r.get("name") == name for r in _rules(client)):
                raise HarnessError(f"Proxyman already has a rule named {name} that this run did not record; remove it in "
                                   "Proxyman or choose another scenario name")
            if kind == "network" and on:
                other = _other_active_condition(client, name)
                if other:
                    raise HarnessError(f"The network condition {other} is active and Proxyman keeps one at a time: switch "
                                       "it off first, or add this rule with --case (created off)")
            _ensure_tool(client, record, tool)
            _save(run_dir, record)  # the tool state before is kept even when the creation fails
            if kind == "block":
                args = {"name": name, "url": url, "action": "block", "method": method, "include_paths": True}
            elif kind in {"status", "map"}:
                args = {"name": name, "url": url, "method": method, "status_code": int(status), "response_body": body,
                        "content_type": "application/json", "include_paths": False}
            elif kind == "network":
                args = {"name": name, "url": url, "profile": profile, "system_wide": False}
            else:
                script = (once_script(name, int(status), body) if kind == "once" else
                          delay_script(name, int(delay_ms), status, body) if kind == "delay" else
                          patch_script(name, url, method, pointer, op, parsed_value, shape_change, status))
                args = {"name": name, "url": url, "method": method, "include_paths": False, "enable_request": False,
                        "enable_response": True, "script_content": script}
            answer = _call(client, create, args)
            found = next((r for r in _rules(client) if r.get("name") == name), None)
            if found is None:
                raise HarnessError(f"Proxyman did not list {name} after creating it: {(answer.get('text') or '')[:200]}")
            rule_id = found.get("id") or (RULE_ID.search(answer.get("text") or "") or [None, None])[1]
            if not on:
                _call(client, "toggle_rule", {"id": rule_id, "rule_type": rule_type, "enabled": False})
                found = next((r for r in _rules(client) if r.get("id") == rule_id), found)
        entry = {"name": name, "scenario": scenario, "kind": kind, "id": rule_id, "rule_type": rule_type, "tool": tool,
                 "url": url, "method": method, "status_code": status, "body_file": body_file,
                 "case": cases[0] if cases else None, "cases": cases, "created_at": iso(), "created_by": by,
                 "enabled": bool(found.get("isEnabled", on)), "deleted_at": None,
                 "history": [{"at": iso(), "action": "created", "by": by}]
                 + ([] if on else [{"at": iso(), "action": "off", "by": by}])}
        if kind == "patch":
            entry["change"] = {"pointer": pointer, "op": op, **({"value": parsed_value} if op == "set" else {}),
                               **({"shape_change": shape_change} if shape_change else {})}
        if kind == "delay":
            entry["delay_ms"] = int(delay_ms)
        if kind == "network":
            entry["profile"] = profile
        if kind == "once":
            entry["generation"] = 0
        if body_file and kind == "map":
            meta = (Path(run_dir) / body_file).with_suffix(".meta.json")
            entry["payload_meta"] = meta.relative_to(run_dir).as_posix() if meta.is_file() else None
        entry["data_mode"] = data_mode(entry)
        record["rules"].append(entry)
        _save(run_dir, record)
    return entry


FRONT_EXECUTORS = {"exec-ios": "ios", "exec-android": "android"}
LIVE_BATCH = {"ordered", "running"}


def executor_may_switch(run: dict, entry: dict, by: str) -> None:
    """A phone executor switches a case's rule only inside its own ordered or running batch with a case of the rule, and
    never while a batch of the other phone holds the rule: a rule acts on every phone. The step 8 demo: the tester's
    "try again" in a pane re-ran a finished mock batch beside the other phone's mock batch; the other executor switched
    the rule off in the middle of its cases."""
    platform = FRONT_EXECUTORS.get(by)
    cases = set(rule_cases(entry))
    if platform is None or not cases:
        return
    live = [b for b in run.get("batches", []) if b.get("status") in LIVE_BATCH and cases & set(b.get("cases") or [])]
    others = [b for b in live if b["platform"] != platform]
    if others:
        raise HarnessError(f"{entry['name']} serves the batch {others[0]['id']} on the other phone ({others[0]['status']}): "
                           "do not switch it; stop the case and report it in the result (rules act on every phone)")
    if not any(b["platform"] == platform for b in live):
        raise HarnessError(f"{entry['name']} belongs to {', '.join(sorted(cases))} and {by} has no ordered or running batch "
                           "with them: a finished batch runs again only through a new order (the superagent's python3 "
                           "qa.py exec plan <run> --repeat), so the queue keeps the phones apart")


def toggle(run_dir: Path, scenario: str, enabled: bool, by: str, root: Path = ROOT, mcp_factory=None) -> dict:
    from scripts import state
    run_dir = Path(run_dir).resolve()
    run = _run(run_dir, root)
    name = rule_name(run["run_id"], scenario)
    with state.locked(run_dir):
        record = load_record(run_dir)
        entry = _open_rule(record, name)
        if entry is None:
            raise HarnessError(f"{name} is not a rule of this run (python3 qa.py proxy rule list <run>)")
        executor_may_switch(run, entry, by)
        with _client(mcp_factory) as client:
            if enabled:
                if entry["kind"] == "network":
                    other = _other_active_condition(client, name)
                    if other:
                        raise HarnessError(f"The network condition {other} is active and Proxyman keeps one at a time: "
                                           "switch it off first")
                _ensure_tool(client, record, entry["tool"])
                if entry["kind"] == "once":  # a new sharedState key re-arms the one-time error (one retry of a case)
                    entry["generation"] = int(entry.get("generation") or 0) + 1
                    body = _body(run_dir, entry.get("body_file"), "once", int(entry["status_code"]))
                    _call(client, "update_scripting_rule", {"id": entry["id"], "script_content": once_script(
                        name, int(entry["status_code"]), body, entry["generation"])})
            _call(client, "toggle_rule", {"id": entry["id"], "rule_type": entry["rule_type"], "enabled": bool(enabled)})
            found = next((r for r in _rules(client) if r.get("id") == entry["id"]), None)
        if found is None:
            raise HarnessError(f"{name} is no longer in Proxyman; remove it from the run with rule remove")
        if "isEnabled" in found and bool(found["isEnabled"]) != bool(enabled):
            raise HarnessError(f"{name} reads {'on' if found['isEnabled'] else 'off'} after switching it "
                               f"{'on' if enabled else 'off'}")
        entry["enabled"] = bool(enabled)
        entry["history"].append({"at": iso(), "action": "on" if enabled else "off", "by": by})
        _save(run_dir, record)
    return entry


def quiesce(run_dir: Path, keep_cases: set[str] | list[str], by: str, root: Path = ROOT, mcp_factory=None) -> dict:
    """Before an order: every rule of other cases is off, so a case of this batch never meets another case's mock (the
    rules act on the traffic of every phone). Rules of the run itself (no case) stay as they are."""
    from scripts import state
    run_dir = Path(run_dir).resolve()
    keep = set(keep_cases)
    switched, problems = [], []
    record = load_record(run_dir)
    stray = [r for r in record["rules"] if not r.get("deleted_at") and r.get("enabled") and rule_cases(r)
             and not keep & set(rule_cases(r))]
    if not stray:
        return {"switched_off": [], "problems": []}
    with state.locked(run_dir):
        record = load_record(run_dir)
        try:
            with _client(mcp_factory) as client:
                for entry in [r for r in record["rules"] if r["name"] in {s["name"] for s in stray} and not r.get("deleted_at")]:
                    _call(client, "toggle_rule", {"id": entry["id"], "rule_type": entry["rule_type"], "enabled": False})
                    entry["enabled"] = False
                    entry["history"].append({"at": iso(), "action": "off", "by": by})
                    switched.append(entry["name"])
        except Exception as exc:  # noqa: BLE001 - Proxyman not running: the order says so, the executor checks
            problems.append(f"could not switch off {', '.join(s['name'] for s in stray)} ({str(exc)[:120]})")
        _save(run_dir, record)
    return {"switched_off": switched, "problems": problems}


def _delete(client, entry: dict, by: str) -> bool:
    answer = client.call("delete_rule", {"id": entry["id"], "rule_type": entry["rule_type"]})
    gone = not any(r.get("id") == entry["id"] or r.get("name") == entry["name"] for r in _rules(client))
    if gone:
        entry.update(deleted_at=iso(), enabled=False)
        entry["history"].append({"at": iso(), "action": "deleted", "by": by})
    elif _answer_error(answer):
        entry.setdefault("errors", []).append(_answer_error(answer))
    return gone


def remove(run_dir: Path, scenario: str, by: str, root: Path = ROOT, mcp_factory=None) -> dict:
    from scripts import state
    run_dir = Path(run_dir).resolve()
    run = _run(run_dir, root)
    name = rule_name(run["run_id"], scenario)
    with state.locked(run_dir):
        record = load_record(run_dir)
        entry = _open_rule(record, name)
        if entry is None:
            raise HarnessError(f"{name} is not an open rule of this run")
        with _client(mcp_factory) as client:
            gone = _delete(client, entry, by)
        _save(run_dir, record)
    if not gone:
        raise HarnessError(f"{name} is still in Proxyman after delete_rule; delete it in Proxyman and run rule cleanup")
    return entry


def _ssl_list(client) -> dict[str, bool]:
    """Include list of SSL proxying: domain -> enabled. The tool answers text only ("  [✓] api.example.com")."""
    text = _call(client, "get_ssl_proxying_list").get("text") or ""
    found, section = {}, None
    for line in text.splitlines():
        if line.lower().startswith("include list"):
            section = "include"
        elif line.lower().startswith("exclude list"):
            section = "exclude"
        match = SSL_LINE.match(line)
        if match and section == "include":
            found[match.group(2)] = match.group(1) in {"✓", "x", "X", "✔"}
    return found


def ssl_add(run_dir: Path, domain: str, by: str, root: Path = ROOT, mcp_factory=None) -> dict:
    from scripts import state
    run_dir = Path(run_dir).resolve()
    _require_consent(_run(run_dir, root))
    domain = (domain or "").strip().lower()
    if not re.fullmatch(r"(\*\.)?[a-z0-9-]+(\.[a-z0-9-]+)+(:\d+)?", domain):
        raise HarnessError(f"{domain!r} is not a domain (api.example.com or *.example.com)")
    with state.locked(run_dir):
        record = load_record(run_dir)
        entry = next((s for s in record["ssl"] if s["domain"] == domain and not s.get("restored_at")), None)
        with _client(mcp_factory) as client:
            listed = _ssl_list(client)
            before = "absent" if domain not in listed else ("enabled" if listed[domain] else "disabled")
            if before == "absent":
                _call(client, "enable_ssl_proxying", {"domain": domain})
            elif before == "disabled":
                _call(client, "toggle_ssl_proxying_domain", {"domain": domain, "enabled": True})
            after = _ssl_list(client).get(domain)
        if not after:
            raise HarnessError(f"SSL proxying for {domain} is not on after enabling it")
        if entry is None:
            entry = {"domain": domain, "before": before, "set_at": iso(), "set_by": by, "restored_at": None}
            record["ssl"].append(entry)
        _save(run_dir, record)
    return entry


def _other_runs_use(rules: list[dict], run_id: str, rule_type: str) -> list[str]:
    return sorted({r.get("name", "") for r in rules if str(r.get("name", "")).startswith("qa-")
                   and not str(r.get("name", "")).startswith(f"qa-{run_id}") and r.get("type") == rule_type})


def cleanup(run_dir: Path, by: str, root: Path = ROOT, mcp_factory=None) -> dict:
    """Gate 12: delete the run's rules (recorded and any qa-<run_id>-* left in Proxyman), restore tools and SSL domains,
    read Proxyman back. Leftovers are listed for the tester, never hidden."""
    from scripts import state
    run_dir = Path(run_dir).resolve()
    run = _run(run_dir, root)
    prefix = f"qa-{run['run_id']}"
    deleted, restored, left = [], [], []
    with state.locked(run_dir):
        record = load_record(run_dir)
        try:
            with _client(mcp_factory) as client:
                for entry in [r for r in record["rules"] if not r.get("deleted_at")]:
                    if _delete(client, entry, by):
                        deleted.append(entry["name"])
                    else:
                        left.append(f"delete Proxyman rule {entry['name']}")
                recorded = {r["id"] for r in record["rules"]}
                for rule in _rules(client):  # rules named for the run but never recorded (created through MCP before 0.5.10)
                    if str(rule.get("name", "")).startswith(prefix) and rule.get("id") not in recorded:
                        answer = client.call("delete_rule", {"id": rule.get("id"),
                                                             "rule_type": rule.get("type") or rule.get("rule_type")})
                        if _answer_error(answer):
                            left.append(f"delete Proxyman rule {rule.get('name')}")
                        else:
                            deleted.append(rule.get("name"))
                rules = _rules(client) if record["tools"] else []
                states = _tool_states(client) if record["tools"] else {}
                for tool, entry in record["tools"].items():
                    if entry.get("restored_at") or entry["before"] or not states.get(tool, False):
                        entry["restored_at"] = entry.get("restored_at") or iso()
                        continue
                    rule_type = next((k[1] for k in KINDS.values() if k[0] == tool), tool)
                    others = _other_runs_use(rules, run["run_id"], rule_type)
                    if others:
                        left.append(f"Proxyman tool {tool} left on: rules of other runs use it ({', '.join(others[:3])})")
                        continue
                    _call(client, "toggle_tool", {"tool": tool, "enabled": False})
                    entry["restored_at"] = iso()
                    restored.append(f"tool {tool} off")
                listed = _ssl_list(client) if record["ssl"] else {}
                for entry in [s for s in record["ssl"] if not s.get("restored_at")]:
                    domain = entry["domain"]
                    if entry["before"] == "absent" and domain in listed:
                        _call(client, "disable_ssl_proxying", {"domain": domain, "list": "include"})
                    elif entry["before"] == "disabled" and listed.get(domain):
                        _call(client, "toggle_ssl_proxying_domain", {"domain": domain, "enabled": False})
                    entry["restored_at"] = iso()
                    restored.append(f"SSL proxying {domain} back to {entry['before']}")
                after = _ssl_list(client) if record["ssl"] else {}
                for entry in record["ssl"]:
                    now = "absent" if entry["domain"] not in after else ("enabled" if after[entry["domain"]] else "disabled")
                    if now != entry["before"]:
                        entry["restored_at"] = None
                        left.append(f"SSL proxying {entry['domain']} reads {now}, it was {entry['before']} before the run")
        except HarnessError as exc:
            left.append(f"Proxyman cleanup incomplete ({exc}); check rules named {prefix}-*, tools and SSL domains")
        except Exception as exc:  # noqa: BLE001 - Proxyman not running: reported, never raised (stop must go on)
            left.append(f"Proxyman unavailable ({exc}); check rules named {prefix}-*, tools and SSL domains")
        record["cleanup"] = {"at": iso(), "by": by, "deleted": deleted, "restored": restored, "left": left}
        if record["rules"] or record["tools"] or record["ssl"] or deleted:
            _save(run_dir, record)
    return {"status": "ok" if not left else "partial", "deleted": deleted, "restored": restored, "left": left}


def check(run_dir: Path, root: Path = ROOT, mcp_factory=None) -> list[str]:
    """Gate 12 without changing anything: open rules, tools and SSL domains not restored, qa-<run_id>-* rules in Proxyman."""
    run_dir = Path(run_dir)
    run = _run(run_dir, root)
    record = load_record(run_dir)
    problems = [f"Proxyman rule {r['name']} not deleted" for r in record["rules"] if not r.get("deleted_at")]
    problems += [f"Proxyman tool {t} not restored (off before the run)" for t, e in record["tools"].items()
                 if not e["before"] and not e.get("restored_at")]
    problems += [f"SSL proxying {s['domain']} not restored ({s['before']} before the run)" for s in record["ssl"]
                 if not s.get("restored_at")]
    prefix = f"qa-{run['run_id']}"
    try:
        with _client(mcp_factory) as client:
            problems += [f"delete Proxyman rule {r.get('name')}" for r in _rules(client)
                         if str(r.get("name", "")).startswith(prefix) and f"Proxyman rule {r.get('name')} not deleted" not in problems]
    except Exception as exc:  # noqa: BLE001 - Proxyman not running: the tester checks by hand
        problems.append(f"Proxyman unavailable ({exc}): check Proxyman for rules named {prefix}-*, tools and SSL domains")
    return problems


def listing(run_dir: Path, root: Path = ROOT) -> dict:
    record = load_record(run_dir)
    keys = ("name", "kind", "url", "method", "status_code", "cases", "enabled", "data_mode", "change", "delay_ms", "profile",
            "deleted_at")
    return {"rules": [{k: r.get(k) for k in keys if r.get(k) is not None or k in {"enabled", "deleted_at"}}
                      for r in record["rules"]], "tools": record["tools"], "ssl": record["ssl"],
            "cleanup": record.get("cleanup")}


def _flow_time(flow: dict) -> float | None:
    value = flow.get("startTime")
    return float(value) if isinstance(value, (int, float)) else None


def _headers(detail: dict) -> dict[str, str]:
    """Response headers of a flow detail: a list of {key, value} (step 8 live check) or a mapping."""
    raw = detail.get("responseHeaders") or {}
    if isinstance(raw, dict):
        return {str(k).lower(): str(v) for k, v in raw.items()}
    return {str(h.get("key", "")).lower(): str(h.get("value", "")) for h in raw if isinstance(h, dict)}


def _body_value(client, flow_id: str, pointer: str):
    """The value at the pointer in the body Proxyman recorded (the changed response; step 8 live check)."""
    from scripts import mock_payloads
    answer = client.call("query_flow_body", {"flow_id": flow_id, "jq": mock_payloads.jq_path(pointer)})
    results = ((answer.get("data") or {}).get("results") if isinstance(answer.get("data"), dict) else None) or []
    if _answer_error(answer) or not results:
        return "absent"
    try:
        return json.loads(results[0])
    except (TypeError, ValueError):
        return results[0]


def _on_windows(entry: dict) -> list[tuple[float, float | None]]:
    """When the rule was on, from its history (a network condition names no rule in the flow detail)."""
    windows, start = [], None
    for item in entry.get("history") or []:
        at = parse_iso(item["at"]).timestamp()
        if item["action"] in {"created", "on"} and start is None:
            start = at
        elif item["action"] in {"off", "deleted"} and start is not None:
            windows.append((start, at))
            start = None
    if start is not None:
        windows.append((start, None))
    return windows


def proof(run_dir: Path, scenario: str, case: str, platform: str, start: str | None = None, end: str | None = None,
          root: Path = ROOT, mcp_factory=None) -> dict:
    """Gate 6: flows of the case window that the rule handled, from get_flow_detail's debuggingTools (D2)."""
    run_dir = Path(run_dir).resolve()
    if not re.fullmatch(r"L-[0-9a-f]{6,12}", case or ""):
        raise HarnessError("proof needs a local case ID L-<hex>")
    run = _run(run_dir, root)
    name = rule_name(run["run_id"], scenario)
    record = load_record(run_dir)
    entry = next((r for r in record["rules"] if r["name"] == name), None)
    if entry is None:
        raise HarnessError(f"{name} is not a rule of this run")
    since = parse_iso(start).timestamp() - 5 if start else None
    until = parse_iso(end).timestamp() + 5 if end else None
    handled = []
    kind = entry["kind"]
    with _client(mcp_factory) as client:
        if kind == "network":
            host = urlsplit(entry["url"] if "://" in entry["url"] else f"https://{entry['url']}").hostname
            pattern = f"*://{host}/*"
        else:
            pattern = entry["url"] if entry["url"].endswith("*") else entry["url"] + "*"  # query strings too
        answer = _call(client, "filter_flows", {"key": "url", "matching": "wildcard", "value": pattern})
        flows = (answer.get("data") or {}).get("flows") or []
        windows = _on_windows(entry) if kind == "network" else []
        for flow in flows:
            at = _flow_time(flow)
            if at is not None and ((since and at < since) or (until and at > until)):
                continue
            item = {"flow_id": str(flow.get("id")), "method": flow.get("method"), "host": flow.get("host"),
                    "path": str(flow.get("path") or "").split("?", 1)[0], "status": flow.get("statusCode"),
                    "at": iso_from_epoch(at)}
            if kind == "network":  # no rule in the flow detail: the flows of the host while the rule was on
                if at is None or not any(a <= at and (b is None or at <= b) for a, b in windows):
                    continue
                item.update(tool="Network Conditions", duration_ms=flow.get("duration"))
                handled.append(item)
            else:
                detail = _call(client, "get_flow_detail", {"flow_id": str(flow.get("id"))}).get("data") or {}
                body = detail.get("flowDetail") or detail
                tools = (body.get("summary") or {}).get("debuggingTools") or []
                mine = [t for t in tools if t.get("ruleName") == name]
                if not mine:
                    continue
                item["tool"] = mine[0].get("toolName")  # notes are left out: they hold local paths (Map from: /Users/...)
                if kind in {"patch", "delay", "once"}:
                    headers = _headers(body)
                    item["mark"] = headers.get(MARK.lower())
                    if headers.get(SKIP_MARK.lower()):
                        item["skipped"] = headers[SKIP_MARK.lower()]
                if kind == "patch" and item.get("mark") == name and (entry.get("change") or {}).get("op") == "set":
                    item["value_seen"] = _body_value(client, item["flow_id"], entry["change"]["pointer"]) == entry["change"]["value"]
                handled.append(item)
            if len(handled) >= PROOF_FLOWS:
                break
    expected = entry.get("status_code") or (999 if kind == "block" else None)
    if kind == "patch":
        effect = any(f.get("mark") == name and f.get("value_seen", True) for f in handled)
    elif kind in {"delay", "once"}:
        effect = any(f.get("mark") == name and (not expected or f["status"] == expected) for f in handled)
    elif expected:
        effect = any(f["status"] == expected for f in handled)
    else:
        effect = bool(handled)
    result = {"schema_version": 2, "rule": name, "kind": kind, "data_mode": data_mode(entry), "case": case,
              "platform": platform, "rule_cases": rule_cases(entry), "window": {"start": start, "end": end},
              "checked_at": iso(), "flows": handled, "effect_seen": effect,
              **({"change": entry["change"]} if entry.get("change") else {}),
              **({"profile": entry["profile"]} if entry.get("profile") else {}),
              **({"delay_ms": entry["delay_ms"]} if entry.get("delay_ms") else {}),
              **({"payload_meta": entry["payload_meta"]} if entry.get("payload_meta") else {})}
    target = run_dir / "proxy" / f"{case}-{platform}-{scenario}-rule-proof.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(target, result)
    result["path"] = target.relative_to(run_dir).as_posix()
    return result


def iso_from_epoch(value: float | None) -> str | None:
    if value is None:
        return None
    from datetime import datetime, timezone
    return datetime.fromtimestamp(value, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- flows and payloads ---------------------------------------------------------------------------

def _host_ok(host: str, root: Path) -> str:
    from scripts import profile as profile_mod
    from scripts.api_client import PRODUCTION
    host = (host or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", host):
        raise HarnessError(f"{host!r} is not a host name (api.example.com)")
    data = profile_mod.load(root)
    if profile_mod.is_production_host(host, [*PRODUCTION, *(data.get("production_markers") or [])]):
        raise HarnessError(f"{host} is a production host (rule 8)")
    return host


def flows(run_dir: Path, host: str, path: str | None = None, method: str | None = None, limit: int = 20,
          root: Path = ROOT, mcp_factory=None) -> dict:
    """Captured requests of one host, newest first: what a map or patch rule copies (the exact URL with the app's query)
    and what a payload starts from (the flow ID). Only these fields, secrets in the URL redacted (rules 51 and 64)."""
    from scripts import profile as profile_mod
    from scripts import sanitize
    _run(Path(run_dir), root)
    host = _host_ok(host, root)
    rules = sanitize.rules_from_profile(profile_mod.load(root))
    filters = [{"key": "host", "matching": "equal", "value": host}]
    if path:
        filters.append({"key": "url", "matching": "contains", "value": path})
    if method:
        filters.append({"key": "method", "matching": "equal", "value": method.upper()})
    with _client(mcp_factory) as client:
        answer = _call(client, "filter_flows", {"filters": filters, "combination": "and", "limit": max(1, min(int(limit), 50))})
    out = []
    for flow in ((answer.get("data") or {}).get("flows") or [])[:limit]:
        url = flow.get("url") or f"https://{flow.get('host')}{flow.get('path') or ''}"
        out.append({"flow_id": str(flow.get("id")), "method": flow.get("method"),
                    "url": sanitize.sanitize(str(url), rules),
                    "status": flow.get("statusCode"), "at": iso_from_epoch(_flow_time(flow))})
    return {"host": host, "flows": out}


def payload(run_dir: Path, scenario: str, flow_id: str, op: str, pointer: str, value: str | None, by: str,
            shape_change: str | None = None, root: Path = ROOT, mcp_factory=None) -> dict:
    """payloads/mocked/<scenario>.json from a captured flow with one subtree changed (no API module: brief section 10)."""
    from scripts import account_mask, mock_payloads
    from scripts import profile as profile_mod
    from scripts.api_client import DEFAULT_REDACT
    run_dir = Path(run_dir).resolve()
    _run(run_dir, root)
    mock_payloads.scenario_ok(scenario)
    parsed = mock_payloads.parse_value(value) if op == "set" else None
    if op == "set" and value is None:
        raise HarnessError("--op set needs --value with the new JSON value")
    data = profile_mod.load(root)
    work = Path(tempfile.mkdtemp(prefix="qa-payload-"))
    try:
        with _client(mcp_factory) as client:
            detail = _call(client, "get_flow_detail", {"flow_id": str(flow_id)}).get("data") or {}
            flow = (detail.get("flowDetail") or detail).get("flow") or {}
            host = _host_ok(str(flow.get("host") or ""), root)
            target = work / "base.json"
            _call(client, "save_flow_body", {"flow_id": str(flow_id), "path": str(target), "side": "response"})
        if not target.is_file():
            raise HarnessError(f"Proxyman did not save the body of flow {flow_id}")
        try:
            base = json.loads(target.read_text(encoding="utf-8"))
        except ValueError:
            raise HarnessError(f"the response of flow {flow_id} is not JSON: a map rule needs a JSON body") from None
        source = {"kind": "proxyman", "method": flow.get("method"), "host": host,
                  "path": str(flow.get("path") or "").split("?", 1)[0], "flow_id": str(flow_id), "status": flow.get("statusCode")}
        redact_keys = (data.get("api") or {}).get("redact_keys") or DEFAULT_REDACT
        written = mock_payloads.derive(run_dir, scenario, base, op, pointer, parsed, shape_change, source, redact_keys,
                                       account_mask.load(root), writer=f"proxy payload ({by})")
    finally:
        shutil.rmtree(work, ignore_errors=True)  # the real body never stays on disk outside Proxyman
    return written


# --- command line ---------------------------------------------------------------------------------

def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    from scripts import run_folder
    parser = argparse.ArgumentParser(prog="qa.py proxy", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="group", required=True)
    rule = sub.add_parser("rule").add_subparsers(dest="op", required=True)
    o = rule.add_parser("add"); o.add_argument("run"); o.add_argument("--scenario", required=True)
    o.add_argument("--kind", required=True, choices=sorted(KINDS)); o.add_argument("--url", required=True)
    o.add_argument("--method", default="ANY"); o.add_argument("--status", type=int); o.add_argument("--body-file")
    o.add_argument("--case", action="append", default=[]); o.add_argument("--by", required=True)
    o.add_argument("--pointer"); o.add_argument("--op", dest="change_op", default="set", choices=["set", "remove"])
    o.add_argument("--value"); o.add_argument("--shape-change"); o.add_argument("--delay-ms", type=int)
    o.add_argument("--profile", choices=PROFILES); o.add_argument("--on", action="store_true")
    for name in ("on", "off", "remove"):
        o = rule.add_parser(name); o.add_argument("run"); o.add_argument("--scenario", required=True)
        o.add_argument("--by", required=True)
    for name in ("list", "check"):
        o = rule.add_parser(name); o.add_argument("run")
    o = rule.add_parser("cleanup"); o.add_argument("run"); o.add_argument("--by", default="superagent")
    o = rule.add_parser("proof"); o.add_argument("run"); o.add_argument("--scenario", required=True)
    o.add_argument("--case", required=True); o.add_argument("--platform", required=True)
    o.add_argument("--start"); o.add_argument("--end")
    ssl = sub.add_parser("ssl").add_subparsers(dest="op", required=True)
    o = ssl.add_parser("add"); o.add_argument("run"); o.add_argument("domain"); o.add_argument("--by", required=True)
    o = sub.add_parser("flows"); o.add_argument("run"); o.add_argument("--host", required=True); o.add_argument("--path")
    o.add_argument("--method"); o.add_argument("--limit", type=int, default=20)
    o = sub.add_parser("payload"); o.add_argument("run"); o.add_argument("--scenario", required=True)
    o.add_argument("--flow", required=True); o.add_argument("--pointer", required=True)
    o.add_argument("--op", dest="change_op", default="set", choices=["set", "remove"]); o.add_argument("--value")
    o.add_argument("--shape-change"); o.add_argument("--by", required=True)
    args = parser.parse_args(argv)
    try:
        run_dir = run_folder.resolve_run(root, args.run)
        if args.group == "ssl":
            out = ssl_add(run_dir, args.domain, args.by, root)
        elif args.group == "flows":
            out = flows(run_dir, args.host, args.path, args.method, args.limit, root)
        elif args.group == "payload":
            out = payload(run_dir, args.scenario, args.flow, args.change_op, args.pointer, args.value, args.by,
                          args.shape_change, root)
        elif args.op == "add":
            out = add(run_dir, args.scenario, args.kind, args.url, args.by, args.method, args.status, args.body_file,
                      None, root, cases=args.case, pointer=args.pointer, op=args.change_op, value=args.value,
                      shape_change=args.shape_change, delay_ms=args.delay_ms, profile=args.profile,
                      enabled=True if args.on else None)
        elif args.op in {"on", "off"}:
            out = toggle(run_dir, args.scenario, args.op == "on", args.by, root)
        elif args.op == "remove":
            out = remove(run_dir, args.scenario, args.by, root)
        elif args.op == "list":
            out = listing(run_dir, root)
        elif args.op == "check":
            problems = check(run_dir, root)
            print(json.dumps({"problems": problems}, indent=2, ensure_ascii=False))
            return 1 if problems else 0
        elif args.op == "cleanup":
            out = cleanup(run_dir, args.by, root)
        else:
            out = proof(run_dir, args.scenario, args.case, args.platform, args.start, args.end, root)
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
