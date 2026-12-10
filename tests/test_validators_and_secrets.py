import io
import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from conftest import write_json
from scripts import assertion_guard, keychain, profile, secrets_exec, validate_written
from scripts.common import HarnessError, iso


# --- post-write validation ---

def test_post_write_validation_of_run_files(run_dir, deployed):
    proposal = write_json(run_dir / "proposals/p.json", {"schema_version": 1, "kind": "plan", "role": "planner",
                                                         "created_at": iso(), "payload": {}})
    assert validate_written.validate(proposal, deployed) == []
    write_json(proposal, {"schema_version": 1, "kind": "nope"})
    assert validate_written.validate(proposal, deployed)
    result = run_dir / "results/exec-ios.json"
    result.write_text("{not json")
    assert "invalid JSON" in validate_written.validate(result, deployed)[0]
    request = write_json(run_dir / "requests/r.json", {"schema_version": 1})
    assert validate_written.validate(request, deployed)
    block = validate_written.post_tool_use({"tool_input": {"file_path": str(result)}}, deployed)
    assert block["decision"] == "block" and "exec-ios.json" in block["reason"]
    assert validate_written.post_tool_use({"tool_input": {}}, deployed) is None


def test_post_write_validation_of_project_files(deployed):
    (deployed / "requirements").mkdir()
    req = write_json(deployed / "requirements/QAT-1.json", {"schema_version": 1, "source_key": "QAT-1", "source_type": "ticket",
                                                            "requirements": [{"id": "QAT-1-AC1", "text": "Given a cart When I pay Then I see a receipt",
                                                                              "source": {"quote": "receipt", "location": "QAT-1 description"},
                                                                              "approved_by": None, "status": "ASSUMPTION", "updated_at": "2026-11-26"}]})
    errors = validate_written.validate(req, deployed)
    assert any("question" in e for e in errors)  # an ASSUMPTION needs a question and addressee
    project = deployed / "config/project.json"
    data = json.loads(project.read_text())
    data["stats_max_rows"] = 500
    project.write_text(json.dumps(data))
    assert any("stats_max_rows" in e for e in validate_written.validate(project, deployed))
    gates = deployed / "config/gates.json"
    assert validate_written.validate(gates, deployed) == []
    jsonl = deployed / "ledger.jsonl"
    jsonl.write_text('{"a": 1}\nnot json\n')
    assert validate_written.validate(jsonl, deployed) == ["ledger.jsonl line 2: invalid JSON (Expecting value)"]
    assert validate_written.validate(deployed / "README.md", deployed) == []
    assert validate_written.validate("/etc/hosts", deployed) == []


def test_later_validators_are_used_when_present(deployed):
    case = deployed / "testcases/checkout/a.test.md"
    case.parent.mkdir(parents=True)
    case.write_text("# case")
    errors = validate_written.validate(case, deployed)  # validate_testcases.py exists since step 2
    assert any("L-<hex>" in e for e in errors) and any("## <title>" in e for e in errors)
    (deployed / "scripts/validate_testcases.py").write_text("import sys\nprint('missing technique')\nsys.exit(1)\n")
    assert validate_written.validate(case, deployed) == ["missing technique"]
    rel = validate_written.post_tool_use({"tool_input": {"file_path": "testcases/checkout/a.test.md"}, "cwd": str(deployed)}, deployed)
    assert rel["decision"] == "block"


# --- keychain namespace and the secrets wrapper ---

def fake_security(store):
    def runner(args, **kwargs):
        service = args[args.index("-s") + 1]
        if service not in store:
            return SimpleNamespace(returncode=44, stdout="", stderr="not found")
        return SimpleNamespace(returncode=0, stdout=(store[service] + "\n") if "-w" in args else "attrs", stderr="")
    return runner


def test_keychain_reads_only_the_project_namespace(deployed):
    data = profile.load(deployed)
    runner = fake_security({"qa-harness.fixture-shop.jira": "tok-123456", "qa-harness.other.jira": "nope"})
    assert keychain.read_secret(data, "jira", runner) == "tok-123456"
    assert keychain.entry_exists(data, "jira", runner) and not keychain.entry_exists(data, "postman", runner)
    with pytest.raises(HarnessError, match="add-generic-password"):
        keychain.read_secret(data, "postman", runner)
    with pytest.raises(HarnessError):
        keychain.read_secret(data, "../other", runner)
    with pytest.raises(HarnessError, match="namespace"):
        keychain.assert_namespace(data, "qa-harness.other.jira")
    with pytest.raises(HarnessError, match="namespace"):
        keychain.assert_namespace(data, "qa-harness.fixture-shop.jira.extra")
    with pytest.raises(HarnessError, match="empty"):
        keychain.read_secret(data, "jira", fake_security({"qa-harness.fixture-shop.jira": ""}))


TOKEN = "ATATT3x" + "Fq9" * 61 + "Z2"  # 192 characters, the shape of an Atlassian API token (fake)


@pytest.mark.parametrize("stored, expected, cleaned", [
    (TOKEN, TOKEN, False),                                    # a plain value
    (TOKEN + "\r", TOKEN, True),                              # a trailing CR
    (TOKEN + "\x00", TOKEN, True),                            # a trailing NUL
    ("  " + TOKEN + "\t", TOKEN, True),                       # whitespace around it
    ((TOKEN.encode() + b"\x00").hex(), TOKEN, True),          # security -w switches to hex: 386 characters
    (("\r" + TOKEN + "\n").encode().hex().upper(), TOKEN, True),
    ("zażółć gęślą".encode().hex(), "zażółć gęślą", False),   # hex because of non-ASCII bytes, nothing to clean
    ("3f786850e387550fdab836ed7e6dc881de23001b", "3f786850e387550fdab836ed7e6dc881de23001b", False),  # a hex token
    ("0123456789abcdef0123456789abcdef01234567", "0123456789abcdef0123456789abcdef01234567", False),
    ("414243444546", "414243444546", False),                  # hex of printable bytes: security would not print hex
])
def test_keychain_cleans_hidden_bytes_and_keeps_legitimate_hex(deployed, capsys, monkeypatch, stored, expected, cleaned):
    """0.7.5: `security -w` printed a stored token as hex (a 192-character token plus one control byte)."""
    monkeypatch.setattr(keychain, "_warned", set())
    data = profile.load(deployed)
    runner = fake_security({"qa-harness.fixture-shop.jira": stored})
    assert keychain.clean_secret(stored + "\n") == (expected, cleaned)
    assert keychain.read_secret(data, "jira", runner) == expected
    assert keychain.read_secret(data, "jira", runner) == expected
    err = capsys.readouterr().err
    if cleaned:  # once per service, naming the service and the clean command, never the value
        assert err.count("Warning: keychain entry qa-harness.fixture-shop.jira") == 1
        assert "tr -d '[:cntrl:]'" in err and TOKEN not in err and stored not in err
    else:
        assert err == ""


def test_keychain_add_hint_strips_control_characters_and_warns_about_the_prompt():
    hint = keychain.ADD_HINT.format(service="qa-harness.shop.jira")
    assert '-w "$(pbpaste | LC_ALL=C tr -d \'[:cntrl:]\')"' in hint and "never use the interactive -w prompt" in hint
    with pytest.raises(HarnessError, match="empty"):
        keychain.read_secret({"project_slug": "shop"}, "jira", fake_security({"qa-harness.shop.jira": "\x00\r"}))


def test_secrets_exec_runs_only_profile_commands_and_masks_secrets(deployed):
    project = json.loads((deployed / "config/project.json").read_text())
    project["test_commands"] = [{"name": "echo-token", "runner": "other", "command": [sys.executable, "-c",
                                 "import os; print('token=' + os.environ['API_TOKEN'] + ' mode=' + os.environ['MODE'])"],
                                 "env": {"MODE": "ci"}, "secrets": {"API_TOKEN": "api"}}]
    (deployed / "config/project.json").write_text(json.dumps(project))
    out = io.StringIO()
    runner = fake_security({"qa-harness.fixture-shop.api": "s3cr3t-value"})
    assert secrets_exec.run(deployed, "echo-token", [], runner, out) == 0
    assert out.getvalue().strip() == "token=[REDACTED] mode=ci"
    with pytest.raises(HarnessError, match="Unknown test command"):
        secrets_exec.run(deployed, "rm-rf", [], runner, out)
    data = profile.load(deployed)
    with pytest.raises(HarnessError, match="application repository"):
        secrets_exec.working_dir(deployed, {"cwd": "../../.."})
    with pytest.raises(HarnessError, match="Invalid environment variable"):
        secrets_exec.build_env(data, {"secrets": {"bad-name": "api"}}, {}, runner)
    assert secrets_exec.mask("abc", ["abc"]) == "abc"  # values shorter than 4 characters are not masked
    assert secrets_exec.main([]) == 2 and secrets_exec.main(["nope", "--", "x"]) == 2


# --- assertion guard (rule 63) ---

DIFF = """diff --git a/testcases/checkout/total.test.md b/testcases/checkout/total.test.md
--- a/testcases/checkout/total.test.md
+++ b/testcases/checkout/total.test.md
@@ -5 +5 @@
-Expected: Total is 10.00 EUR
+Expected: Total is 12.00 EUR
diff --git a/automation/maestro/checkout.yaml b/automation/maestro/checkout.yaml
--- a/automation/maestro/checkout.yaml
+++ b/automation/maestro/checkout.yaml
@@ -9 +9 @@
-- assertVisible: "10.00 EUR"
+- assertVisible: "12.00 EUR"
@@ -3 +3 @@
-- tapOn: "Pay"
+- tapOn: {id: "pay"}
"""
REGISTRY = """diff --git a/requirements/QAT-1.json b/requirements/QAT-1.json
--- a/requirements/QAT-1.json
+++ b/requirements/QAT-1.json
@@ -4 +4 @@
-      "id": "QAT-1-AC2", "text": "Given ... Then total 10.00 EUR"
+      "id": "QAT-1-AC2", "text": "Given ... Then total 12.00 EUR"
"""
FILES = {"testcases/checkout/total.test.md": "Basis: QAT-1-AC2\n## Expected result\nTotal is 12.00 EUR\n",
         "automation/maestro/checkout.yaml": "# L-1a2b3c checkout total\n- tapOn: {id: pay}\n"}


def test_assertion_changes_without_registry_change_need_a_decision():
    items = assertion_guard.findings(DIFF, FILES.get, lambda case: {"QAT-1-AC2"})
    assert [(i["kind"], i["verdict"]) for i in items] == [("expected", "needs_decision"), ("assertion", "needs_decision")]
    assert items[1]["changed_lines"] == ['-- assertVisible: "10.00 EUR"', '+- assertVisible: "12.00 EUR"']
    assert assertion_guard.exit_code(items) == 1


def test_assertion_changes_with_registry_change_are_covered_and_healer_is_rejected():
    items = assertion_guard.findings(DIFF + REGISTRY, FILES.get, lambda case: {"QAT-1-AC2"})
    assert all(i["verdict"] == "covered" for i in items) and assertion_guard.exit_code(items) == 0
    healer = assertion_guard.findings(DIFF + REGISTRY, FILES.get, lambda case: set(), author="healer")
    assert {i["verdict"] for i in healer} == {"rejected"} and assertion_guard.exit_code(healer) == 2
    locator_only = DIFF.split("@@ -3 +3 @@")[0].split("diff --git a/automation")[0]
    assert assertion_guard.findings(locator_only.replace("Expected: Total", "Note: Total"), FILES.get) == []


def test_expected_block_detection_and_deleted_files():
    diff = ("--- a/testcases/a.test.md\n+++ /dev/null\n@@ -1,3 +0,0 @@\n-## Expected result\n-Total is 10\n"
            "--- /dev/null\n+++ b/testcases/b.test.md\n@@ -0,0 +2 @@\n+Total is 11\n")
    files = {"testcases/b.test.md": "## Steps\n1. Pay\n## Expected result\nTotal is 11\n"}
    items = assertion_guard.findings(diff, lambda p: files.get(p, ""))
    assert [i["file"] for i in items] == ["testcases/a.test.md", "testcases/b.test.md"]


def test_assertion_guard_cli_on_a_git_repo(tmp_path, capsys):
    repo = tmp_path / "repo"
    (repo / "automation").mkdir(parents=True)
    (repo / "testcases").mkdir()
    (repo / "testcases/c.test.md").write_text("L-1a2b3c basis QAT-1-AC1\n")
    flow = repo / "automation/flow.yaml"
    flow.write_text("# L-1a2b3c\n- assertVisible: 'A'\n")
    for cmd in (["git", "init", "-q"], ["git", "add", "."], ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"]):
        subprocess.run(cmd, cwd=repo, check=True)
    flow.write_text("# L-1a2b3c\n- assertVisible: 'B'\n")
    assert assertion_guard.main(["--json"], root=repo) == 1
    assert json.loads(capsys.readouterr().out)[0]["linked_requirements"] == ["QAT-1-AC1"]
    assert assertion_guard.main(["--author", "healer"], root=repo) == 2
    flow.write_text("# L-1a2b3c\n- assertVisible: 'A'\n")
    assert assertion_guard.main([], root=repo) == 0
    assert "No expected-result" in capsys.readouterr().out
