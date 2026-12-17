"""Build step 8 (0.8.0): Proxyman mocks and network conditions (skill qa-mocks, brief section 10, rules 4 and 14, gates 6
and 12). The fake follows the step 8 live check on Proxyman 26.6.1: exact URL matching, rules switched at once, the
changed body recorded, network conditions host-wide and one at a time, flow details without notes paths in proofs."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import write_json
from test_proxyman_rules import FakeProxyman

from scripts import exec_queue, guards, mock_payloads, state
from scripts import proxyman_rules as rules
from scripts.common import HarnessError, parse_iso


class Fake8(FakeProxyman):
    """FakeProxyman with network conditions, scripting updates, recorded bodies and response headers."""

    def __init__(self, bodies=None, **kwargs):
        super().__init__(**kwargs)
        self.tools.setdefault("network_throttling", False)
        self.bodies = dict(bodies or {})  # flow id -> recorded response body (JSON)

    def call(self, name, arguments=None):
        arguments = arguments or {}
        if name == "create_network_condition":
            self.calls.append((name, arguments))
            rule = {"id": f"N{self.next_id}", "name": arguments["name"], "type": "network_condition",
                    "url": "https://" + arguments["url"].split("://", 1)[-1].split("/", 1)[0], "isEnabled": True,
                    "args": arguments}
            self.next_id += 1
            self.rules.append(rule)
            return self._ok(f"Network Condition created successfully.\nRule ID: {rule['id']}")
        if name == "list_network_conditions":
            self.calls.append((name, arguments))
            return self._ok(data={"network_conditions": [{"id": r["id"], "name": r["name"], "isEnabled": r["isEnabled"]}
                                                          for r in self.rules if r["type"] == "network_condition"]})
        if name == "update_scripting_rule":
            self.calls.append((name, arguments))
            next(r for r in self.rules if r["id"] == arguments["id"])["args"]["script_content"] = arguments["script_content"]
            return self._ok("updated")
        if name == "query_flow_body":
            self.calls.append((name, arguments))
            body = self.bodies.get(arguments["flow_id"])
            if body is None:
                return self._ok(data={"results": []})
            value = body
            for key in json.loads("[" + arguments["jq"][1:].replace("][", ",").strip("[]") + "]") if arguments["jq"] != "." else []:
                value = value[key]
            return self._ok(data={"results": [json.dumps(value)]})
        if name == "save_flow_body":
            self.calls.append((name, arguments))
            Path(arguments["path"]).write_text(json.dumps(self.bodies[arguments["flow_id"]]))
            return self._ok("saved")
        if name == "get_flow_detail":
            self.calls.append((name, arguments))
            flow = next(f for f in self.flows if f["id"] == arguments["flow_id"])
            return self._ok(data={"flowDetail": {
                "summary": {"debuggingTools": flow.get("tools", [])},
                "responseHeaders": [{"key": k, "value": v} for k, v in (flow.get("headers") or {}).items()],
                "flow": {k: v for k, v in flow.items() if k not in {"tools", "headers"}}}})
        return super().call(name, arguments)


@pytest.fixture
def consented(exec_run, deployed):
    state.add_consent(exec_run, "proxyman-rule", "mocks for the error cases", "Tester", root=deployed)
    return exec_run


def payload_file(run: Path, scenario: str, body) -> str:
    path = run / "payloads/mocked" / f"{scenario}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body))
    return path.relative_to(run).as_posix()


# --- payloads -----------------------------------------------------------------------------------------

def test_one_subtree_changes_and_the_shape_stays():
    base = {"data": {"items": [{"name": "A"}, {"name": "B"}], "a/b": 1, "flag": True}, "meta": {"page": 1}}
    body, change = mock_payloads.apply(base, "set", "/data/items", [])
    assert body == {"data": {"items": [], "a/b": 1, "flag": True}, "meta": {"page": 1}} and base["data"]["items"]
    assert change == {"op": "set", "pointer": "/data/items", "type_before": "array", "type_after": "array", "value": []}
    assert mock_payloads.apply(base, "set", "/data/a~1b", 2)[0]["data"]["a/b"] == 2
    assert mock_payloads.apply(base, "set", "/data/items/1/name", "Ü" * 300)[0]["data"]["items"][1]["name"] == "Ü" * 300
    with pytest.raises(HarnessError, match="array in the response and the new value is null"):
        mock_payloads.apply(base, "set", "/data/items", None)
    assert mock_payloads.apply(base, "set", "/data/items", None, shape_change="the API may send null")[1]["shape_change"]
    with pytest.raises(HarnessError, match="new key"):
        mock_payloads.apply(base, "set", "/data/extra", 1)
    with pytest.raises(HarnessError, match="removing"):
        mock_payloads.apply(base, "remove", "/data/flag")
    removed = mock_payloads.apply(base, "remove", "/data/items/0", shape_change="an optional entry")[0]
    assert removed["data"]["items"] == [{"name": "B"}]
    with pytest.raises(HarnessError, match="whole document"):
        mock_payloads.apply(base, "set", "", {})
    with pytest.raises(HarnessError, match="not in the response"):
        mock_payloads.apply(base, "set", "/nope/x", 1)
    with pytest.raises(HarnessError, match="starts with /"):
        mock_payloads.tokens("data/items")
    assert mock_payloads.jq_path("/data/items/0/a~1b") == '.["data"]["items"][0]["a/b"]'
    assert mock_payloads.json_type(1.5) == mock_payloads.json_type(2) == "number" and mock_payloads.json_type(False) == "boolean"


def test_a_payload_is_masked_and_its_meta_file_names_only_the_change(tmp_path):
    accounts = [{"alias": "customer A", "identifier": "a.member@example.com"}]
    base = {"user": {"email": "a.member@example.com", "token": "secret-value"}, "items": [1, 2]}
    out = mock_payloads.derive(tmp_path, "items-empty", base, "set", "/items", [], source={"kind": "api", "method": "GET",
                               "path": "/v1/items"}, redact_keys=["token"], accounts=accounts)
    body = json.loads((tmp_path / out["payload"]).read_text())
    assert body["items"] == [] and body["user"]["token"] == "[REDACTED]" and "a.member@example.com" not in json.dumps(body)
    meta = json.loads((tmp_path / out["meta"]).read_text())
    assert meta["change"]["pointer"] == "/items" and meta["source"] == {"kind": "api", "method": "GET", "path": "/v1/items"}
    assert "a.member" not in json.dumps(meta) and meta["base_sha256"] and meta["masked_values"] >= 1
    with pytest.raises(HarnessError, match="scenario"):
        mock_payloads.paths(tmp_path, "Bad Name")


def test_the_mock_payload_fixture_writes_from_the_real_response(tmp_path, monkeypatch):
    from scripts import api_pytest_plugin as plugin
    monkeypatch.setenv("QA_ACCOUNT_IDENTIFIER", "b.member@example.com")
    write = plugin.mock_payload.__wrapped__({"case": None, "run_dir": str(tmp_path)})
    out = write("articles-empty", base={"data": [{"id": 1, "by": "b.member@example.com"}]}, pointer="/data", value=[])
    assert json.loads((tmp_path / out["payload"]).read_text()) == {"data": []}
    schema_only = write("articles-one", body={"data": [{"id": 7, "owner": "b.member@example.com"}]})
    assert "b.member" not in (tmp_path / schema_only["payload"]).read_text() and schema_only["change"] is None
    with pytest.raises(ValueError, match="pointer"):
        write("articles-x", base={"data": []})


def test_proxy_payload_derives_from_a_captured_flow_without_keeping_the_body(consented, deployed):
    flows = [{"id": "41", "method": "GET", "host": "api.test.example.com", "path": "/v1/articles?lang=en", "statusCode": 200}]
    fake = Fake8(flows=flows, bodies={"41": {"data": [{"title": "Spring"}], "count": 1}})
    out = rules.payload(consented, "articles-empty", "41", "set", "/data", "[]", "superagent", root=deployed,
                        mcp_factory=fake)
    assert json.loads((consented / out["payload"]).read_text()) == {"data": [], "count": 1}
    meta = json.loads((consented / out["meta"]).read_text())
    assert meta["source"]["path"] == "/v1/articles" and meta["source"]["flow_id"] == "41" and "lang" not in json.dumps(meta)
    saved = next(args for name, args in fake.calls if name == "save_flow_body")["path"]
    assert not Path(saved).parent.exists()  # the real body is deleted right after the derivation
    with pytest.raises(HarnessError, match="is array in the response"):
        rules.payload(consented, "articles-null", "41", "set", "/data", "null", "superagent", root=deployed, mcp_factory=fake)
    prod = Fake8(flows=[dict(flows[0], id="42", host="api.production.example.com")], bodies={"42": {}})
    with pytest.raises(HarnessError, match="production"):
        rules.payload(consented, "prod-x", "42", "set", "/a", "1", "superagent", root=deployed, mcp_factory=prod)


def test_flows_list_the_exact_urls_with_secrets_redacted(consented, deployed):
    at = parse_iso("2026-12-16T10:00:00Z").timestamp()
    fake = Fake8(flows=[{"id": "9", "method": "GET", "host": "api.test.example.com", "statusCode": 200, "startTime": at,
                         "url": "https://api.test.example.com/v1/articles?b=2&a=1&access_token=abcdef123456789"}])
    out = rules.flows(consented, "api.test.example.com", "/v1/articles", root=deployed, mcp_factory=fake)
    assert out["flows"][0]["flow_id"] == "9" and "abcdef123456789" not in out["flows"][0]["url"]
    assert "?b=2&a=1" in out["flows"][0]["url"] and out["flows"][0]["at"] == "2026-12-16T10:00:00Z"
    query = next(args for name, args in fake.calls if name == "filter_flows")
    assert {"key": "host", "matching": "equal", "value": "api.test.example.com"} in query["filters"]
    with pytest.raises(HarnessError, match="not a host"):
        rules.flows(consented, "https://x", root=deployed, mcp_factory=fake)


# --- rule kinds ---------------------------------------------------------------------------------------

def test_a_map_rule_answers_one_exact_request_and_waits_for_its_case(consented, deployed):
    fake = Fake8()
    body = payload_file(consented, "articles-empty", {"data": []})
    (consented / "payloads/mocked/articles-empty.meta.json").write_text("{}")
    url = "https://api.test.example.com/v1/articles?lang=en&page=1"
    for bad, method, match in (("https://api.test.example.com/v1/articles*", "GET", "no \\*"),
                               (url, "ANY", "never matches ANY"), ("api.test.example.com/v1/articles", "GET", "http or https")):
        with pytest.raises(HarnessError, match=match):
            rules.add(consented, "articles-empty", "map", bad, "superagent", method=method, body_file=body,
                      root=deployed, mcp_factory=fake, cases=["L-aaaa03"])
    with pytest.raises(HarnessError, match="--body-file"):
        rules.add(consented, "articles-empty", "map", url, "superagent", method="GET", root=deployed, mcp_factory=fake)
    entry = rules.add(consented, "articles-empty", "map", url, "superagent", method="get", body_file=body, root=deployed,
                      mcp_factory=fake, cases=["L-aaaa03"])
    created = next(args for name, args in fake.calls if name == "create_map_local")
    assert created["url"] == url and created["include_paths"] is False and created["status_code"] == 200
    assert json.loads(created["response_body"]) == {"data": []}
    assert entry["enabled"] is False and fake.rules[0]["isEnabled"] is False  # off until its case
    assert entry["cases"] == ["L-aaaa03"] and entry["data_mode"] == "Mocked FE"
    assert entry["payload_meta"] == "payloads/mocked/articles-empty.meta.json"
    assert [h["action"] for h in entry["history"]] == ["created", "off"]
    assert rules.mocked_cases(consented) == {"L-aaaa03"}
    on = rules.add(consented, "whole-run", "block", "https://ads.example.com/*", "superagent", root=deployed, mcp_factory=fake)
    assert on["enabled"] is True and on["data_mode"] == "Live"  # a rule of the whole run stays on
    with pytest.raises(HarnessError, match="local case ID"):
        rules.add(consented, "x-1", "status", url, "superagent", status=500, root=deployed, mcp_factory=fake, cases=["QAT-1"])


def test_patch_delay_and_once_scripts(consented, deployed):
    fake = Fake8()
    url = "https://api.test.example.com/v1/articles?lang=en"
    with pytest.raises(HarnessError, match="--pointer"):
        rules.add(consented, "p1", "patch", url, "superagent", method="GET", root=deployed, mcp_factory=fake, cases=["L-aaaa03"])
    with pytest.raises(HarnessError, match="--value"):
        rules.add(consented, "p1", "patch", url, "superagent", method="GET", root=deployed, mcp_factory=fake,
                  cases=["L-aaaa03"], pointer="/data")
    with pytest.raises(HarnessError, match="JSON"):
        rules.add(consented, "p1", "patch", url, "superagent", method="GET", root=deployed, mcp_factory=fake,
                  cases=["L-aaaa03"], pointer="/data", value="not json")
    entry = rules.add(consented, "p1", "patch", url, "superagent", method="GET", root=deployed, mcp_factory=fake,
                      cases=["L-aaaa03"], pointer="/data/0/title", value='"Ü"')
    script = next(args for name, args in fake.calls if name == "create_scripting_rule")["script_content"]
    assert 'request.path !== "/v1/articles"' in script and '"lang": "en"' in script and 'X-QA-Mock' in script
    assert entry["change"] == {"pointer": "/data/0/title", "op": "set", "value": "Ü"} and entry["data_mode"] == "Mocked FE"
    for bad in (50, 30_000):
        with pytest.raises(HarnessError, match="--delay-ms"):
            rules.add(consented, "slow", "delay", "https://api.test.example.com/v1/home*", "superagent", root=deployed,
                      mcp_factory=fake, delay_ms=bad)
    held = rules.add(consented, "slow", "delay", "https://api.test.example.com/v1/home*", "superagent", root=deployed,
                     mcp_factory=fake, delay_ms=4000, cases=["L-aaaa02"])
    assert "await sleep(4000)" in fake.rules[-1]["args"]["script_content"] and held["data_mode"] == "Live"
    late = rules.add(consented, "late-503", "delay", "https://api.test.example.com/v1/home*", "superagent", root=deployed,
                     mcp_factory=fake, delay_ms=2000, status=503, cases=["L-aaaa02"])
    assert late["data_mode"] == "Mocked FE" and "response.statusCode = 503" in fake.rules[-1]["args"]["script_content"]
    once = rules.add(consented, "once-500", "once", "https://api.test.example.com/v1/basket", "superagent", status=500,
                     root=deployed, mcp_factory=fake, cases=["L-aaaa02"])
    rules.toggle(consented, "once-500", True, "superagent", deployed, fake)
    updated = next(args for name, args in fake.calls if name == "update_scripting_rule")
    assert updated["id"] == once["id"] and f"qa-{consented.name}-once-500#1" in updated["script_content"]
    assert rules.load_record(consented)["rules"][-1]["generation"] == 1


NODE_HARNESS = """
const results = [];
async function sleep(ms) { results.push(["slept", ms]); }
const sharedState = {};
%s
(async () => {
  for (const c of %s) {
    const response = {statusCode: 200, headers: {}, body: JSON.parse(JSON.stringify(c.body))};
    const out = await onResponse({}, "u", {method: c.method, path: c.path, queries: c.queries}, response);
    results.push([out.statusCode, out.body, out.headers]);
  }
  console.log(JSON.stringify(results));
})();
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node is a core requirement; skipped only without it")
def test_the_generated_scripts_behave_as_proxyman_runs_them():
    def run(script, calls):
        out = subprocess.run(["node", "-e", NODE_HARNESS % (script, json.dumps(calls))], capture_output=True, text=True,
                             timeout=30, check=False)
        assert out.returncode == 0, out.stderr
        return json.loads(out.stdout)

    url = "https://api.test.example.com/v1/articles?lang=en"
    base = {"data": [{"title": "Spring"}], "n": 1}
    call = {"method": "GET", "path": "/v1/articles", "queries": {"lang": "en"}, "body": base}
    script = rules.patch_script("qa-r-p1", url, "GET", "/data/0/title", "set", "Summer")
    changed, other_query, other_method = run(script, [call, dict(call, queries={"lang": "pl"}), dict(call, method="POST")])
    assert changed[1] == {"data": [{"title": "Summer"}], "n": 1} and changed[2]["X-QA-Mock"] == "qa-r-p1"
    assert other_query[1] == base and other_query[2] == {} and other_method[1] == base
    typed = run(rules.patch_script("qa-r-p2", url, "GET", "/data/0/title", "set", 5), [call])[0]
    assert typed[1] == base and typed[2]["X-QA-Mock-Skip"] == "type differs"
    missing = run(rules.patch_script("qa-r-p3", url, "GET", "/meta/x", "set", 1), [call])[0]
    assert missing[2]["X-QA-Mock-Skip"] == "path missing"
    removed = run(rules.patch_script("qa-r-p4", url, "GET", "/data/0", "remove", shape_change="optional"), [call])[0]
    assert removed[1] == {"data": [], "n": 1}
    held = run(rules.delay_script("qa-r-d", 1500, 504, '{"e": 1}'), [call])
    assert held[0] == ["slept", 1500] and held[1][0] == 504 and held[1][1] == {"e": 1}
    once = run(rules.once_script("qa-r-o", 500, '{"e": 2}', 1), [call, call])
    assert once[0][0] == 500 and once[1][0] == 200 and once[1][1] == base


def test_network_conditions_throttle_one_host_and_one_at_a_time(consented, deployed):
    fake = Fake8()
    with pytest.raises(HarnessError, match="--profile"):
        rules.add(consented, "slow-net", "network", "https://api.test.example.com", "superagent", root=deployed,
                  mcp_factory=fake)
    with pytest.raises(HarnessError, match="whole host"):
        rules.add(consented, "slow-net", "network", "https://api.test.example.com/v1/x", "superagent", root=deployed,
                  mcp_factory=fake, profile="3g")
    entry = rules.add(consented, "slow-net", "network", "https://api.test.example.com", "superagent", root=deployed,
                      mcp_factory=fake, profile="3g", cases=["L-aaaa02"])
    assert entry["enabled"] is False and entry["rule_type"] == "network_condition" and fake.tools["network_throttling"]
    fake.rules.append({"id": "T9", "name": "tester's throttle", "type": "network_condition", "isEnabled": True})
    with pytest.raises(HarnessError, match="one at a time"):
        rules.toggle(consented, "slow-net", True, "superagent", deployed, fake)
    with pytest.raises(HarnessError, match="one at a time"):
        rules.add(consented, "lossy", "network", "https://cdn.test.example.com", "superagent", root=deployed,
                  mcp_factory=fake, profile="100_percent_loss", enabled=True)
    fake.rules[-1]["isEnabled"] = False
    rules.toggle(consented, "slow-net", True, "superagent", deployed, fake)
    result = rules.cleanup(consented, "superagent", deployed, fake)
    assert result["deleted"] == [entry["name"]] and fake.tools["network_throttling"] is False
    assert [r["id"] for r in fake.rules] == ["T9"]


def test_quiesce_switches_off_the_rules_of_other_cases(consented, deployed):
    fake = Fake8()
    for scenario, case in (("a-500", "L-aaaa02"), ("b-500", "L-aaaa03")):
        rules.add(consented, scenario, "status", "https://api.test.example.com/v1/x", "superagent", status=500,
                  root=deployed, mcp_factory=fake, cases=[case])
    rules.add(consented, "ads", "block", "https://ads.example.com/*", "superagent", root=deployed, mcp_factory=fake)
    rules.toggle(consented, "b-500", True, "superagent", deployed, fake)
    assert rules.quiesce(consented, {"L-aaaa03"}, "harness", deployed, fake) == {"switched_off": [], "problems": []}
    out = rules.quiesce(consented, {"L-aaaa02"}, "harness", deployed, fake)
    assert out["switched_off"] == [f"qa-{consented.name}-b-500"]
    assert {r["name"]: r["isEnabled"] for r in fake.rules}[f"qa-{consented.name}-ads"] is True
    rules.toggle(consented, "a-500", True, "superagent", deployed, fake)
    down = rules.quiesce(consented, {"L-aaaa03"}, "harness", deployed, Fake8(down=True))
    assert down["switched_off"] == [] and "could not switch off" in down["problems"][0]


# --- proofs -------------------------------------------------------------------------------------------

def test_the_proof_of_a_patch_reads_the_mark_and_the_value_back(consented, deployed):
    at = parse_iso("2026-12-16T09:20:00Z").timestamp()
    name = f"qa-{consented.name}-titles"
    tool = [{"ruleName": name, "toolName": "Scripting", "notes": "Map from: /Users/someone/Library/x.json"}]
    flows = [{"id": "5", "method": "GET", "host": "api.test.example.com", "path": "/v1/articles?lang=en", "statusCode": 200,
              "startTime": at, "tools": tool, "headers": {"X-QA-Mock": name}},
             {"id": "4", "method": "GET", "host": "api.test.example.com", "path": "/v1/articles?lang=en", "statusCode": 200,
              "startTime": at - 10, "tools": tool, "headers": {"X-QA-Mock-Skip": "type differs"}}]
    fake = Fake8(flows=flows, bodies={"5": {"data": [{"title": "Summer"}]}, "4": {"data": [{"title": "Spring"}]}})
    rules.add(consented, "titles", "patch", "https://api.test.example.com/v1/articles?lang=en", "superagent", method="GET",
              root=deployed, mcp_factory=fake, cases=["L-aaaa03"], pointer="/data/0/title", value='"Summer"')
    result = rules.proof(consented, "titles", "L-aaaa03", "android", "2026-12-16T09:19:00Z", "2026-12-16T09:21:00Z",
                         deployed, fake)
    assert result["effect_seen"] is True and result["data_mode"] == "Mocked FE" and result["schema_version"] == 2
    assert [f.get("value_seen") for f in result["flows"]] == [True, None] and result["flows"][1]["skipped"] == "type differs"
    assert "/Users/" not in (consented / result["path"]).read_text()  # tool notes hold local paths
    fake.flows = flows[1:]
    assert rules.proof(consented, "titles", "L-aaaa03", "android", "2026-12-16T09:19:00Z", None, deployed,
                       fake)["effect_seen"] is False


def test_the_proof_of_a_network_condition_lists_the_hosts_flows_while_it_was_on(consented, deployed):
    fake = Fake8()
    rules.add(consented, "slow-net", "network", "https://api.test.example.com", "superagent", root=deployed,
              mcp_factory=fake, profile="very_bad_network", cases=["L-aaaa02"])
    rules.toggle(consented, "slow-net", True, "superagent", deployed, fake)
    on_at = parse_iso(rules.load_record(consented)["rules"][0]["history"][-1]["at"]).timestamp()
    fake.flows = [{"id": "2", "method": "GET", "host": "api.test.example.com", "path": "/v1/home", "statusCode": 200,
                   "startTime": on_at + 1, "duration": 1750},
                  {"id": "1", "method": "GET", "host": "api.test.example.com", "path": "/v1/home", "statusCode": 200,
                   "startTime": on_at - 600, "duration": 270}]
    result = rules.proof(consented, "slow-net", "L-aaaa02", "android", root=deployed, mcp_factory=fake)
    assert [f["flow_id"] for f in result["flows"]] == ["2"] and result["flows"][0]["duration_ms"] == 1750
    assert result["data_mode"] == "Live" and result["effect_seen"] is True and result["profile"] == "very_bad_network"
    assert next(args for name, args in fake.calls if name == "filter_flows")["value"] == "*://api.test.example.com/*"


# --- queue and orders ---------------------------------------------------------------------------------

def test_cases_with_rules_run_in_groups_of_one_platform_after_the_others(both_run, deployed):
    state.add_consent(both_run, "proxyman-rule", "one mock", "Tester", root=deployed)
    fake = Fake8()
    rules.add(both_run, "promo-500", "status", "https://api.test.example.com/v1/promotions", "superagent", status=500,
              root=deployed, mcp_factory=fake, cases=["L-aaaa03"])
    queue = exec_queue.build_queue(both_run, deployed)
    mock = [b for b in queue if b.get("mock")]
    assert [(b["platform"], b["cases"]) for b in mock] == [("ios", ["L-aaaa03"]), ("android", ["L-aaaa03"])]
    live = [b for b in queue if b.get("group") and not b.get("mock") and b["executor"].startswith("exec-")]
    assert all("L-aaaa03" not in b["cases"] for b in live)
    ranks = sorted({int(b["group"][1:]) for b in mock})
    assert len(ranks) == 2 and min(ranks) > max(int(b["group"][1:]) for b in live)
    assert all(sum(1 for b in queue if b.get("group") == f"g{r}") == 1 for r in ranks)  # nothing beside a mock batch
    run = state.load(both_run, "run.json", deployed)
    for batch in run["batches"]:
        if batch["executor"] != "exec-manual" and not batch.get("mock"):
            batch["status"] = "done"
    assert exec_queue.next_batch(run)["id"] == mock[0]["id"]  # the tester's batches wait for every mock batch
    assert exec_queue.next_batch(run, "ios")["id"] == mock[0]["id"]
    next(b for b in run["batches"] if b["id"] == mock[0]["id"])["status"] = "done"
    assert exec_queue.next_batch(run, "ios") is None and exec_queue.next_batch(run)["id"] == mock[1]["id"]
    next(b for b in run["batches"] if b["executor"] == "exec-manual" and b["platform"] == "ios")["status"] = "running"
    assert exec_queue.next_batch(run, "android") is None  # a mock batch waits for the tester's running batch


def test_the_order_lists_the_case_rules_and_the_agent_runs_an_automated_mocked_case(exec_run, deployed):
    from exec_fakes import FakeDevice

    from scripts import devices
    state.add_consent(exec_run, "proxyman-rule", "mocks", "Tester", root=deployed)
    fake = Fake8()
    body = payload_file(exec_run, "toggles-empty", {"toggles": []})
    rules.add(exec_run, "toggles-empty", "map", "https://api.test.example.com/v1/settings?v=2", "superagent", method="GET",
              body_file=body, root=deployed, mcp_factory=fake, cases=["L-aaaa01"])
    rules.add(exec_run, "save-500", "status", "https://api.test.example.com/v1/settings", "superagent", method="PATCH",
              status=500, root=deployed, mcp_factory=fake, cases=["L-aaaa02"])
    rules.toggle(exec_run, "save-500", True, "superagent", deployed, fake)  # left on by an earlier case
    devices.reserve(exec_run, "android", None, deployed, FakeDevice())
    queue = exec_queue.build_queue(exec_run, deployed)
    batch = next(b for b in queue if b.get("mock") and "L-aaaa01" in b["cases"])
    order = exec_queue.write_order(exec_run, batch["id"], deployed, mcp_factory=fake)
    case = next(c for c in order["cases"] if c["id"] == "L-aaaa01")
    assert case["run_as"] == "agent" and "Proxyman rule" in case["agent_reason"]
    assert case["mocks"] == [{"rule": f"qa-{exec_run.name}-toggles-empty", "scenario": "toggles-empty", "kind": "map",
                              "method": "GET", "url": "https://api.test.example.com/v1/settings?v=2",
                              "data_mode": "Mocked FE",
                              "effect": "answers the exact request with 200 and `payloads/mocked/toggles-empty.json`"}]
    save = next(r for r in rules.load_record(exec_run)["rules"] if r["scenario"] == "save-500")
    if "L-aaaa02" not in batch["cases"]:
        assert save["enabled"] is False and save["history"][-1]["by"] == "harness"
    text = (exec_run / order_md(exec_run, batch["id"])).read_text()
    assert "Proxyman rules of this case" in text and "python3 qa.py proxy rule proof" in text


def order_md(run: Path, batch_id: str) -> str:
    return next(b["order"] for b in json.loads((run / "run.json").read_text())["batches"] if b["id"] == batch_id)


def test_the_api_order_asks_for_mocked_payloads(api_run_dir, deployed):
    order = exec_queue.write_api_order(api_run_dir, deployed, None,
                                       ["articles-empty|GET /v1/articles?lang=en|/data set to []"])
    item = order["payloads"][0]
    assert item == {"scenario": "articles-empty", "method": "GET", "path": "/v1/articles?lang=en",
                    "change": "/data set to []", "platform": "android",
                    "test": "automation/api/test_articles_empty_payload.py", "file": "payloads/mocked/articles-empty.json"}
    text = (api_run_dir / f"orders/exec-api-b{order['batch']}.md").read_text()
    assert "### Mocked payload articles-empty" in text and "--kind payload --case articles-empty" in text
    for bad in ("articles-empty|GET /v1/x", "Bad|GET /v1/x|change", "articles-empty|FETCH /v1/x|change"):
        with pytest.raises(HarnessError):
            exec_queue.write_api_order(api_run_dir, deployed, None, [bad])


def test_gate_6_needs_the_proof_of_a_mock_not_a_network_condition(exec_run, deployed):
    from scripts import validate_evidence
    scenario = {"id": "L-aaaa03", "platform": "android", "status": "PASS", "data_mode": "Mocked FE", "evidence": []}
    proof = {"rule": f"qa-{exec_run.name}-slow", "kind": "network", "data_mode": "Live", "case": "L-aaaa03",
             "platform": "android", "flows": [{"flow_id": "1"}], "effect_seen": True}
    write_json(exec_run / "proxy/L-aaaa03-android-slow-rule-proof.json", proof)
    scenario["evidence"] = ["proxy/L-aaaa03-android-slow-rule-proof.json"]
    assert not validate_evidence._mock_proof(exec_run, scenario)
    write_json(exec_run / "proxy/L-aaaa03-android-promo-rule-proof.json",
               dict(proof, rule=f"qa-{exec_run.name}-promo", kind="status", data_mode="Mocked FE"))
    scenario["evidence"].append("proxy/L-aaaa03-android-promo-rule-proof.json")
    assert validate_evidence._mock_proof(exec_run, scenario)
    assert not validate_evidence._mock_proof(exec_run, dict(scenario, id="L-aaaa02"))


def test_guard_keeps_flows_and_payloads_with_the_superagent(deployed):
    for command in ("python3 qa.py proxy flows r1 --host api.test.example.com",
                    "python3 qa.py proxy payload r1 --scenario s --flow 4 --pointer /a --value 1 --by x"):
        assert guards.check_bash(command, deployed, "superagent") is None
        assert guards.check_bash(command, deployed, "pane:exec-android").kind == "deny"
    assert guards.check_bash("python3 qa.py proxy rule proof r1 --scenario s --case L-aaaa01 --platform ios", deployed,
                             "pane:exec-ios") is None


def test_the_cli_adds_rules_for_several_cases_and_prints_flows(consented, deployed, monkeypatch, capsys):
    fake = Fake8()
    monkeypatch.setattr(rules, "_client", lambda factory=None: fake())
    run_ref = consented.name
    assert rules.main(["rule", "add", run_ref, "--scenario", "home-held", "--kind", "delay", "--url",
                       "https://api.test.example.com/v1/home*", "--delay-ms", "3000", "--case", "L-aaaa02", "--case",
                       "L-aaaa03", "--by", "superagent"], deployed) == 0
    entry = json.loads(capsys.readouterr().out)
    assert entry["cases"] == ["L-aaaa02", "L-aaaa03"] and entry["enabled"] is False
    assert rules.main(["rule", "list", run_ref], deployed) == 0
    listed = json.loads(capsys.readouterr().out)["rules"][0]
    assert listed["delay_ms"] == 3000 and listed["data_mode"] == "Live"
    assert rules.main(["rule", "add", run_ref, "--scenario", "bad", "--kind", "patch", "--url",
                       "https://api.test.example.com/v1/x", "--method", "GET", "--by", "superagent"], deployed) == 1
    assert "--pointer" in capsys.readouterr().err


def test_an_executor_switches_a_case_rule_only_inside_its_own_batch(both_run, deployed):
    """Step 8 demo: the tester's "try again" in the iPhone pane re-ran a finished mock batch beside the Android mock batch;
    the Android executor switched the shared rule off in the middle of the iPhone's cases."""
    state.add_consent(both_run, "proxyman-rule", "one mock", "Tester", root=deployed)
    fake = Fake8()
    rules.add(both_run, "promo-500", "status", "https://api.test.example.com/v1/promotions", "superagent", status=500,
              root=deployed, mcp_factory=fake, cases=["L-aaaa03"])
    queue = exec_queue.build_queue(both_run, deployed)
    ios, android = [b for b in queue if b.get("mock")]
    with pytest.raises(HarnessError, match="no ordered or running batch"):
        rules.toggle(both_run, "promo-500", True, "exec-ios", deployed, fake)
    state.update_batch(both_run, ios["id"], {"status": "running"}, deployed)
    rules.toggle(both_run, "promo-500", True, "exec-ios", deployed, fake)
    with pytest.raises(HarnessError, match="serves the batch"):
        rules.toggle(both_run, "promo-500", False, "exec-android", deployed, fake)
    rules.toggle(both_run, "promo-500", False, "exec-ios", deployed, fake)
    state.update_batch(both_run, ios["id"], {"status": "done"}, deployed)
    with pytest.raises(HarnessError, match="exec plan <run> --repeat"):  # a finished batch is not run again in the pane
        rules.toggle(both_run, "promo-500", True, "exec-ios", deployed, fake)
    state.update_batch(both_run, android["id"], {"status": "running"}, deployed)
    rules.toggle(both_run, "promo-500", True, "exec-android", deployed, fake)
    rules.add(both_run, "ads", "block", "https://ads.example.com/*", "superagent", root=deployed, mcp_factory=fake)
    rules.toggle(both_run, "ads", False, "exec-ios", deployed, fake)  # a rule of the whole run follows the order's notes
    rules.toggle(both_run, "promo-500", False, "superagent", deployed, fake)  # the superagent and cleanup are not bound
