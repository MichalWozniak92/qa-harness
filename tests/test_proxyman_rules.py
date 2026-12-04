"""0.5.10: Proxyman rules and SSL proxying of a run through python3 qa.py proxy (rule 14, gates 6 and 12).

The fake follows the live probe of 0.5.10: a rule of a disabled tool never fires, so the tool is switched on and
restored; get_flow_detail names the rule that handled a flow in flowDetail.summary.debuggingTools."""
import json

import pytest

from scripts import guards, proxyman_rules as rules, run_control, state
from scripts.common import HarnessError


class FakeProxyman:
    def __init__(self, tools=None, ssl=None, flows=None, down=False):
        self.tools = dict({"blacklist": False, "map_local": True, "scripting": False}, **(tools or {}))
        self.rules: list[dict] = []
        self.ssl = dict(ssl or {})  # domain -> enabled (include list)
        self.flows = flows or []
        self.down = down
        self.calls: list[tuple[str, dict]] = []
        self.next_id = 1

    def __call__(self):
        return self

    def __enter__(self):
        if self.down:
            raise OSError("Proxyman is not running")
        return self

    def __exit__(self, *exc):
        return False

    def _ok(self, text="", data=None):
        return {"is_error": False, "text": text, "data": data}

    def call(self, name, arguments=None):
        arguments = arguments or {}
        self.calls.append((name, arguments))
        if name == "list_tool_status":
            return self._ok(data={"tools": [{"name": k, "is_enabled": v} for k, v in self.tools.items()]})
        if name == "toggle_tool":
            self.tools[arguments["tool"]] = arguments["enabled"]
            return self._ok(f"{arguments['tool']} is now {'enabled' if arguments['enabled'] else 'disabled'}")
        if name.startswith("create_"):
            rule_type = {"create_blacklist": "blacklist", "create_map_local": "maplocal",
                         "create_scripting_rule": "scripting"}[name]
            if rule_type == "scripting":
                self.tools["scripting"] = True  # Proxyman auto-enables Scripting (0.5.10 probe)
            rule = {"id": f"R{self.next_id}", "name": arguments["name"], "type": rule_type, "url": arguments["url"],
                    "isEnabled": True, "method": arguments.get("method", "ANY"), "args": arguments}
            self.next_id += 1
            self.rules.append(rule)
            return self._ok(f"rule created successfully\nRule ID: {rule['id']}")
        if name == "list_rules":
            return self._ok(data={"count": len(self.rules), "rules": [{k: v for k, v in r.items() if k != "args"} for r in self.rules]})
        if name == "toggle_rule":
            for rule in self.rules:
                if rule["id"] == arguments["id"]:
                    rule["isEnabled"] = arguments["enabled"]
            return self._ok("toggled")
        if name == "delete_rule":
            self.rules = [r for r in self.rules if r["id"] != arguments["id"]]
            return self._ok("deleted")
        if name == "get_ssl_proxying_list":
            lines = ["SSL Proxying: Enabled", "", f"Include List ({len(self.ssl)} items):"]
            lines += [f"  [{'✓' if on else ' '}] {domain}" for domain, on in self.ssl.items()]
            lines += ["", "Exclude List (0 items):", "  (empty)"]
            return self._ok("\n".join(lines))
        if name == "enable_ssl_proxying":
            self.ssl[arguments["domain"]] = True
            return self._ok("enabled")
        if name == "toggle_ssl_proxying_domain":
            self.ssl[arguments["domain"]] = arguments["enabled"]
            return self._ok("toggled")
        if name == "disable_ssl_proxying":
            self.ssl.pop(arguments["domain"], None)
            return self._ok("removed")
        if name == "filter_flows":
            return self._ok(data={"flows": [{k: v for k, v in f.items() if k != "tools"} for f in self.flows]})
        if name == "get_flow_detail":
            flow = next(f for f in self.flows if f["id"] == arguments["flow_id"])
            return self._ok(data={"flowDetail": {"summary": {"debuggingTools": flow.get("tools", [])}}})
        raise AssertionError(name)


@pytest.fixture
def consented(exec_run, deployed):
    state.add_consent(exec_run, "proxyman-rule", "block the consent hosts for one case", "Tester", root=deployed)
    return exec_run


def test_rules_need_the_testers_consent_and_a_named_host(exec_run, deployed):
    fake = FakeProxyman()
    with pytest.raises(HarnessError, match="consent"):
        rules.add(exec_run, "block-consent", "block", "*consent*", "superagent", root=deployed, mcp_factory=fake)
    state.add_consent(exec_run, "proxyman-rule", "one rule", "Tester", root=deployed)
    for pattern in ("*", "*.*", "http://*/x"):
        with pytest.raises(HarnessError, match="must name a host"):
            rules.add(exec_run, "block-all", "block", pattern, "superagent", root=deployed, mcp_factory=fake)
    with pytest.raises(HarnessError, match="scenario"):
        rules.add(exec_run, "Bad Name", "block", "https://api.example.com/*", "superagent", root=deployed, mcp_factory=fake)
    with pytest.raises(HarnessError, match="--status"):
        rules.add(exec_run, "orders-500", "status", "https://api.example.com/orders", "superagent", root=deployed,
                  mcp_factory=fake)
    assert fake.rules == []


def test_a_block_rule_switches_its_tool_on_and_cleanup_restores_everything(consented, deployed):
    fake = FakeProxyman(ssl={"api.example.com": True, "cdn.example.com": False})
    entry = rules.add(consented, "block-consent", "block", "*consent.example.com*", "superagent", root=deployed,
                      mcp_factory=fake)
    run_id = consented.name
    assert entry["name"] == f"qa-{run_id}-block-consent" and entry["id"] == "R1" and fake.tools["blacklist"] is True
    created = next(args for name, args in fake.calls if name == "create_blacklist")
    assert created["action"] == "block" and created["include_paths"] is True
    record = rules.load_record(consented)
    assert record["tools"]["blacklist"]["before"] is False
    rules.toggle(consented, "block-consent", False, "superagent", deployed, fake)
    assert fake.rules[0]["isEnabled"] is False
    rules.toggle(consented, "block-consent", True, "exec-ios", deployed, fake)
    assert [h["action"] for h in rules.load_record(consented)["rules"][0]["history"]] == ["created", "off", "on"]
    for domain in ("consent.example.com", "cdn.example.com", "api.example.com"):
        rules.ssl_add(consented, domain, "superagent", deployed, fake)
    assert fake.ssl == {"api.example.com": True, "cdn.example.com": True, "consent.example.com": True}
    problems = rules.check(consented, deployed, fake)
    assert any("not deleted" in p for p in problems) and any("tool blacklist" in p for p in problems)
    result = rules.cleanup(consented, "superagent", deployed, fake)
    assert result["status"] == "ok" and result["deleted"] == [entry["name"]]
    assert fake.rules == [] and fake.tools["blacklist"] is False
    assert fake.ssl == {"api.example.com": True, "cdn.example.com": False}  # absent removed, disabled again, enabled kept
    assert rules.check(consented, deployed, fake) == []


def test_status_and_once_rules_carry_the_status_and_body(consented, deployed):
    fake = FakeProxyman()
    payload = consented / "payloads/mocked/orders-500.json"
    payload.parent.mkdir(parents=True, exist_ok=True)
    payload.write_text(json.dumps({"error": "server"}))
    rules.add(consented, "orders-500", "status", "https://api.example.com/v1/orders", "superagent", method="post",
              status=500, body_file="payloads/mocked/orders-500.json", case="L-1a2b3c", root=deployed, mcp_factory=fake)
    local = next(args for name, args in fake.calls if name == "create_map_local")
    assert local["status_code"] == 500 and json.loads(local["response_body"]) == {"error": "server"} and local["method"] == "POST"
    rules.add(consented, "orders-once", "once", "https://api.example.com/v1/orders", "superagent", status=503,
              root=deployed, mcp_factory=fake)
    script = next(args for name, args in fake.calls if name == "create_scripting_rule")["script_content"]
    assert "sharedState" in script and "response.statusCode = 503" in script and "onResponse" in script
    assert rules.load_record(consented)["tools"]["scripting"]["before"] is False  # recorded before the auto-enable
    with pytest.raises(HarnessError, match="inside the run folder"):
        rules.add(consented, "bad-body", "status", "https://api.example.com/x", "superagent", status=500,
                  body_file="../../etc/passwd", root=deployed, mcp_factory=fake)
    with pytest.raises(HarnessError, match="already exists"):
        rules.add(consented, "orders-500", "status", "https://api.example.com/v1/orders", "superagent", status=500,
                  root=deployed, mcp_factory=fake)
    rules.remove(consented, "orders-500", "superagent", deployed, fake)
    assert [r["name"] for r in fake.rules] == [f"qa-{consented.name}-orders-once"]


def test_cleanup_keeps_a_tool_that_another_runs_rules_use(consented, deployed):
    fake = FakeProxyman()
    rules.add(consented, "block-a", "block", "https://a.example.com/*", "superagent", root=deployed, mcp_factory=fake)
    fake.rules.append({"id": "X", "name": "qa-20990101T000000Z-ffff-other", "type": "blacklist", "isEnabled": True})
    result = rules.cleanup(consented, "superagent", deployed, fake)
    assert fake.tools["blacklist"] is True and any("left on" in item for item in result["left"])


def test_cleanup_deletes_rules_created_through_mcp_and_reports_an_absent_proxyman(consented, deployed):
    fake = FakeProxyman()
    fake.rules.append({"id": "M1", "name": f"qa-{consented.name}-legacy", "type": "blacklist", "isEnabled": True})
    fake.rules.append({"id": "T1", "name": "tester's own rule", "type": "maplocal", "isEnabled": True})
    assert rules.check(consented, deployed, fake) == [f"delete Proxyman rule qa-{consented.name}-legacy"]
    result = rules.cleanup(consented, "superagent", deployed, fake)
    assert result["deleted"] == [f"qa-{consented.name}-legacy"] and [r["id"] for r in fake.rules] == ["T1"]
    down = rules.cleanup(consented, "superagent", deployed, FakeProxyman(down=True))
    assert down["status"] == "partial" and "unavailable" in down["left"][0]
    assert "check Proxyman" in rules.check(consented, deployed, FakeProxyman(down=True))[0]


def test_proof_lists_the_flows_the_rule_handled_in_the_case_window(consented, deployed):
    from scripts.common import parse_iso
    at = parse_iso("2026-12-04T09:20:00Z").timestamp()
    name = f"qa-{consented.name}-orders-500"
    tool = [{"ruleName": name, "toolName": "Map Local", "notes": "Map from: <file>", "matchingRule": "Method: POST"}]
    flows = [
        {"id": "3", "method": "POST", "host": "api.example.com", "path": "/v1/orders?ref=x", "statusCode": 500,
         "startTime": at, "tools": tool},
        {"id": "2", "method": "POST", "host": "api.example.com", "path": "/v1/orders", "statusCode": 201,
         "startTime": at + 5, "tools": [{"ruleName": "tester's own rule", "toolName": "Scripting"}]},
        {"id": "1", "method": "POST", "host": "api.example.com", "path": "/v1/orders", "statusCode": 500,
         "startTime": at - 3600, "tools": tool},  # outside the window
    ]
    fake = FakeProxyman(flows=flows)
    rules.add(consented, "orders-500", "status", "https://api.example.com/v1/orders", "superagent", status=500,
              root=deployed, mcp_factory=fake)
    result = rules.proof(consented, "orders-500", "L-1a2b3c", "android", "2026-12-04T09:19:00Z", "2026-12-04T09:21:00Z",
                         deployed, fake)
    assert [f["flow_id"] for f in result["flows"]] == ["3"] and result["effect_seen"] is True
    assert result["flows"][0]["path"] == "/v1/orders" and result["path"].startswith("proxy/L-1a2b3c-android-orders-500")
    filtered = next(args for n, args in fake.calls if n == "filter_flows")
    assert filtered["matching"] == "wildcard" and filtered["value"].endswith("*")
    assert name in (consented / result["path"]).read_text()  # the Mocked FE evidence names the qa- rule (gate 6)


def test_stop_cleans_the_runs_proxyman_record(consented, deployed, monkeypatch):
    fake = FakeProxyman()
    rules.add(consented, "block-a", "block", "https://a.example.com/*", "superagent", root=deployed, mcp_factory=fake)
    problems = run_control.cleanup_check(consented, deployed, fake)
    assert any("not deleted" in p for p in problems)
    monkeypatch.setattr(run_control.herdr_ctl, "close", lambda *a, **k: [])
    entry = run_control.stop(consented, "Tester", deployed, herdr=object(), mcp_factory=fake, wait_ms=10)
    assert f"deleted Proxyman rule qa-{consented.name}-block-a" in entry["actions"]
    assert "restored Proxyman tool blacklist off" in entry["actions"] and fake.tools["blacklist"] is False


def test_guard_keeps_rule_changes_with_the_superagent_and_refuses_proxyman_mcp_writes(deployed):
    add = "python3 qa.py proxy rule add r1 --scenario a --kind block --url https://a.example.com/* --by x"
    assert guards.check_bash(add, deployed, "superagent") is None
    assert guards.check_bash(add, deployed, "pane:exec-ios").kind == "deny"
    assert guards.check_bash("python3 qa.py proxy ssl add r1 api.example.com --by x", deployed, "pane:exec-android").kind == "deny"
    assert guards.check_bash("python3 qa.py proxy rule off r1 --scenario a --by exec-ios", deployed, "pane:exec-ios") is None
    assert guards.check_bash("python3 qa.py herdr message r1 exec-ios --file m.md", deployed, "pane:exec-ios").kind == "deny"
    for tool in ("mcp__proxyman__create_blacklist", "mcp__proxyman__toggle_rule", "mcp__proxyman__enable_ssl_proxying",
                 "mcp__proxyman__toggle_tool", "mcp__proxyman__delete_rule"):
        assert guards.check_mcp(tool, {}, deployed, "superagent").kind == "deny"
    assert guards.check_mcp("mcp__proxyman__filter_flows", {}, deployed, "superagent") is None
    assert guards.check_mcp("mcp__proxyman__get_flow_detail", {}, deployed, "superagent") is None
