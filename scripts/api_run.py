"""api_run.py: `qa.py api`, the wrapper that runs API tests with the borrowed token (brief section 9, rules 9, 59, 60).

- `tokens <run> [--platform p]`: which session tokens the recent traffic offers (age, time left, subject reference,
  filter headers), never a token value.
- `run <run> <test> [--case L-x] [--platform p] [--kind api|state|setup|restore]`: runs one pytest file from the run
  folder (`automation/api/`) with the API environment injected: base URL and static headers from the profile, the
  token borrowed for the account of the platform (run.json `accounts`), the write methods the tester consented to in
  this run (consents `api-write:<METHOD>`, scope "PATCH /path ..."). Output is masked, JUnit goes to `junit/`, and the
  outcome to `state-checks/<case>-<platform>-<kind>.json` (PASS, FAIL or BLOCKED with what unblocks it).
- `run <run> automation/api/test_<scenario>_payload.py --kind payload --case <scenario> --platform p` (build step 8):
  the test GETs the real response and the `mock_payload` fixture writes `payloads/mocked/<scenario>.json` with one JSON
  subtree changed (mock_payloads.py), for a Map Local rule of the skill qa-mocks.
- `check <run> --case L-x --platform p`: the state check of a `ui+state` case right after its UI step (rule 59): the
  front executor calls it, the runner gives the observation, the test was written beforehand by the API executor
  (`automation/api/test_<case>_state.py`). `setup` and `restore` run `test_<case>_setup.py` and
  `test_restore_<account>.py` the same way (rule 49: the shortest way to the start state; rule 14: restore).

Writes the tests make are logged by the client to `api-writes.jsonl` and recorded in run.json `external_writes`
(planned before the run, done after it, rule 60). Never production (rule 8): the client refuses such hosts.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path

from scripts import api_token, profile as profile_mod
from scripts.common import ROOT, HarnessError, iso, now_utc, parse_iso, read_json, write_json_atomic

KINDS = ("api", "state", "setup", "restore", "payload")  # payload: a mocked body from a real GET (build step 8)
ACCOUNTS = "config/test-accounts.local.json"
WRITE = re.compile(r"\b(POST|PUT|PATCH|DELETE)\s+(/\S*)")


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def test_path(run_dir: Path, case: str | None, kind: str, account: str | None = None) -> Path:
    folder = Path(run_dir) / "automation" / "api"
    if kind == "restore":
        return folder / f"test_restore_{slug(account or 'account')}.py"
    return folder / f"test_{slug(case or 'api')}_{kind}.py"


def account_for(root: Path, run: dict, platform: str | None, alias: str | None) -> dict | None:
    alias = alias or (run.get("accounts") or {}).get(platform or "")
    if not alias:
        return None
    from scripts.common import account_registry
    match = next((a for a in account_registry(root) if a.get("alias") == alias), None)
    if match is None:
        raise HarnessError(f"Account {alias!r} is not in {ACCOUNTS}")
    return match


def resolve_platform(run: dict, data: dict, alias: str | None, platform: str | None) -> str | None:
    """The platform of a request: the given one, else the platform whose run account is the alias. The platform headers
    (`api.platform_headers`) go only with a platform; without them the gateway answered 400 in the step 4 demo."""
    if platform or not (data.get("api") or {}).get("platform_headers"):
        return platform
    matches = sorted(p for p, a in (run.get("accounts") or {}).items() if alias and a == alias)
    if len(matches) == 1:
        return matches[0]
    where = (f"{alias!r} is the run account of {', '.join(matches)}" if matches else
             f"{alias!r} is the run account of no platform" if alias else "no account or platform was given")
    raise HarnessError(f"The request needs the headers of its platform: {where}; give --platform <platform>")


def consented_writes(run: dict) -> list[str]:
    writes = []
    for consent in run.get("consents", []):
        if consent["action"].startswith("api-write"):
            writes += [f"{m} {p}" for m, p in WRITE.findall(consent["scope"])]
    return writes


def _junit(path: Path) -> dict:
    if not path.is_file():
        return {"tests": 0, "failures": 0, "errors": 0, "skipped": 0, "messages": []}
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    counts = {k: sum(int(s.get(k, 0)) for s in suites) for k in ("tests", "failures", "errors", "skipped")}
    counts["messages"] = [(f.get("message") or "")[:300] for f in root.iter() if f.tag in {"failure", "error"}][:5]
    counts["skips"] = [(f.get("message") or "")[:300] for f in root.iter() if f.tag == "skipped"][:3]
    return counts


def _mask(text: str, secrets: list[str]) -> str:
    for value in secrets:
        if value and len(value) >= 8:
            text = text.replace(value, "[REDACTED]")
    return text


def _sanitize_junit(path: Path, bases: list[Path], secrets: list[str]) -> None:
    """pytest writes absolute file locations (a skip's place, a traceback) into the JUnit report, which the run report
    delivers as evidence (gate 11): paths become relative to the run folder or the harness root, secrets are masked."""
    if not path.is_file():
        return
    text = path.read_text(encoding="utf-8", errors="replace")
    prefixes = {f"{str(form).rstrip('/')}/" for base in bases for form in (Path(base), Path(base).resolve())}
    for prefix in sorted(prefixes, key=len, reverse=True):  # the run folder before the root it lives in
        text = text.replace(prefix, "")
    path.write_text(_mask(text, secrets), encoding="utf-8")


def python_for(root: Path) -> str:
    venv = Path(root) / ".venv" / "bin" / "python"
    return str(venv) if venv.is_file() else sys.executable


def dry_run(run_dir: Path, test: Path, root: Path = ROOT, runner=subprocess.run) -> dict:
    """Collect a prepared test without running it: syntax, imports and fixture names (the API executor's own check).
    No token, no request: a setup test would otherwise write before its case."""
    run_dir, root = Path(run_dir), Path(root)
    test = Path(test) if Path(test).is_absolute() else run_dir / test
    if not test.resolve().is_relative_to((run_dir / "automation" / "api").resolve()):
        raise HarnessError("API tests live in automation/api/ of the run folder")
    if not test.is_file():
        return {"test": str(test), "status": "failed", "note": "file not found"}
    argv = [python_for(root), "-m", "pytest", str(test), "--collect-only", "-q", "-p", "scripts.api_pytest_plugin",
            "-p", "no:cacheprovider", "--rootdir", str(test.parent), "-o", "addopts="]
    proc = runner(argv, cwd=str(root), env=dict(os.environ, PYTHONPATH=str(root)), capture_output=True, text=True, timeout=120)
    lines = [line for line in ((proc.stdout or "") + (proc.stderr or "")).splitlines() if line.strip()]
    collected = sum(1 for line in lines if "::" in line)
    ok = proc.returncode == 0 and collected > 0
    return {"test": test.relative_to(run_dir).as_posix(), "status": "ready" if ok else "failed", "collected": collected,
            "note": "collected" if ok else "; ".join(lines[-4:])[:400]}


def run_test(run_dir: Path, test: Path, case: str | None = None, platform: str | None = None, kind: str = "api",
             account_alias: str | None = None, ui_step_at: str | None = None, root: Path = ROOT, runner=subprocess.run,
             mcp_factory=None) -> dict:
    from scripts import state
    if kind not in KINDS:
        raise HarnessError(f"kind is one of {', '.join(KINDS)}")
    run_dir, root = Path(run_dir), Path(root)
    data = profile_mod.load(root)
    if not profile_mod.module_enabled(data, "api"):
        raise HarnessError("The api module is off for this project (python3 qa.py init --change, brief section 3)")
    run = state.load(run_dir, "run.json", root)
    environment = run.get("environment") or data.get("default_environment")
    if profile_mod.is_production(environment or "", data):
        raise HarnessError(f"{environment} is a production environment (rule 8)")
    test = Path(test) if Path(test).is_absolute() else run_dir / test
    if not test.resolve().is_relative_to((run_dir / "automation" / "api").resolve()):
        raise HarnessError("API tests run from automation/api/ of the run folder (moved to the project only through the change list)")
    per_account = f"-{slug(account_alias)}" if kind == "restore" and account_alias else ""  # two accounts never share a record
    platform = resolve_platform(run, data, account_alias, platform)
    label = f"{case or 'api'}-{platform or 'api'}-{kind}{per_account}"
    out = run_dir / "state-checks" / f"{label}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    result = {"case": case, "platform": platform, "kind": kind, "test": test.relative_to(run_dir).as_posix(),
              "checked_at": iso(), "ui_step_at": ui_step_at, "account": account_alias,
              "record": out.relative_to(run_dir).as_posix()}
    if not test.is_file():
        result.update(status="BLOCKED", reason=f"{result['test']} is not prepared",
                      unblock="the API executor writes the test before the batch (orders/exec-api-*)")
        write_json_atomic(out, result)
        return result
    account = account_for(root, run, platform, account_alias)
    result["account"] = account["alias"] if account else None
    api = data.get("api") or {}
    try:
        borrowed = api_token.borrow(data, environment, platform, account, mcp_factory)
    except api_token.TokenUnavailable as exc:
        result.update(status="BLOCKED", reason="no valid session token", unblock=str(exc))
        write_json_atomic(out, result)
        return result
    headers = dict(api.get("headers") or {})
    headers.update((api.get("platform_headers") or {}).get(platform or "", {}))
    flow_headers = api_token.token_filter(data, platform, account)["headers"]  # the same filter as the borrowed token
    writes = consented_writes(run)
    junit = run_dir / "junit" / f"{case or 'api'}-{run['run_id']}-api-{kind}{per_account}-{platform or 'api'}.xml"
    junit.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PYTHONPATH=str(root), QA_API_BASE_URL=api["base_urls"][environment], QA_API_HEADERS=json.dumps(headers),
               QA_API_TOKEN=borrowed["token"], QA_API_WRITES=json.dumps(writes), QA_RUN_DIR=str(run_dir), QA_CASE=case or "",
               QA_PLATFORM=platform or "", QA_ACCOUNT=result["account"] or "", QA_UI_STEP_AT=ui_step_at or iso(),
               QA_API_REDACT_KEYS=json.dumps(api.get("redact_keys") or []), QA_FLOW_HEADERS=json.dumps(flow_headers),
               QA_TOKEN_SUBJECT=borrowed["subject"], QA_API_STATE_FIELDS=json.dumps(api.get("state_fields") or []),
               QA_API_PRODUCTION_MARKERS=json.dumps(data.get("production_markers") or []))  # rule 8 in the client (0.7.6)
    from scripts import account_mask, secrets_exec
    # An API setup that signs in reads QA_ACCOUNT_IDENTIFIER and QA_ACCOUNT_PASSWORD (the `credentials` fixture) when the
    # account has a stored password; the values are masked in the output and the JUnit report (0.7.6, rule 9).
    credentials, passwords = secrets_exec.account_env(root, result["account"])
    env.update(credentials)
    secrets, accounts = [borrowed["token"], *passwords], account_mask.load(root)
    key = f"api:{label}:{int(time.time())}"
    if writes and kind in {"setup", "restore", "api"}:
        state.external_write(run_dir, key, "app", f"API {kind} through {result['test']}", environment or "", root=root)
    log_before = (run_dir / "api-writes.jsonl").read_text(encoding="utf-8").count("\n") if (run_dir / "api-writes.jsonl").is_file() else 0
    argv = [python_for(root), "-m", "pytest", str(test), "-q", "-p", "scripts.api_pytest_plugin", "-p", "no:cacheprovider",
            "--no-header", f"--junitxml={junit}", "--rootdir", str(test.parent), "-o", "addopts="]
    proc = runner(argv, cwd=str(root), env=env, capture_output=True, text=True, timeout=300)
    output = account_mask.mask_text(_mask((proc.stdout or "") + (proc.stderr or ""), secrets), accounts)[0]
    _sanitize_junit(junit, [run_dir, root], secrets)
    account_mask.mask_file(junit, accounts)
    counts = _junit(junit)
    written = []
    if (run_dir / "api-writes.jsonl").is_file():
        written = [json.loads(line) for line in (run_dir / "api-writes.jsonl").read_text(encoding="utf-8").splitlines()[log_before:]]
    if writes and kind in {"setup", "restore", "api"}:
        state.external_write(run_dir, key, status="done" if proc.returncode == 0 else "failed",
                             result=f"{len(written)} writes: " + ", ".join(f"{w['method']} {w['path']} {w['status']}" for w in written)[:300],
                             root=root)
    all_skipped = bool(counts["tests"]) and counts["skipped"] >= counts["tests"]
    status = "PASS" if proc.returncode == 0 and counts["tests"] and not counts["failures"] and not counts["errors"] \
        and not all_skipped else ("FAIL" if counts["failures"] else "BLOCKED")
    result.update(status=status, junit=junit.relative_to(run_dir).as_posix(), tests=counts["tests"], failures=counts["failures"],
                  errors=counts["errors"], messages=[account_mask.mask_text(_mask(m, secrets), accounts)[0] for m in counts["messages"]],
                  token_subject=borrowed["subject"], token_seconds_left=borrowed["seconds_left"], writes=written,
                  output_tail=[line for line in output.splitlines() if line.strip()][-6:])
    if kind == "restore":  # what the restore wrote, field by field (settings, never identifiers)
        result["restored"] = {k: v for w in written if 200 <= int(w.get("status") or 0) < 300 for k, v in (w.get("fields") or {}).items()}
    if status == "BLOCKED" and all_skipped:
        skip = next((m for m in counts["skips"] if m), "the test was skipped")
        result.update(reason=f"the test was skipped: {skip}"[:300],
                      unblock="turn the app's debug proxy on for that platform, repeat the UI step and run the check again"
                      if "no captured traffic" in skip else "remove the skip or fix its condition and run the check again")
    elif status == "BLOCKED":
        result.update(reason="the test did not run to an assertion (collection error, no test or an error before the check)",
                      unblock="fix the test in automation/api/ of the run folder and run it again")
    write_json_atomic(out, result)
    return result


LOOKBACK = timedelta(minutes=15)


def default_since(run_dir: Path, platform: str, root: Path = ROOT, now: datetime | None = None) -> str:
    """Where captured traffic starts when the executor gives no `--ui-step-at`: the start of the platform's running batch,
    but not more than 15 minutes back. "Now" found no request at all in the step 4 demo; the executor passes the case's
    start time, which is the precise point."""
    from scripts import state
    now = now or now_utc()
    run = state.load(run_dir, "run.json", root)
    started = [parse_iso(b["started_at"]) for b in run.get("batches", [])
               if b["platform"] == platform and b["status"] == "running" and b.get("started_at")]
    return iso(max([now - LOOKBACK] + started))


def check(run_dir: Path, case: str, platform: str, kind: str = "state", root: Path = ROOT, runner=subprocess.run,
          mcp_factory=None, ui_step_at: str | None = None, account: str | None = None) -> dict:
    return run_test(run_dir, test_path(run_dir, case, kind, account), case, platform, kind, account,
                    ui_step_at or default_since(run_dir, platform, root), root, runner, mcp_factory)


def restore(run_dir: Path, account: str, platform: str | None = None, root: Path = ROOT, runner=subprocess.run,
            mcp_factory=None) -> dict:
    """Account restore through its prepared test (rule 14). Only an account of this run; writes only within the run's
    api-write consents (the client refuses the rest). Executors run it from a cleanup batch (decision 2026-12-02)."""
    from scripts import devices
    if account not in devices.run_aliases(Path(run_dir)):
        raise HarnessError(f"{account!r} is not a test account of this run; restore only the run's accounts")
    return run_test(run_dir, test_path(run_dir, None, "restore", account), None, platform, "restore", account, iso(), root,
                    runner, mcp_factory)


def render(result: dict) -> str:
    line = " ".join(str(p) for p in (result["kind"], result.get("case"), result.get("platform")) if p) + f": {result['status']}"
    if result["status"] == "BLOCKED":
        return f"{line} ({result['reason']}); unblock: {result['unblock']}; record: {result['record']}"
    first = f"; first failure: {result['messages'][0]}" if result.get("messages") else ""
    return f"{line}; {result['tests']} tests, {result['failures']} failed{first}; evidence: {result['junit']}, {result['record']}"
