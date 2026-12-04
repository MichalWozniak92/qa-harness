"""proxyman_rules.py: Proxyman rules and SSL proxying of a run, recorded and restored (brief section 10, rules 4 and 14,
gates 6 and 12; decision 2026-12-04, 0.5.10).

`python3 qa.py proxy rule|ssl ...` replaces direct Proxyman MCP writes (the first project's superagent created and
toggled rules through MCP, so nothing recorded or restored them). Everything a run changes in Proxyman goes into
`<run>/proxy/proxyman.json`:

- rules, always named `qa-<run_id>-<scenario>` and created only with the tester's consent `proxyman-rule` in run.json.
  Kinds:
  - `block`: a Block List rule (`create_blacklist`, action block): matching requests get a dropped connection
    (Proxyman shows status 999 "Dropped Connection due to Block List");
  - `status`: a Map Local rule that answers with the given status code and body (a payload file of the run, default
    `{}`) without reaching the server: the HTTP error case of a mocked frontend (rule 4);
  - `once`: a Scripting rule that answers only the first matching request with the status code and body; later ones
    pass unchanged (a one-time 5xx). The state lives in Proxyman's `sharedState` under the rule's name.
- Proxyman tools a rule needs (Block List, Map Local, Scripting) and their state before: a rule of a disabled tool
  never fires (0.5.10 probe: Block List was off), so `add` switches the tool on and cleanup switches it off again unless
  rules of another run still use it.
- SSL proxying of a domain (`ssl add`): absent, enabled or disabled before; cleanup restores it.

Proof of use (`rule proof`, gate 6): `get_flow_detail` names the rules that handled a flow in
`flowDetail.summary.debuggingTools[]` (`ruleName`, `toolName`, `notes`; D2, checked live in 0.5.10). The proof file
`proxy/<case>-<platform>-<scenario>-rule-proof.json` lists those flows (method, host, path without query, status, time)
and is the evidence of a Mocked FE case. A Scripting rule is named for every matching flow, also when it let the
response pass, so the proof keeps each flow's status: only a flow with the rule's status code shows the error.

Who: the superagent adds and removes rules and SSL domains (guard); an executor may switch a rule of its run on or off
(`rule on|off`) when its order says so, and writes proofs. Cleanup (`rule cleanup`, also called by `qa.py stop`) deletes
the run's rules, restores tools and SSL domains and reads Proxyman back.

Usage:
  python3 qa.py proxy rule add <run> --scenario <name> --kind block|status|once --url <pattern> [--method GET]
                                [--status 500] [--body-file payloads/mocked/<file>.json] [--case L-x] --by <who>
  python3 qa.py proxy rule on|off|remove <run> --scenario <name> --by <who>
  python3 qa.py proxy rule list|check|cleanup <run> [--by <who>]
  python3 qa.py proxy rule proof <run> --scenario <name> --case L-x --platform <p> [--start <iso>] [--end <iso>]
  python3 qa.py proxy ssl add <run> <domain> --by <who>
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

from scripts.common import ROOT, HarnessError, iso, parse_iso, read_json, write_json_atomic

CONSENT = "proxyman-rule"
RECORD = "proxy/proxyman.json"
SCENARIO = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
KINDS = {
    # kind: (Proxyman tool for toggle_tool, rule_type for list/toggle/delete_rule, create tool)
    "block": ("blacklist", "blacklist", "create_blacklist"),
    "status": ("map_local", "maplocal", "create_map_local"),
    "once": ("scripting", "scripting", "create_scripting_rule"),
}
METHODS = {"ANY", "GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"}
MAX_BODY = 256 * 1024
RULE_ID = re.compile(r"Rule ID:\s*(\S+)")
SSL_LINE = re.compile(r"^\s*\[(.)\]\s+(\S+)\s*$")
PROOF_FLOWS = 20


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


def _body(run_dir: Path, body_file: str | None, kind: str, status: int) -> str:
    if not body_file:
        return json.dumps({"error": f"qa {kind} {status}"}) if kind == "once" else "{}"
    path = (Path(run_dir) / body_file).resolve()
    if not path.is_relative_to(Path(run_dir).resolve()) or not path.is_file():
        raise HarnessError(f"{body_file}: the body is a file inside the run folder (payloads/mocked/<scenario>.json)")
    if path.stat().st_size > MAX_BODY:
        raise HarnessError(f"{body_file} is larger than {MAX_BODY // 1024} KB")
    return path.read_text(encoding="utf-8")


def once_script(name: str, status: int, body: str) -> str:
    """Scripting rule: the first matching response gets the status and body, later ones pass (sharedState per rule)."""
    try:
        parsed = json.loads(body)
        assign = f"response.body = {json.dumps(parsed)};"
    except ValueError:
        assign = f"response.body = {json.dumps(body)};"
    return ("async function onResponse(context, url, request, response) {\n"
            f"  if (!sharedState[{json.dumps(name)}]) {{\n"
            f"    sharedState[{json.dumps(name)}] = true;\n"
            f"    response.statusCode = {int(status)};\n"
            f"    {assign}\n"
            "  }\n"
            "  return response;\n"
            "}\n")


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


def add(run_dir: Path, scenario: str, kind: str, url: str, by: str, method: str = "ANY", status: int | None = None,
        body_file: str | None = None, case: str | None = None, root: Path = ROOT, mcp_factory=None) -> dict:
    from scripts import state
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
    url = check_url(url)
    name = rule_name(run["run_id"], scenario)
    tool, rule_type, create = KINDS[kind]
    body = _body(run_dir, body_file, kind, int(status or 0)) if kind != "block" else None
    with state.locked(run_dir):
        record = load_record(run_dir)
        if _open_rule(record, name):
            raise HarnessError(f"{name} already exists in this run; switch it with rule on|off or remove it first")
        with _client(mcp_factory) as client:
            if any(r.get("name") == name for r in _rules(client)):
                raise HarnessError(f"Proxyman already has a rule named {name} that this run did not record; remove it in "
                                   "Proxyman or choose another scenario name")
            _ensure_tool(client, record, tool)
            _save(run_dir, record)  # the tool state before is kept even when the creation fails
            if kind == "block":
                args = {"name": name, "url": url, "action": "block", "method": method, "include_paths": True}
            elif kind == "status":
                args = {"name": name, "url": url, "method": method, "status_code": int(status), "response_body": body,
                        "content_type": "application/json", "include_paths": False}
            else:
                args = {"name": name, "url": url, "method": method, "include_paths": False, "enable_request": False,
                        "enable_response": True, "script_content": once_script(name, int(status), body)}
            answer = _call(client, create, args)
            found = next((r for r in _rules(client) if r.get("name") == name), None)
            if found is None:
                raise HarnessError(f"Proxyman did not list {name} after creating it: {(answer.get('text') or '')[:200]}")
        match = RULE_ID.search(answer.get("text") or "")
        entry = {"name": name, "scenario": scenario, "kind": kind, "id": found.get("id") or (match.group(1) if match else None),
                 "rule_type": rule_type, "tool": tool, "url": url, "method": method, "status_code": status,
                 "body_file": body_file, "case": case, "created_at": iso(), "created_by": by,
                 "enabled": bool(found.get("isEnabled", True)), "deleted_at": None,
                 "history": [{"at": iso(), "action": "created", "by": by}]}
        record["rules"].append(entry)
        _save(run_dir, record)
    return entry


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
        with _client(mcp_factory) as client:
            if enabled:
                _ensure_tool(client, record, entry["tool"])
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
    return {"rules": [{k: r.get(k) for k in ("name", "kind", "url", "method", "status_code", "case", "enabled", "deleted_at")}
                      for r in record["rules"]], "tools": record["tools"], "ssl": record["ssl"],
            "cleanup": record.get("cleanup")}


def _flow_time(flow: dict) -> float | None:
    value = flow.get("startTime")
    return float(value) if isinstance(value, (int, float)) else None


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
    with _client(mcp_factory) as client:
        pattern = entry["url"] if entry["url"].endswith("*") else entry["url"] + "*"  # query strings too
        answer = _call(client, "filter_flows", {"key": "url", "matching": "wildcard", "value": pattern})
        flows = (answer.get("data") or {}).get("flows") or []
        for flow in flows:
            at = _flow_time(flow)
            if at is not None and ((since and at < since) or (until and at > until)):
                continue
            detail = _call(client, "get_flow_detail", {"flow_id": str(flow.get("id"))}).get("data") or {}
            tools = ((detail.get("flowDetail") or detail).get("summary") or {}).get("debuggingTools") or []
            mine = [t for t in tools if t.get("ruleName") == name]
            if not mine:
                continue
            handled.append({"flow_id": str(flow.get("id")), "method": flow.get("method"), "host": flow.get("host"),
                            "path": str(flow.get("path") or "").split("?", 1)[0], "status": flow.get("statusCode"),
                            "at": iso_from_epoch(at), "tool": mine[0].get("toolName"), "notes": mine[0].get("notes")})
            if len(handled) >= PROOF_FLOWS:
                break
    expected = entry.get("status_code") or (999 if entry["kind"] == "block" else None)
    result = {"schema_version": 1, "rule": name, "kind": entry["kind"], "case": case, "platform": platform,
              "window": {"start": start, "end": end}, "checked_at": iso(), "flows": handled,
              "effect_seen": any(f["status"] == expected for f in handled) if expected else bool(handled)}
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


# --- command line ---------------------------------------------------------------------------------

def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    from scripts import run_folder
    parser = argparse.ArgumentParser(prog="qa.py proxy", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="group", required=True)
    rule = sub.add_parser("rule").add_subparsers(dest="op", required=True)
    o = rule.add_parser("add"); o.add_argument("run"); o.add_argument("--scenario", required=True)
    o.add_argument("--kind", required=True, choices=sorted(KINDS)); o.add_argument("--url", required=True)
    o.add_argument("--method", default="ANY"); o.add_argument("--status", type=int); o.add_argument("--body-file")
    o.add_argument("--case"); o.add_argument("--by", required=True)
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
    args = parser.parse_args(argv)
    try:
        run_dir = run_folder.resolve_run(root, args.run)
        if args.group == "ssl":
            out = ssl_add(run_dir, args.domain, args.by, root)
        elif args.op == "add":
            out = add(run_dir, args.scenario, args.kind, args.url, args.by, args.method, args.status, args.body_file,
                      args.case, root)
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
