"""0.7.6: full test account credentials in the registry. The tester stores a password per account in
config/test-accounts.local.json; scripts type or inject it, and no model ever sees it: not in device account, not in the
output of device type-secret, not in an order, result, flow, payload or evidence (rule 9)."""
import json
import os
import subprocess
from urllib.parse import quote_plus

import pytest
from conftest import write_json
from exec_fakes import FakeDevice, FakeIPhone, done

import qa
from scripts import (
    account_mask,
    api_client,
    common,
    devices,
    doctor,
    exec_cli,
    guards,
    init_project,
    maestro_run,
    secrets_exec,
    state,
    validate_written,
)
from scripts.common import HarnessError

PASSWORD = "Pa ss'w\"rd&$(x)%7"  # space, both quotes, shell metacharacters and a percent sign
IDENTIFIER = "qa+b@example.com"
REGISTRY = "config/test-accounts.local.json"


def registry(root, password=PASSWORD, mode=0o600, **extra):
    path = write_json(root / REGISTRY, {"accounts": [
        {"alias": "A", "identifier": "qa+a@example.com", "role": "customer"},
        {"alias": "B", "identifier": IDENTIFIER, "role": "customer", "notes": "the shop's test tenant",
         **({"password": password} if password is not None else {}), **extra}]})
    path.chmod(mode)
    return path


class Recorder:
    """Records every call with its keyword arguments (stdin, environment) and answers like the fake device."""

    def __init__(self, device=None, answer=None):
        self.device, self.answer, self.calls = device or FakeDevice(), answer, []

    def __call__(self, argv, **kwargs):
        self.calls.append((list(map(str, argv)), kwargs))
        return self.answer(argv, **kwargs) if self.answer else self.device(argv, **kwargs)


def pane(platform, run_dir=None):
    return {"QA_ROLE": f"exec-{platform}", **({"QA_RUN_DIR": str(run_dir)} if run_dir else {})}


# --- registry loader -------------------------------------------------------------------------------------

def test_registry_loader_with_and_without_a_password(deployed):
    registry(deployed, password=None)
    assert [a["alias"] for a in common.account_registry(deployed)] == ["A", "B"]
    assert common.account_password(deployed, "B") is None and common.account_password(deployed, "nobody") is None
    assert account_mask.load(deployed) == [{"alias": "A", "identifier": "qa+a@example.com"},
                                           {"alias": "B", "identifier": IDENTIFIER}]  # unchanged without passwords
    registry(deployed)
    entries = common.account_registry(deployed)
    assert all("password" not in e for e in entries) and PASSWORD not in json.dumps(entries)
    assert common.account_password(deployed, "B") == PASSWORD
    assert {"alias": "B", "identifier": PASSWORD, "kind": "password"} in account_mask.load(deployed)
    (deployed / REGISTRY).chmod(0o644)  # readable by other users: never typed or injected until fixed
    with pytest.raises(HarnessError, match="chmod 600") as refused:
        common.account_password(deployed, "B")
    assert PASSWORD not in str(refused.value) and "644" in common.registry_mode_problem(deployed)
    registry(deployed, password="abc")
    with pytest.raises(HarnessError, match="shorter than 4") as short:
        common.account_password(deployed, "B")
    assert "abc" not in str(short.value).replace("characters", "")
    assert all(a.get("kind") != "password" for a in account_mask.load(deployed))  # too short to mask: never used
    registry(deployed, password=12345678)
    with pytest.raises(HarnessError, match="not a string"):
        common.account_password(deployed, "B")


def test_device_account_never_returns_the_password(exec_run, deployed, monkeypatch, capsys):
    registry(deployed)
    state.assign_account(exec_run, "android", "B", deployed)
    entry = devices.account(exec_run, "android", "B", deployed)
    assert entry["identifier"] == IDENTIFIER and entry["password_stored"] is True
    assert PASSWORD not in json.dumps(entry) and "password" not in entry
    monkeypatch.setattr(qa, "ROOT", deployed)
    monkeypatch.setattr(exec_cli, "ROOT", deployed)
    assert qa.main(["device", "account", str(exec_run), "--platform", "android", "--alias", "B"]) == 0
    printed = capsys.readouterr().out
    assert IDENTIFIER in printed and PASSWORD not in printed and '"password_stored": true' in printed
    registry(deployed, password=None)
    assert devices.account(exec_run, "android", "B", deployed)["password_stored"] is False


# --- typing -------------------------------------------------------------------------------------------------

def test_android_input_text_escapes_for_the_device_shell():
    assert devices.android_input_text("abc123") == "input text 'abc123'"
    assert devices.android_input_text("a b") == "input text 'a%sb'"  # input text's own escape for a space
    assert devices.android_input_text("it's") == "input text 'it'\\''s'"  # close, escaped quote, reopen
    assert devices.android_input_text('&;|<>$`"\\*?(){}[]~#!') == "input text '&;|<>$`\"\\*?(){}[]~#!'"
    for refused, why in (("p%s1234", "'%s'"), ("zażółć12", "printable ASCII"), ("tab\there", "printable ASCII")):
        with pytest.raises(HarnessError, match=why) as error:
            devices.android_input_text(refused)
        assert refused not in str(error.value)
    # what the device's sh makes of it: one argument, the password with %s for the space
    line = devices.android_input_text(PASSWORD)
    argv = subprocess.run(["/bin/sh", "-c", f"printf '%s\\n' {line[len('input text '):]}"], capture_output=True,
                          text=True, timeout=10, check=True).stdout.rstrip("\n")
    assert argv == PASSWORD.replace(" ", "%s")


def test_type_secret_on_android_sends_the_line_on_stdin_and_prints_only_typed(exec_run, deployed):
    registry(deployed)
    state.assign_account(exec_run, "android", "B", deployed)
    devices.reserve(exec_run, "android", None, deployed, FakeDevice())
    fake = Recorder()
    assert devices.type_secret(exec_run, "android", "B", deployed, fake, pane("android", exec_run)) == "typed"
    argv, kwargs = fake.calls[-1]
    assert argv[0] == "adb" and argv[-1] == "shell" and not any(PASSWORD in a for a in argv)  # not in the process list
    assert kwargs["input"] == devices.android_input_text(PASSWORD) + "; exit $?\n"
    assert not (exec_run / "device-session-android.json").read_text().count(PASSWORD)  # nothing recorded


def test_type_secret_refuses_other_roles_runs_and_accounts(exec_run, deployed):
    registry(deployed)
    state.assign_account(exec_run, "android", "B", deployed)
    devices.reserve(exec_run, "android", None, deployed, FakeDevice())
    fake = Recorder()
    for env, why in (({}, "executor's pane"), ({"QA_ROLE": "exec-ios"}, "executor's pane"),
                     (pane("android", deployed / "runs"), "QA_RUN_DIR")):
        with pytest.raises(HarnessError, match=why):
            devices.type_secret(exec_run, "android", "B", deployed, fake, env)
    with pytest.raises(HarnessError, match="not an account of this run"):
        devices.type_secret(exec_run, "android", "nobody", deployed, fake, pane("android"))
    state.assign_account(exec_run, "android", "A", deployed)
    with pytest.raises(HarnessError, match="human_auth_required"):  # no stored password: the tester signs in
        devices.type_secret(exec_run, "android", "A", deployed, fake, pane("android"))
    with pytest.raises(HarnessError, match="phone only"):
        state.assign_account(exec_run, "android", "B", deployed)
        devices.type_secret(exec_run, "android", "B", deployed, fake, pane("android"), target="simulator")
    assert not [c for c in fake.calls if "input" in c[1]]  # nothing was typed


def test_type_secret_errors_never_carry_the_password(exec_run, deployed):
    registry(deployed)
    state.assign_account(exec_run, "android", "B", deployed)
    devices.reserve(exec_run, "android", None, deployed, FakeDevice())
    echo = Recorder(answer=lambda argv, **kw: done("", 1, f"Error: cannot type {kw.get('input')}"))
    with pytest.raises(HarnessError, match="adb shell input text failed") as failed:
        devices.type_secret(exec_run, "android", "B", deployed, echo, pane("android"))
    assert PASSWORD not in str(failed.value) and "%s".join(PASSWORD.split(" ")) not in str(failed.value)

    def hang(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, 60)  # its text holds the command line
    with pytest.raises(HarnessError, match="timed out") as slow:
        devices.type_secret(exec_run, "android", "B", deployed, hang, pane("android"))
    assert PASSWORD not in str(slow.value)


def test_type_secret_on_ios_types_in_the_runs_agent_device_session(both_run, deployed, monkeypatch, capsys):
    registry(deployed)
    state.assign_account(both_run, "ios", "B", deployed)
    devices.reserve(both_run, "ios", None, deployed, FakeIPhone())
    fake = Recorder(FakeIPhone())
    run_id = json.loads((both_run / "run.json").read_text())["run_id"]
    assert devices.type_secret(both_run, "ios", "B", deployed, fake, pane("ios"), delay_ms=100) == "typed"
    assert fake.calls[-1][0] == ["agent-device", "type", PASSWORD, "--session", f"qa-{run_id}-ios", "--delay-ms", "100"]
    with pytest.raises(HarnessError, match="No simulator is reserved"):
        devices.type_secret(both_run, "ios", "B", deployed, fake, pane("ios"), target="simulator")
    failing = Recorder(answer=lambda argv, **kw: done("", 1, f"could not type {argv[2]} into the field"))
    with pytest.raises(HarnessError, match="agent-device type failed") as failed:
        devices.type_secret(both_run, "ios", "B", deployed, failing, pane("ios"))
    assert PASSWORD not in str(failed.value) and "[password:B]" in str(failed.value)
    # the command line: only "typed" on stdout, from the executor's pane
    monkeypatch.setattr(qa, "ROOT", deployed)
    monkeypatch.setattr(exec_cli, "ROOT", deployed)
    monkeypatch.setattr(subprocess, "run", Recorder(FakeIPhone()))
    monkeypatch.setenv("QA_ROLE", "exec-ios")
    monkeypatch.delenv("QA_RUN_DIR", raising=False)
    assert qa.main(["device", "type-secret", str(both_run), "--platform", "ios", "--alias", "B"]) == 0
    assert capsys.readouterr().out == "typed\n"
    monkeypatch.setenv("QA_ROLE", "exec-android")
    assert qa.main(["device", "type-secret", str(both_run), "--platform", "ios", "--alias", "B"]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "executor's pane" in captured.err and PASSWORD not in captured.err


# --- masking ------------------------------------------------------------------------------------------------

def test_passwords_are_masked_in_text_in_every_encoding(deployed):
    registry(deployed)
    accounts = account_mask.load(deployed)
    once = json.dumps(PASSWORD)[1:-1]
    twice = json.dumps(once)[1:-1]
    for form in (PASSWORD, quote_plus(PASSWORD), once, twice):
        masked, count = account_mask.mask_text(f"user {IDENTIFIER} pw={form} done", accounts)
        assert count == 2 and masked == "user [account:B] pw=[password:B] done", form
    assert account_mask.contains(f"typed {PASSWORD}", accounts) == ["B"]
    # one-time code masking still works next to a stored password
    text, count = account_mask.mask_secrets(f"Your verification code is 482913. Password {PASSWORD}", accounts)
    assert count == 2 and "[code]" in text and "[password:B]" in text and "482913" not in text


def test_passwords_are_masked_in_trees_logs_har_and_ocr(deployed, tmp_path):
    registry(deployed)
    accounts = account_mask.load(deployed)
    tree = {"nodes": [{"index": 0, "rect": {"x": 0, "y": 0, "width": 390, "height": 844}},
                      {"index": 1, "parentIndex": 0, "label": "Password", "value": PASSWORD,
                       "rect": {"x": 20, "y": 300, "width": 350, "height": 44}}]}
    masked, rects, _, count = account_mask.mask_tree(tree, accounts)
    assert count == 1 and PASSWORD not in json.dumps(masked) and rects == [tree["nodes"][1]["rect"]]
    log = tmp_path / "logs/app.log"
    log.parent.mkdir()
    log.write_text(f"I/flutter: login body password={PASSWORD}\n")
    assert account_mask.mask_file(log, accounts) == 1 and PASSWORD not in log.read_text()
    har = tmp_path / "network.har"  # a JSON sign-in body and a form body inside postData text
    har.write_text(json.dumps({"log": {"entries": [
        {"request": {"postData": {"mimeType": "application/json", "text": json.dumps({"email": IDENTIFIER, "password": PASSWORD})}}},
        {"request": {"postData": {"mimeType": "application/x-www-form-urlencoded",
                                  "text": f"username={quote_plus(IDENTIFIER)}&password={quote_plus(PASSWORD)}"}}}]}}))
    assert account_mask.mask_file(har, accounts) == 4
    text = har.read_text()
    assert all(form not in text for form in (PASSWORD, quote_plus(PASSWORD), json.dumps(PASSWORD)[1:-1],
                                             json.dumps(json.dumps(PASSWORD)[1:-1])[1:-1]))
    assert text.count("[password:B]") == 2 and json.loads(text)  # still valid JSON
    ocr = {"width": 1170, "height": 2532, "lines": [{"text": "Password", "box": [60, 860, 200, 40]},
                                                    {"text": PASSWORD, "box": [60, 920, 600, 50]}]}
    assert len(account_mask.ocr_identifier_boxes(ocr, accounts)) == 1


def test_maestro_gets_the_password_in_its_environment_and_its_output_is_masked(exec_run, deployed, tmp_path):
    registry(deployed)
    state.assign_account(exec_run, "android", "B", deployed)
    assert maestro_run.case_account(exec_run, "L-aaaa01", "android") == "B"
    flow = deployed / "automation/maestro/flows/settings/toggles.yaml"
    assert maestro_run.flow_account(exec_run, flow, "android") == "B"
    secrets_env = maestro_run.account_secrets(deployed, "B")
    assert secrets_env == {"MAESTRO_QA_ACCOUNT_PASSWORD": PASSWORD, "MAESTRO_QA_ACCOUNT_IDENTIFIER": IDENTIFIER}
    junit, debug = tmp_path / "junit.xml", tmp_path / "debug"
    seen = {}

    def maestro(argv, **kwargs):
        seen.update(argv=argv, env=kwargs.get("env"))
        debug.mkdir(parents=True, exist_ok=True)
        (debug / "commands-(toggles.yaml).json").write_text(json.dumps([{"command": {"inputTextCommand": {"text": PASSWORD}},
                                                                         "metadata": {"status": "FAILED", "depth": 0,
                                                                                      "error": {"message": f"typed {PASSWORD}"}}}]))
        junit.write_text(f'<testsuites><testsuite tests="1" failures="1" errors="0"><testcase name="t">'
                         f'<failure message="Input text {json.dumps(PASSWORD)[1:-1]} failed"/></testcase></testsuite></testsuites>')
        return done(f"Input text {PASSWORD}\nFAILED", 1)
    argv = maestro_run.maestro_argv("SERIAL", flow, junit, debug, {"APP_ID": "com.example.app"})
    outcome = maestro_run.execute(maestro, argv, junit, debug, 60, flow=flow, secrets_env=secrets_env, root=deployed)
    assert not any(PASSWORD in a for a in seen["argv"]) and seen["env"]["MAESTRO_QA_ACCOUNT_PASSWORD"] == PASSWORD
    assert seen["env"]["PATH"] == os.environ["PATH"]  # the rest of the environment stays
    for path in (junit, debug / "maestro-output.txt", debug / "commands-(toggles.yaml).json"):
        text = path.read_text()
        assert PASSWORD not in text and json.dumps(PASSWORD)[1:-1] not in text and "[password:B]" in text, path.name
    assert PASSWORD not in json.dumps(outcome) and "[password:B]" in outcome["failure"]["message"]
    assert maestro_run.account_secrets(deployed, "A") == {}  # no stored password: nothing injected
    assert maestro_run.account_secrets(deployed, None) == {}


def test_maestro_run_of_a_case_injects_its_accounts_password(exec_run, deployed):
    registry(deployed)
    state.assign_account(exec_run, "android", "B", deployed)
    devices.reserve(exec_run, "android", None, deployed, FakeDevice())
    fake = Recorder()
    result = maestro_run.run(exec_run, "L-aaaa01", "android", root=deployed, runner=fake)
    maestro = [c for c in fake.calls if c[0][0] == "maestro"]
    assert result["status"] == "PASS" and maestro and maestro[0][1]["env"]["MAESTRO_QA_ACCOUNT_PASSWORD"] == PASSWORD
    assert not any(PASSWORD in a for argv, _ in fake.calls for a in argv)


def test_secret_wrappers_inject_the_password_only_as_an_environment_variable(deployed):
    registry(deployed)
    env, secrets = secrets_exec.account_env(deployed, "B")
    assert env == {"QA_ACCOUNT_PASSWORD": PASSWORD, "QA_ACCOUNT_IDENTIFIER": IDENTIFIER} and secrets == [PASSWORD]
    assert secrets_exec.account_env(deployed, "A") == ({}, []) and secrets_exec.account_env(deployed, "nobody") == ({}, [])
    command = {"name": "e2e", "command": ["true"], "account_passwords": {"E2E_PASSWORD": "B"}}
    built, masked = secrets_exec.build_env({}, command, {"PATH": "/bin"}, root=deployed)
    assert built["E2E_PASSWORD"] == PASSWORD and secrets_exec.mask(f"login {PASSWORD}", masked) == "login [REDACTED]"
    with pytest.raises(HarnessError, match="has no password") as missing:
        secrets_exec.build_env({}, dict(command, account_passwords={"E2E_PASSWORD": "A"}), {}, root=deployed)
    assert PASSWORD not in str(missing.value)
    with pytest.raises(HarnessError, match="Invalid environment variable"):
        secrets_exec.build_env({}, dict(command, account_passwords={"bad": "B"}), {}, root=deployed)


def test_api_setup_gets_the_credentials_and_nothing_written_keeps_them(deployed, api_run_dir, monkeypatch, tmp_path):
    import time

    from api_fakes import FakePytest, entry, har, jwt, prepare_test
    from exec_fakes import FakeMCP

    from scripts import api_run
    registry(deployed)
    run = api_run_dir
    state.assign_account(run, "android", "B", deployed)
    prepare_test(run, "test_l_aaaa02_setup.py")

    class Leaky(FakePytest):
        def __call__(self, argv, **kwargs):
            answer = super().__call__(argv, **kwargs)
            answer.stdout += f"POST /login {{\"password\": \"{self.env['QA_ACCOUNT_PASSWORD']}\"}}\n"
            return answer
    fake = Leaky()
    mcp = FakeMCP(har=har(entry(token=jwt(time.time() + 600), channel="app-android")))
    result = api_run.check(run, "L-aaaa02", "android", kind="setup", root=deployed, runner=fake, mcp_factory=mcp)
    assert fake.env["QA_ACCOUNT_PASSWORD"] == PASSWORD and fake.env["QA_ACCOUNT_IDENTIFIER"] == IDENTIFIER
    assert PASSWORD not in json.dumps(result) and PASSWORD not in (run / result["junit"]).read_text()
    assert PASSWORD not in (run / "state-checks/L-aaaa02-android-setup.json").read_text()
    # inside the pytest process: the write log and saved payloads keep no password, whatever key holds it
    monkeypatch.setenv("QA_ACCOUNT", "B")
    monkeypatch.setenv("QA_ACCOUNT_PASSWORD", PASSWORD)
    monkeypatch.setenv("QA_ACCOUNT_IDENTIFIER", IDENTIFIER)
    monkeypatch.setenv("QA_API_REDACT_KEYS", json.dumps(["token"]))
    fields = api_client.written_fields({"email": IDENTIFIER, "password": PASSWORD, "pin": PASSWORD, "marketing": True})
    assert fields == {"email": "[account:B]", "pin": "[password:B]", "marketing": True}
    from scripts import api_pytest_plugin
    monkeypatch.setenv("QA_RUN_DIR", str(tmp_path))
    save = api_pytest_plugin.save_payload.__wrapped__({"case": "L-aaaa02", "run_dir": str(tmp_path)})
    saved = save("login", {"form": {"secret_answer": PASSWORD, "user": IDENTIFIER}}).read_text()
    assert PASSWORD not in saved and IDENTIFIER not in saved and "[password:B]" in saved
    assert api_pytest_plugin.credentials.__wrapped__() == {"identifier": IDENTIFIER, "password": PASSWORD}
    monkeypatch.delenv("QA_ACCOUNT_PASSWORD")
    with pytest.raises(pytest.skip.Exception, match="no stored password"):
        api_pytest_plugin.credentials.__wrapped__()


# --- refusal and guard ------------------------------------------------------------------------------------------

def test_a_result_that_holds_a_password_is_refused(exec_run, deployed):
    registry(deployed)
    result = exec_run / "results/exec-android-b1.json"
    result.write_text(json.dumps({"observed": f"typed {PASSWORD} into the field"}))
    errors = validate_written.validate(result, deployed)
    assert any("test account B" in e for e in errors) and not any(PASSWORD in e for e in errors)
    result.write_text(json.dumps({"observed": "typed the password of B (python3 qa.py device type-secret)"}))
    assert not [e for e in validate_written.validate(result, deployed) if "test account" in e]


@pytest.mark.parametrize("role,payload", [("superagent", {}), ("pane", {}), ("planner", {"agent_type": "planner"})])
def test_nobody_reads_or_edits_the_registry(deployed, role, payload):
    env = {"QA_ROLE": "exec-android"} if role == "pane" else {}
    path = str(deployed / REGISTRY)
    calls = [("Read", {"file_path": path}), ("Read", {"file_path": REGISTRY}),
             ("Grep", {"pattern": "password", "path": "config", "glob": "test-accounts*"}),
             ("Grep", {"pattern": "password", "path": path}), ("Glob", {"pattern": "config/test-accounts*"}),
             ("Edit", {"file_path": path, "old_string": "a", "new_string": "b"}), ("Write", {"file_path": path, "content": "{}"}),
             ("Bash", {"command": f"cat {REGISTRY}"}), ("Bash", {"command": f"head -5 ./{REGISTRY}"}),
             ("Bash", {"command": f"sed -n 1,5p {REGISTRY}"}), ("Bash", {"command": f"jq . {REGISTRY}"}),
             ("Bash", {"command": f"python3 -c \"import json; print(json.load(open('{REGISTRY}')))\""}),
             ("Bash", {"command": f"python3 - <<'EOF'\nprint(open('{REGISTRY}').read())\nEOF"}),
             ("Bash", {"command": "cp config/test-accounts.local.json /tmp/x.json"}),
             ("Bash", {"command": f"python3 qa.py validate bug {REGISTRY}"}),  # unsandboxed: could echo the content
             ("Bash", {"command": f"python3 qa.py ingest --input {REGISTRY}"})]
    for tool, data in calls:
        decision = guards.pre_tool_use({"tool_name": tool, "tool_input": data, "cwd": str(deployed), **payload}, deployed, env)
        assert decision and decision.kind == "deny" and "device type-secret" in decision.reason, (tool, data)


def test_scripts_and_housekeeping_on_the_registry_stay_allowed(deployed):
    for command in ("python3 qa.py device account runs/task-QAT-1/r1 --platform android --alias B",
                    f"chmod 600 {REGISTRY}", f"git rm --cached {REGISTRY}", "python3 qa.py doctor"):
        assert guards.pre_tool_use({"tool_name": "Bash", "tool_input": {"command": command}}, deployed, {}) is None, command
    search = {"tool_name": "Grep", "tool_input": {"pattern": "test-accounts", "path": "scripts"}}
    assert guards.pre_tool_use(search, deployed, {}) is None  # a code search that names the file is no read of it


def test_only_the_platforms_pane_types_a_password(deployed):
    def decide(command, env=None, **payload):
        return guards.pre_tool_use({"tool_name": "Bash", "tool_input": {"command": command}, **payload}, deployed, env or {})
    android = "python3 qa.py device type-secret runs/task-QAT-1/r1 --platform android --alias B"
    ios = "python3 qa.py device type-secret runs/task-QAT-1/r1 --platform ios --alias B"
    assert decide(android, {"QA_ROLE": "exec-android", "QA_MAX_TOOL_CALLS": "500"}) is None
    assert decide(ios, {"QA_ROLE": "exec-ios", "QA_MAX_TOOL_CALLS": "500"}) is None
    for command, env, payload in ((android, {}, {}), (android, {"QA_ROLE": "exec-ios"}, {}), (android, {}, {"agent_type": "exec-api"})):
        decision = decide(command, env, **payload)
        assert decision and decision.kind == "deny" and "executor's pane" in decision.reason
    automation = decide(ios, {"QA_ROLE": "exec-auto"})  # its own guard keeps the automation agent off the phones first
    assert automation and automation.kind == "deny" and "never drives the executors' phones" in automation.reason


# --- doctor and init ------------------------------------------------------------------------------------------

def test_doctor_checks_the_registry_file_and_its_rules(deployed, tmp_path):
    assert doctor.check_account_registry(deployed) == [("OK", "account registry rules", doctor.check_account_registry(deployed)[0][2])]
    registry(deployed, mode=0o644)
    found = {name: (status, detail) for status, name, detail in doctor.check_account_registry(deployed)}
    assert found["account registry mode"][0] == "WARN" and "chmod 600" in found["account registry mode"][1]
    (deployed / REGISTRY).chmod(0o600)
    found = {name: status for status, name, _ in doctor.check_account_registry(deployed)}
    assert found == {"account registry rules": "OK", "account registry mode": "OK"}
    git = ["git", "-c", "user.email=qa@example.invalid", "-c", "user.name=qa", "-c", "commit.gpgsign=false"]
    subprocess.run([*git, "init", "-q", str(deployed)], check=True)
    subprocess.run([*git, "-C", str(deployed), "add", "-f", REGISTRY], check=True)
    found = {name: (status, detail) for status, name, detail in doctor.check_account_registry(deployed)}
    assert found["account registry in git"][0] == "FAIL" and "git rm --cached" in found["account registry in git"][1]
    registry(deployed, password="abc")
    found = {name: (status, detail) for status, name, detail in doctor.check_account_registry(deployed)}
    assert found["account registry passwords"][0] == "WARN" and "abc" not in found["account registry passwords"][1]
    settings = json.loads((deployed / ".claude/settings.json").read_text())
    settings["permissions"]["deny"].remove(f"Read(./{REGISTRY})")
    settings["sandbox"]["filesystem"]["denyRead"].remove(f"./{REGISTRY}")
    (deployed / ".claude/settings.json").write_text(json.dumps(settings))
    status, _, detail = doctor.check_account_registry(deployed)[0]
    assert status == "FAIL" and f"Read(./{REGISTRY})" in detail and "denyRead" in detail


def test_init_sets_the_registry_mode(deployed, tmp_path):
    from conftest import answers, write_answers
    registry(deployed, mode=0o644)
    result = init_project.apply(write_answers(tmp_path, answers()), deployed, change=True)
    assert result["account_registry_mode"] == "set to 600" and (deployed / REGISTRY).stat().st_mode & 0o777 == 0o600
    assert "account_registry_mode" not in init_project.apply(write_answers(tmp_path, answers()), deployed, change=True)


def test_ingest_never_copies_the_registry(deployed, tmp_path):
    from scripts import docs_ingest
    registry(deployed)
    (deployed / "config/notes.md").write_text("# Notes\n\nPlain material.\n")
    report = docs_ingest.ingest([deployed / "config"], tmp_path / "out")
    skipped = {s["source"]: s["reason"] for s in report["skipped"]}
    assert "test-accounts.local.json" in skipped and "never ingested" in skipped["test-accounts.local.json"]
    assert not any(PASSWORD in p.read_text(errors="ignore") for p in (tmp_path / "out").rglob("*") if p.is_file())
