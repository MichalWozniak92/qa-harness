"""web.py: the web module (brief sections 8 and 9, build step 7). `python3 qa.py web ...`.

Playwright 1.65.1 and the TypeScript lint of gate 17 are pinned in the harness root's `package.json` and installed
locally (`node_modules/` ignored; decision 2026-12-05). The exec-web pane runs Playwright's test agents as its own
procedure (skill qa-exec-web): its MCP server `playwright-test` drives the browser, the generator writes tests into the
run folder with assertions from the case, the light healer may change locators and waits but never an expected value
(rule 63 as refined on 2026-12-05).

- `setup`: npm ci, the pinned Chromium, the test agents' definitions regenerated into `.cache/playwright-agents/`
  (reference for the skill; a test checks the tool names the skill uses), and the project's `automation/playwright/`
  (configuration and fixtures are harness-managed copies of `templates/playwright/`, the seed is the project's).
- `login` and `state`: a Chromium window with the persistent profile in `.local/chromium/<env>/`, where the tester
  signs in (rule 9), and the exported storage state in `.local/web/<env>-storage-state.json`; roles never read either,
  the wrapper passes the path to the Playwright process.
- `session`: the run's browser session `browser-session-web.json` (environment, base URL, browser and version, viewport,
  whether a stored session exists, the deployed version when the profile names `web.version_path`).
- `smoke`: one page of the environment (gate 3 for web: the app answers).
- `spec`: the Playwright spec of a batch rendered from `plan.json` (the planner's output without exploring the app:
  steps and expected results come from the cases, rule 58), plus the seed and fixtures in the run's test folder.
- `test`, `validate`, `probe`: a test of a case through the Playwright CLI with JUnit, trace, screenshot and the
  accessibility snapshot as evidence (rule 12); three consecutive green runs (gate 17); the mutation probe through a
  route that answers the test's `// qa-mutation:` request (gate 17).
- `promote`: a run test that passed gate 17 and the tester's acceptance of the change list goes to
  `automation/playwright/tests/` (brief section 9).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlsplit

from scripts import evidence_names, profile as profile_mod
from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic, write_text_atomic

PLAYWRIGHT_BIN = "node_modules/.bin/playwright"
PROJECT = "automation/playwright"
TEMPLATES = "templates/playwright"
AGENTS_CACHE = ".cache/playwright-agents"
SESSION = "browser-session-web.json"
MANAGED = ("playwright.config.ts", "tests/fixtures.ts")
NODE_MIN = (22, 13)
CASE_HEADER = re.compile(r"^\s*//\s*qa-case:\s*(L-[0-9a-f]{6,12})\b", re.M)
CHARTER_HEADER = re.compile(r"^\s*//\s*qa-charter:\s*(CH-[0-9]+)\b", re.M)
MUTATION = re.compile(r"^\s*//\s*qa-mutation:\s*(.+)$", re.M)
MUTATION_NONE = re.compile(r"^\s*//\s*qa-mutation-none:\s*(.+)$", re.M)
TIMEOUT = 900


# --- profile ---------------------------------------------------------------------------------------

def settings(data: dict) -> dict:
    web = dict(data.get("web") or {})
    web.setdefault("base_urls", {})
    web.setdefault("allowed_hosts", [])
    web.setdefault("browsers", ["chromium"])
    web.setdefault("viewport", "1440x900")
    web.setdefault("locale", "en-GB")
    return web


def environment(data: dict, name: str | None = None) -> tuple[str, str]:
    """The environment and its base URL (rule 8: never production)."""
    web = settings(data)
    urls = web["base_urls"]
    if not urls:
        raise HarnessError("The profile has no web.base_urls: add the environment's URL with /qa-init --change")
    name = name or data.get("default_environment") or next(iter(urls))
    if name not in urls:
        raise HarnessError(f"web.base_urls has no {name!r} (known: {', '.join(urls)})")
    if profile_mod.is_production(name, data) or any(profile_mod.is_production(part, data)
                                                     for part in re.split(r"[.\-/]", urlsplit(urls[name]).hostname or "")) \
            or any(profile_mod.matches_exact_host(urls[name], m) for m in data.get("production_markers", [])):  # "=host"
        raise HarnessError(f"{name} ({urlsplit(urls[name]).hostname}) matches a production marker (rule 8)")
    return name, urls[name]


def storage_state_path(root: Path, env_name: str) -> Path:
    return Path(root) / ".local/web" / f"{env_name}-storage-state.json"


def profile_dir(root: Path, env_name: str) -> Path:
    return Path(root) / ".local/chromium" / env_name


def allowed_hosts(data: dict, base_url: str) -> list[str]:
    return [urlsplit(base_url).hostname or ""] + list(settings(data)["allowed_hosts"])


# --- node and playwright ---------------------------------------------------------------------------

def _node_version(runner) -> tuple[int, int] | None:
    try:
        proc = runner(["node", "--version"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.match(r"v(\d+)\.(\d+)", (proc.stdout or "").strip())
    return (int(match.group(1)), int(match.group(2))) if match else None


def installed_versions(root: Path) -> dict[str, str | None]:
    wanted = read_json(Path(root) / "package.json").get("devDependencies", {})
    found = {}
    for name in wanted:
        meta = Path(root) / "node_modules" / name / "package.json"
        found[name] = read_json(meta).get("version") if meta.is_file() else None
    return found


def check_install(root: Path) -> list[str]:
    wanted = read_json(Path(root) / "package.json").get("devDependencies", {})
    have = installed_versions(root)
    return [f"{name} {have[name] or 'missing'} (pinned {version})" for name, version in wanted.items() if have[name] != version]


def _playwright(root: Path) -> str:
    path = Path(root) / PLAYWRIGHT_BIN
    if not path.exists():
        raise HarnessError("Playwright is not installed in the harness folder: python3 qa.py web setup")
    return str(path)


def browser_status(root: Path, runner=subprocess.run) -> dict:
    """Whether the Chromium build of the pinned Playwright is in the browser cache (no download)."""
    proc = runner([_playwright(root), "install", "--dry-run", "chromium"], capture_output=True, text=True, timeout=60,
                  cwd=str(root))
    locations = re.findall(r"Install location:\s+(\S+)", proc.stdout or "")
    missing = [loc for loc in locations if not Path(loc).exists()]
    builds = re.findall(r"\(playwright (chromium[\w-]*) v(\d+)\)", proc.stdout or "")
    return {"builds": [f"{n} {v}" for n, v in builds], "missing": missing, "ok": bool(locations) and not missing}


def _helper(root: Path, config: dict, runner=subprocess.run, timeout: int = 120) -> dict:
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, dir=str(_cache(root))) as handle:
        json.dump(config, handle)
        path = handle.name
    try:
        os.chmod(path, 0o600)
        proc = runner(["node", str(Path(root) / "scripts/web_session.mjs"), path], capture_output=True, text=True,
                      timeout=timeout, cwd=str(root))
    except subprocess.TimeoutExpired:
        raise HarnessError(f"the browser helper ({config['command']}) did not finish in {timeout} s") from None
    finally:
        Path(path).unlink(missing_ok=True)
    lines = [line for line in (proc.stdout or "").splitlines() if line.strip().startswith("{")]
    if not lines:
        raise HarnessError(f"the browser helper printed no result: {(proc.stderr or '').strip()[-300:]}")
    result = json.loads(lines[-1])
    if result.get("error") and proc.returncode != 0:
        raise HarnessError(f"browser helper {config['command']}: {result['error']}")
    return result


def _cache(root: Path) -> Path:
    path = Path(root) / ".cache/web"
    path.mkdir(parents=True, exist_ok=True)
    return path


def setup(root: Path = ROOT, runner=subprocess.run, browsers: bool = False, agents: bool = True) -> dict:
    root = Path(root)
    node = _node_version(runner)
    if node is None or node < NODE_MIN:
        raise HarnessError(f"Node {'.'.join(map(str, NODE_MIN))} or newer is needed (found {node}); see README, Requirements")
    report = {"node": ".".join(map(str, node))}
    if check_install(root):
        proc = runner(["npm", "ci", "--no-audit", "--no-fund"], capture_output=True, text=True, timeout=600, cwd=str(root))
        if proc.returncode != 0:
            raise HarnessError(f"npm ci failed: {(proc.stderr or proc.stdout).strip()[-400:]}")
        report["npm"] = "installed"
    else:
        report["npm"] = "up to date"
    problems = check_install(root)
    if problems:
        raise HarnessError("Pinned web tools do not match after npm ci: " + "; ".join(problems))
    status = browser_status(root, runner)
    if not status["ok"] and browsers:
        proc = runner([_playwright(root), "install", "chromium"], capture_output=True, text=True, timeout=900, cwd=str(root))
        if proc.returncode != 0:
            raise HarnessError(f"playwright install chromium failed: {(proc.stderr or proc.stdout).strip()[-300:]}")
        status = browser_status(root, runner)
    report["chromium"] = status["builds"] if status["ok"] else (
        f"missing {', '.join(status['missing'])}: python3 qa.py web setup --browsers (downloads Playwright's Chromium into "
        "the user's browser cache, about 250 MB, after the tester's consent)")
    if agents:
        report["agents"] = regenerate_agents(root, runner)
    report["project"] = scaffold(root)
    return report


def regenerate_agents(root: Path, runner=subprocess.run) -> dict:
    """`init-agents --loop=claude` into .cache/: the reference of the skill qa-exec-web, regenerated after every update
    (brief section 9); the harness never installs these definitions as roles (decision 2026-12-05)."""
    version = installed_versions(root).get("@playwright/test") or "unknown"
    target = Path(root) / AGENTS_CACHE / version
    target.mkdir(parents=True, exist_ok=True)
    (target / "package.json").write_text('{"name": "playwright-agents-reference", "private": true}\n')
    link = target / "node_modules"
    if not link.exists():
        link.symlink_to(Path(root).resolve() / "node_modules")
    proc = runner([str(Path(root).resolve() / PLAYWRIGHT_BIN), "init-agents", "--loop=claude"], capture_output=True,
                  text=True, timeout=120, cwd=str(target))
    if proc.returncode != 0:
        raise HarnessError(f"playwright init-agents failed: {(proc.stderr or proc.stdout).strip()[-300:]}")
    tools = agent_tools(target)
    write_json_atomic(target / "tools.json", tools)
    return {"folder": f"{AGENTS_CACHE}/{version}", "agents": sorted(tools)}


def agent_tools(folder: Path) -> dict[str, list[str]]:
    found = {}
    for path in sorted((Path(folder) / ".claude/agents").glob("playwright-test-*.md")):
        match = re.search(r"^tools:\s*(.+)$", path.read_text(encoding="utf-8"), re.M)
        found[path.stem] = sorted(t.strip() for t in (match.group(1) if match else "").split(",") if t.strip())
    return found


def scaffold(root: Path = ROOT) -> dict:
    """The project's automation/playwright/: managed files follow the template, the seed stays the project's."""
    root = Path(root)
    project, templates = root / PROJECT, root / TEMPLATES
    (project / "tests").mkdir(parents=True, exist_ok=True)
    (project / "specs").mkdir(parents=True, exist_ok=True)
    changed = []
    for rel in MANAGED + ("tests/seed.spec.ts",):
        source, target = templates / rel, project / rel
        if rel not in MANAGED and target.exists():
            continue
        if not target.exists() or target.read_text(encoding="utf-8") != source.read_text(encoding="utf-8"):
            shutil.copyfile(source, target)
            changed.append(f"{PROJECT}/{rel}")
    return {"folder": PROJECT, "written": changed}


# --- tester sign-in and the run's browser session ------------------------------------------------

def login(root: Path = ROOT, env_name: str | None = None, runner=subprocess.run) -> dict:
    data = profile_mod.load(root)
    name, url = environment(data, env_name)
    target = storage_state_path(root, name)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    profile = profile_dir(root, name)
    profile.mkdir(parents=True, exist_ok=True, mode=0o700)
    result = _helper(root, {"command": "login", "profile_dir": str(profile), "url": url, "storage_state": str(target),
                            "timeout_ms": 60000}, runner, timeout=1800)
    return {"environment": name, "storage_state": "saved", "cookies": result.get("state", {}).get("cookies"),
            "note": "the session lives in .local/ (rule 9); roles never read it, the wrapper passes it to Playwright"}


def export_state(root: Path = ROOT, env_name: str | None = None, runner=subprocess.run) -> dict:
    data = profile_mod.load(root)
    name, _ = environment(data, env_name)
    profile = profile_dir(root, name)
    if not profile.is_dir():
        raise HarnessError(f"No browser profile for {name}: the tester signs in first (python3 qa.py web login)")
    target = storage_state_path(root, name)
    result = _helper(root, {"command": "state", "profile_dir": str(profile), "storage_state": str(target),
                            "viewport": _viewport(settings(data)["viewport"])}, runner)
    return {"environment": name, "storage_state": "saved", "cookies": result.get("state", {}).get("cookies")}


def _viewport(value: str) -> dict:
    match = re.fullmatch(r"(\d+)x(\d+)", value or "")
    return {"width": int(match.group(1)), "height": int(match.group(2))} if match else {"width": 1440, "height": 900}


def session(run_dir: Path, root: Path = ROOT, env_name: str | None = None, runner=subprocess.run) -> dict:
    from scripts import state
    run_dir = Path(run_dir).resolve()
    data = profile_mod.load(root)
    run = state.load(run_dir, "run.json", root)
    if "web" not in run["platforms"]:
        raise HarnessError("web is not a platform of this run (gate 13)")
    name, url = environment(data, env_name or run.get("environment"))
    web = settings(data)
    stored = storage_state_path(root, name)
    version = _helper(root, {"command": "version"}, runner).get("browser_version")
    deployed = None
    if web.get("version_path"):
        receipt = _helper(root, {"command": "smoke", "url": url, "viewport": _viewport(web["viewport"]), "timeout_ms": 30000,
                                 "screenshot": str(_cache(root) / "version.png"),
                                 "version_url": url.rstrip("/") + "/" + web["version_path"].lstrip("/"),
                                 "storage_state": str(stored) if stored.is_file() else None}, runner)
        deployed = (receipt.get("version") or {}).get("body")
    data_session = {
        "schema_version": 1, "run_id": run["run_id"], "platform": "web", "environment": name, "base_url": url,
        "browser": {"name": "chromium", "version": version, "headless": True},
        "viewport": web["viewport"], "locale": web["locale"], "allowed_hosts": allowed_hosts(data, url),
        "storage_state": {"present": stored.is_file(),
                          "saved_at": iso(_mtime(stored)) if stored.is_file() else None},
        "build": {"app_id": url, "version_name": deployed, "version_code": None,
                  "source": "version_path" if deployed else "unverified"},
        "reserved_at": iso(), "released_at": None}
    write_json_atomic(run_dir / SESSION, data_session)
    return data_session


def _mtime(path: Path):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)


def load_session(run_dir: Path) -> dict:
    path = Path(run_dir) / SESSION
    if not path.is_file():
        raise HarnessError("No browser session for web: python3 qa.py web session <run>")
    return read_json(path)


MCP_OUTPUT = ".playwright-mcp"  # the pane's MCP server writes page snapshots and console logs to its working folder


def release(run_dir: Path, root: Path = ROOT) -> dict:
    """End the run's browser session. The MCP server's page snapshots and console logs of the site under test (a
    signed-in page may show personal data) go with it; they were never evidence (step 7 demo B: 17 files left in the
    project root)."""
    data = load_session(run_dir)
    data["released_at"] = iso()
    write_json_atomic(Path(run_dir) / SESSION, data)
    output = Path(root) / MCP_OUTPUT
    removed = 0
    if output.is_dir() and not output.is_symlink():
        removed = sum(1 for p in output.rglob("*") if p.is_file())
        shutil.rmtree(output)
    return {"released": True, "mcp_output_removed": removed}


def smoke(run_dir: Path, root: Path = ROOT, path: str = "/", runner=subprocess.run) -> dict:
    run_dir = Path(run_dir).resolve()
    sess = load_session(run_dir)
    out = run_dir / "web-smoke"
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    stored = storage_state_path(root, sess["environment"])
    url = sess["base_url"].rstrip("/") + "/" + path.lstrip("/")
    receipt = _helper(root, {"command": "smoke", "url": url, "viewport": _viewport(sess["viewport"]), "timeout_ms": 45000,
                             "screenshot": str(out / "web-smoke.png"),
                             "storage_state": str(stored) if stored.is_file() else None}, runner)
    final_host = urlsplit(receipt.get("final_url") or "").hostname or ""
    hosts = sess["allowed_hosts"]
    failures = []
    if receipt.get("error"):
        failures.append(receipt["error"])
    if receipt.get("status") is None or receipt["status"] >= 400:
        failures.append(f"main document status {receipt.get('status')}")
    if final_host and not any(final_host == h or final_host.endswith("." + h) for h in hosts if h):
        failures.append(f"the page ended on {final_host}, outside the allowed hosts")
    if not receipt.get("title") and not receipt.get("body_text_length"):
        failures.append("the page has no title and no text")
    result = {"url": url, "result": "PASS" if not failures else "FAIL", "failures": failures,
              "status": receipt.get("status"), "title": receipt.get("title"), "final_url": receipt.get("final_url"),
              "browser_version": receipt.get("browser_version"),
              "console_errors": receipt.get("console_errors", [])[:10], "error_responses": receipt.get("error_responses", [])[:10],
              "screenshot": "web-smoke/web-smoke.png",
              "limitation": "A smoke shows that one page loaded in one browser now; it is not ticket acceptance."}
    write_json_atomic(out / "receipt.json", result)
    return result


# --- spec, tests and evidence -----------------------------------------------------------------------

def run_tests_dir(run_dir: Path) -> Path:
    return Path(run_dir) / PROJECT / "tests"


def spec(run_dir: Path, batch_id: str, root: Path = ROOT) -> dict:
    """The Playwright spec of one web batch from plan.json (the planner's format), the seed and the fixtures."""
    from scripts import state
    run_dir = Path(run_dir).resolve()
    run, plan = state.load(run_dir, "run.json", root), state.load(run_dir, "plan.json", root)
    batch = next((b for b in run.get("batches", []) if b["id"] == batch_id), None)
    if batch is None or batch["platform"] != "web":
        raise HarnessError(f"{batch_id} is not a web batch of the run (python3 qa.py exec plan <run>)")
    cases = {c["id"]: c for c in plan["cases"]}
    tests = run_tests_dir(run_dir)
    tests.mkdir(parents=True, exist_ok=True, mode=0o700)
    shutil.copyfile(Path(root) / TEMPLATES / "tests/fixtures.ts", tests / "fixtures.ts")
    seed = Path(root) / PROJECT / "tests/seed.spec.ts"
    shutil.copyfile(seed if seed.is_file() else Path(root) / TEMPLATES / "tests/seed.spec.ts", tests / "seed.spec.ts")
    lines = [f"# {run.get('issue') or run['run_id']}: web test plan {batch_id}", "",
             "## Application Overview", "",
             "Cases of the accepted plan (plan.json). The expected results come from the requirements registry (rule 58): "
             "never change them to match the application. When the application differs, keep the assertion and report "
             "the case as a FAIL candidate (rule 63).", "", "## Test Scenarios", ""]
    for number, case_id in enumerate(batch["cases"], 1):
        case = cases[case_id]
        lines += [f"### {number}. {case['suite']}", "", "**Seed:** `tests/seed.spec.ts`", "",
                  f"#### {number}.1 {case_id} {case['title']}", "",
                  f"**Case:** `{case_id}` (write `// qa-case: {case_id}` as the test file's first line)", ""]
        if case.get("preconditions") or case.get("setup"):
            lines += [f"**Preconditions:** {' '.join(x for x in (case.get('setup'), case.get('preconditions')) if x)}", ""]
        if case.get("data"):
            lines += [f"**Data:** {case['data']}", ""]
        lines += ["**Steps:**", *[f"{i}. {step}" for i, step in enumerate(case["steps"], 1)], "",
                  "**Expected Results:**", f"- {case['expected']}", f"- Basis: {_basis_text(case)}", ""]
    target = Path(run_dir) / PROJECT / "specs" / f"{batch_id}.md"
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_text_atomic(target, "\n".join(lines))
    return {"spec": target.relative_to(run_dir).as_posix(), "seed": (tests / "seed.spec.ts").relative_to(run_dir).as_posix(),
            "cases": batch["cases"]}


def charter_setup(run_dir: Path, root: Path = ROOT) -> dict:
    """The seed and the fixtures in the run's test folder for an exploratory session (no spec: the charter is the brief)."""
    tests = run_tests_dir(run_dir)
    tests.mkdir(parents=True, exist_ok=True, mode=0o700)
    shutil.copyfile(Path(root) / TEMPLATES / "tests/fixtures.ts", tests / "fixtures.ts")
    seed = Path(root) / PROJECT / "tests/seed.spec.ts"
    shutil.copyfile(seed if seed.is_file() else Path(root) / TEMPLATES / "tests/seed.spec.ts", tests / "seed.spec.ts")
    return {"spec": "(the charter in this order)", "seed": (tests / "seed.spec.ts").relative_to(Path(run_dir)).as_posix()}


def _basis_text(case: dict) -> str:
    basis = case.get("basis")
    return ", ".join(map(str, basis)) if isinstance(basis, list) else str(basis)


def find_test(run_dir: Path, case_id: str, root: Path = ROOT) -> Path:
    """The run's own test of the case first (written in this run), else the project's automation."""
    run_dir = Path(run_dir)
    own = [p for p in sorted(run_tests_dir(run_dir).glob("**/*.spec.ts"))
           if case_id in CASE_HEADER.findall(p.read_text(encoding="utf-8"))]
    if len(own) > 1:
        raise HarnessError(f"{case_id} has {len(own)} tests in the run folder; one test per case")
    if own:
        return own[0]
    from scripts import automation_index
    test = automation_index.web_test(automation_index.lookup(root, case_id))
    if test:
        return Path(root) / test["path"]
    raise HarnessError(f"{case_id} has no Playwright test: none in {PROJECT}/tests/ of the run with `// qa-case: {case_id}` "
                       "and none in the automation index")


def parse_mutation(text: str) -> dict | None:
    """`// qa-mutation: url=<glob> [status=<n>] [body=<json>]` in a test: what the mutation probe answers."""
    match = MUTATION.search(text)
    if not match:
        return None
    spec_text = match.group(1).strip()
    fields = dict(re.findall(r"(\w+)=(\{.*\}|\[.*\]|\S+)", spec_text))
    if "url" not in fields:
        raise HarnessError("`// qa-mutation:` needs url=<glob of the request whose answer the assertion depends on>")
    body = fields.get("body", "{}")
    return {"url": fields["url"], "status": int(fields.get("status", 200)), "body": body,
            "contentType": fields.get("type", "application/json")}


def _env(run_dir: Path, sess: dict, root: Path, test: Path, junit: Path, output: Path, mutation: dict | None) -> dict:
    env = dict(os.environ)
    stored = storage_state_path(root, sess["environment"])
    env.update({"QA_WEB_BASE_URL": sess["base_url"], "QA_WEB_ALLOWED_HOSTS": ",".join(sess["allowed_hosts"][1:]),
                "QA_WEB_TEST_DIR": str(test.parent), "QA_WEB_JUNIT": str(junit), "QA_WEB_OUTPUT": str(output),
                "QA_WEB_VIEWPORT": sess["viewport"], "QA_WEB_LOCALE": sess.get("locale", "en-GB"),
                "QA_RUN_DIR": str(run_dir)})
    if stored.is_file():
        env["QA_WEB_STORAGE_STATE"] = str(stored)
    else:
        env.pop("QA_WEB_STORAGE_STATE", None)
    if mutation:
        env["QA_WEB_MUTATION"] = json.dumps(mutation)
    else:
        env.pop("QA_WEB_MUTATION", None)
    return env


def junit_outcome(path: Path) -> dict:
    """PASS, FAIL or ERROR with the first failure's kind: `assertion` (an expect), `action` (a locator, a wait, a
    navigation) or `skipped`; annotations come as properties (qa-mutation, qa-blocked-navigation)."""
    try:
        tree = ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return {"status": "ERROR", "kind": "no_report", "message": "no JUnit report"}
    cases = list(tree.iter("testcase"))
    properties = {p.get("name"): p.get("value") for p in tree.iter("property")}
    if not cases:
        return {"status": "ERROR", "kind": "no_test", "message": "the report has no test", "properties": properties}
    for case in cases:
        if case.find("skipped") is not None:
            return {"status": "FAIL", "kind": "skipped", "message": "the test was skipped (fixme or skip is never accepted)",
                    "properties": properties}
        failure = case.find("failure") if case.find("failure") is not None else case.find("error")
        if failure is not None:
            message = (failure.get("message") or "") + "\n" + (failure.text or "")
            first = next((line.strip() for line in message.splitlines() if line.strip().startswith("Error")), message.strip()[:200])
            kind = "assertion" if re.search(r"\bexpect\(", message) else "action"
            return {"status": "FAIL", "kind": kind, "message": first[:300], "properties": properties}
    return {"status": "PASS", "kind": None, "message": None, "properties": properties}


def charter_test(run_dir: Path, charter_id: str, name: str) -> Path:
    path = run_tests_dir(run_dir) / Path(name).name
    if not path.is_file() or charter_id not in CHARTER_HEADER.findall(path.read_text(encoding="utf-8")):
        raise HarnessError(f"{path.name} is not a test of {charter_id} in the run (first line // qa-charter: {charter_id})")
    return path


def run_test(run_dir: Path, case_id: str, root: Path = ROOT, label: str = "run", mutation: dict | None = None,
             runner=subprocess.run, ledger: bool = True, test_name: str | None = None) -> dict:
    """One Playwright run of the case's test; evidence under the run's evidence names (brief section 7). A charter's
    finding (`case_id` CH-<n> with `test_name`) runs its reproducing test the same way, without a ledger row."""
    from scripts import execution_ledger, maestro_run
    run_dir = Path(run_dir).resolve()
    sess = load_session(run_dir)
    charter = bool(re.fullmatch(r"CH-[0-9]+", case_id))
    test = charter_test(run_dir, case_id, test_name or "") if charter else find_test(run_dir, case_id, root)
    stamp = time.strftime("%H%M%S")
    stem = (f"{case_id}-{sess['run_id']}-web-{label}-{stamp}" if charter
            else evidence_names.stem(case_id, sess["run_id"], "web", f"{label}-{stamp}"))
    ledger = ledger and not charter
    junit = run_dir / "junit" / f"{stem}.xml"
    output = (run_dir / "artifacts" / case_id / "web" if charter else evidence_names.artifacts_dir(run_dir, case_id, "web")) \
        / f"playwright-{label}-{stamp}"
    junit.parent.mkdir(parents=True, exist_ok=True)
    output.mkdir(parents=True, exist_ok=True)
    started = iso()
    argv = [_playwright(root), "test", str(test), "--config", str(Path(root) / PROJECT / "playwright.config.ts")]
    try:
        proc = runner(argv, capture_output=True, text=True, timeout=TIMEOUT, cwd=str(root),
                      env=_env(run_dir, sess, root, test, junit, output, mutation))
        console = (proc.stdout or "")[-4000:]
    except subprocess.TimeoutExpired:
        console = "timed out"
    ended = iso()
    outcome = junit_outcome(junit)
    evidence = [junit.relative_to(run_dir).as_posix()] if junit.is_file() else []
    shots, trees, traces = [], [], []
    for index, png in enumerate(sorted(output.glob("**/*.png")), 1):
        target = run_dir / "screenshots" / f"{stem}-{index}.png"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(png, target)
        shots.append(target.relative_to(run_dir).as_posix())
    for snap in sorted(output.glob("**/aria-snapshot.yml")):
        target = run_dir / "a11y" / f"{stem}.yml"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(snap, target)
        trees.append(target.relative_to(run_dir).as_posix())
    traces = [p.relative_to(run_dir).as_posix() for p in sorted(output.glob("**/trace.zip"))]
    write_text_atomic(output / "console.txt", console)
    result = {"case_id": case_id, "platform": "web", "label": label, "status": outcome["status"],
              "failure": None if outcome["status"] == "PASS" else {"kind": outcome["kind"], "message": outcome["message"]},
              "test": _display(test, run_dir, root), "junit": evidence[0] if evidence else None, "screenshots": shots,
              "a11y": trees, "traces": traces, "started": started, "ended": ended,
              "blocked_navigation": (outcome.get("properties") or {}).get("qa-blocked-navigation"),
              "mutation_hit": "qa-mutation" in (outcome.get("properties") or {}),
              "evidence": outcome["status"] == "PASS", "build": (sess.get("build") or {}).get("version_name") or sess["base_url"]}
    if outcome["status"] == "FAIL" and outcome["kind"] == "assertion" and not mutation:
        result["note"] = ("The application differs from the expected result in an assertion: keep the assertion and report "
                          "the case as a FAIL candidate for log triage (rule 63); never change the expected value.")
    write_json_atomic(output / "result.json", result)
    result["collector_summary"] = collect(run_dir, case_id, sess["run_id"], output, started, ended, outcome["status"])
    if ledger and outcome["status"] in {"PASS", "FAIL"}:
        maestro_run.log_runner_row(run_dir, execution_ledger.runner_row(
            case_id, "web", sess["run_id"], result["build"], outcome["status"], False, "task" if label == "run" else label,
            "browser", result["test"], _sha(test), result["junit"], maestro_run.seconds_between(started, ended),
            executed_by="playwright"))
    return result


def trace_events(trace: Path, hosts: list[str] | None = None) -> dict:
    """Console errors and failed requests from a Playwright trace (stdlib zip and NDJSON, no model; rule 51); requests
    are reduced to origin and path, never bodies or query strings (rule 9)."""
    import zipfile
    console, network = [], []
    try:
        with zipfile.ZipFile(trace) as archive:
            names = archive.namelist()
            for name in [n for n in names if n.endswith(".trace")]:
                for line in archive.read(name).decode("utf-8", "replace").splitlines():
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if event.get("type") == "console" and event.get("messageType") in {"error", "assert"}:
                        console.append(str(event.get("text") or "")[:300])
                    elif event.get("type") == "event" and event.get("method") == "pageError":
                        console.append(str((event.get("params") or {}).get("error", {}).get("message", "page error"))[:300])
            for name in [n for n in names if n.endswith(".network")]:
                for line in archive.read(name).decode("utf-8", "replace").splitlines():
                    try:
                        snapshot = (json.loads(line).get("snapshot") or {})
                    except ValueError:
                        continue
                    status = (snapshot.get("response") or {}).get("status")
                    url = (snapshot.get("request") or {}).get("url") or ""
                    parts = urlsplit(url)
                    if isinstance(status, int) and (status >= 400 or status == -1) and parts.hostname:
                        if hosts and not any(parts.hostname == h or parts.hostname.endswith("." + h) for h in hosts if h):
                            continue
                        port = f":{parts.port}" if parts.port else ""
                        network.append(f"{status} {(snapshot.get('request') or {}).get('method', 'GET')} "
                                       f"{parts.scheme}://{parts.hostname}{port}{parts.path}")
    except (zipfile.BadZipFile, OSError, KeyError):
        return {"console": [], "network": [], "note": "trace unreadable"}
    return {"console": console[:50], "network": network[:50]}


def collect(run_dir: Path, case_id: str, run_id: str, output: Path, start: str, end: str, status: str) -> str:
    """collector-summary.json of a web case (gate 9: a FAIL from execution has one): runner artifacts, console errors
    and failed requests of the environment's hosts from the trace."""
    run_dir = Path(run_dir)
    folder = output.parent
    sess = load_session(run_dir)
    lines_file = output / "trace-errors.txt"
    error_lines, texts = [], []
    for trace in sorted(output.glob("**/trace.zip")):
        events = trace_events(trace, sess.get("allowed_hosts"))
        texts += [f"console: {c}" for c in events["console"]] + [f"network: {n}" for n in events["network"]]
    write_text_atomic(lines_file, "\n".join(texts) + ("\n" if texts else ""))
    rel_lines = lines_file.relative_to(run_dir).as_posix()
    error_lines = [{"file": rel_lines, "line": number, "text": evidence_names.relative_paths(text, run_dir)[:300]}
                   for number, text in enumerate(texts, 1)][:30]
    files = [{"path": p.relative_to(run_dir).as_posix(), "bytes": p.stat().st_size,
              "kind": {".zip": "trace", ".png": "screenshot", ".yml": "a11y", ".txt": "log", ".json": "result"}.get(p.suffix, "file")}
             for p in sorted(output.rglob("*")) if p.is_file()]
    summary = {"schema_version": 1, "run_id": run_id, "case_id": case_id, "platform": "web", "status": status,
               "window": {"start": start, "end": end}, "crash": False, "anr": None, "app_frames": [],
               "error_lines": error_lines, "files": files, "kept": "all",
               "notes": ["Browser console errors and failed requests of the environment's hosts from the Playwright trace."]}
    target = folder / "collector-summary.json"
    write_json_atomic(target, summary)
    return target.relative_to(run_dir).as_posix()


def _display(test: Path, run_dir: Path, root: Path) -> str:
    test = Path(test).resolve()
    for base, prefix in ((Path(run_dir).resolve(), "<run>/"), (Path(root).resolve(), "")):
        if test.is_relative_to(base):
            return prefix + test.relative_to(base).as_posix()
    return test.name


def _sha(path: Path) -> str:
    import hashlib
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]


def suite_run(root: Path, test: Path, junit: Path, output: Path, env_name: str, base_url: str, runner=subprocess.run,
              timeout: int = TIMEOUT) -> dict:
    """One Playwright test of a suite (`qa.py suite <name> --platform web`), in maestro_run.execute's outcome shape."""
    data = profile_mod.load(root)
    sess = {"environment": env_name, "base_url": base_url, "allowed_hosts": allowed_hosts(data, base_url),
            "viewport": settings(data)["viewport"], "locale": settings(data)["locale"]}
    output.mkdir(parents=True, exist_ok=True)
    started = iso()
    try:
        runner([_playwright(root), "test", str(test), "--config", str(Path(root) / PROJECT / "playwright.config.ts")],
               capture_output=True, text=True, timeout=timeout, cwd=str(root),
               env=_env(output.parent, sess, root, test, junit, output, None))
    except subprocess.TimeoutExpired:
        pass
    outcome = junit_outcome(junit)
    passed = outcome["status"] == "PASS"
    return {"passed": passed, "started": started, "ended": iso(), "exit_code": 0 if passed else 1,
            "failure": None if passed else {"command": outcome["kind"], "message": outcome["message"]}}


def validate(run_dir: Path, case_id: str, root: Path = ROOT, runs: int = 3, runner=subprocess.run) -> dict:
    """Three consecutive green runs of the same test (gate 17); a red run restarts nothing, it is the verdict."""
    run_dir = Path(run_dir).resolve()
    test = find_test(run_dir, case_id, root)
    outcomes = []
    for number in range(1, runs + 1):
        outcome = run_test(run_dir, case_id, root, label=f"validate{number}", runner=runner)
        outcomes.append({"run": number, "status": outcome["status"], "junit": outcome["junit"],
                         "failure": outcome["failure"]})
        if outcome["status"] != "PASS":
            break
    green = len(outcomes) == runs and all(o["status"] == "PASS" for o in outcomes)
    record = {"case_id": case_id, "platform": "web", "test": _display(test, run_dir, root), "test_sha": _sha(test),
              "runs": outcomes, "consecutive_green": sum(1 for _ in _leading_green(outcomes)), "passed": green,
              "validated_at": iso()}
    target = run_dir / "automation-validation" / f"{case_id}-web.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(target, record)
    return record


def _leading_green(outcomes: list[dict]):
    for outcome in outcomes:
        if outcome["status"] != "PASS":
            return
        yield outcome


def probe(run_dir: Path, case_id: str, root: Path = ROOT, runner=subprocess.run) -> dict:
    """The mutation probe of gate 17 for a Playwright test: the route of `// qa-mutation:` answers the request the
    assertion depends on; `killed_in_assertion` proves the assertion reads the data, `survived` fails the gate."""
    run_dir = Path(run_dir).resolve()
    test = find_test(run_dir, case_id, root)
    text = test.read_text(encoding="utf-8")
    none = MUTATION_NONE.search(text)
    mutation = parse_mutation(text)
    stamp = time.strftime("%Y%m%dT%H%M%S")
    record = {"case_id": case_id, "platform": "web", "test": _display(test, run_dir, root), "flow_sha": _sha(test),
              "probed_at": iso()}
    if mutation is None:
        record.update(verdict="not_applicable", reason=none.group(1).strip() if none else None)
        if not none:
            record["verdict"] = "missing"
            record["reason"] = "the test has neither `// qa-mutation:` nor `// qa-mutation-none: <reason>` (gate 17)"
    else:
        outcome = run_test(run_dir, case_id, root, label="probe", mutation=mutation, runner=runner, ledger=False)
        if not outcome["mutation_hit"]:
            verdict = "inconclusive"
        elif outcome["status"] == "PASS":
            verdict = "survived"
        elif (outcome["failure"] or {}).get("kind") == "assertion":
            verdict = "killed_in_assertion"
        else:
            verdict = "failed_elsewhere"
        record.update(verdict=verdict, mutation={"url": mutation["url"], "status": mutation["status"]},
                      junit=outcome["junit"], failure=outcome["failure"])
    target = run_dir / "automation-probes" / f"{case_id}-web-{stamp}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(target, record)
    return record


def promote(run_dir: Path, case_id: str, root: Path = ROOT, by: str = "superagent") -> dict:
    """The run's test of the case into the project's suite after gate 17 (brief section 9: through the change list)."""
    from scripts import automation_index, automation_lint
    run_dir = Path(run_dir).resolve()
    test = find_test(run_dir, case_id, root)
    if not Path(test).resolve().is_relative_to(run_dir):
        raise HarnessError(f"{case_id}'s test is already in the project's suite")
    gate = automation_lint.web_gate(run_dir, case_id, root)
    if not gate["passed"]:
        raise HarnessError("Gate 17 is not met for the web test:\n  " + "\n  ".join(
            f"{c['check']}: {c['detail']}" for c in gate["checks"] if not c["ok"]))
    target = Path(root) / PROJECT / "tests" / test.name
    if target.exists() and target.read_text(encoding="utf-8") != test.read_text(encoding="utf-8"):
        raise HarnessError(f"{target.relative_to(root)} exists with other content; rename the run's test first")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(test, target)
    index = automation_index.build(root)
    return {"case_id": case_id, "promoted": target.relative_to(root).as_posix(), "by": by,
            "index_entries": len(index.get("entries") or {})}


# --- command line ------------------------------------------------------------------------------------

def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    from scripts import run_folder
    parser = argparse.ArgumentParser(prog="qa.py web", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="op", required=True)
    o = sub.add_parser("setup"); o.add_argument("--browsers", action="store_true"); o.add_argument("--no-agents", action="store_true")
    for name in ("login", "state"):
        o = sub.add_parser(name); o.add_argument("--env")
    o = sub.add_parser("session"); o.add_argument("run"); o.add_argument("--env")
    o = sub.add_parser("release"); o.add_argument("run")
    o = sub.add_parser("smoke"); o.add_argument("run"); o.add_argument("--path", default="/")
    o = sub.add_parser("spec"); o.add_argument("run"); o.add_argument("--batch", required=True)
    for name in ("test", "validate", "probe"):
        o = sub.add_parser(name); o.add_argument("run"); o.add_argument("--case", required=name != "test")
        if name == "test":
            o.add_argument("--label", default="run"); o.add_argument("--charter"); o.add_argument("--test")
    o = sub.add_parser("promote"); o.add_argument("run"); o.add_argument("--case", required=True); o.add_argument("--by", required=True)
    args = parser.parse_args(argv)
    if args.op == "setup":
        out = setup(root, browsers=args.browsers, agents=not args.no_agents)
    elif args.op == "login":
        out = login(root, args.env)
    elif args.op == "state":
        out = export_state(root, args.env)
    else:
        run_dir = run_folder.resolve_run(root, args.run)
        if args.op == "session":
            out = session(run_dir, root, args.env)
        elif args.op == "release":
            out = release(run_dir, root)
        elif args.op == "smoke":
            out = smoke(run_dir, root, args.path)
        elif args.op == "spec":
            out = spec(run_dir, args.batch, root)
        elif args.op == "test":
            if bool(args.case) == bool(args.charter) or (args.charter and not args.test):
                raise HarnessError("web test takes --case L-<id>, or --charter CH-<n> --test <file name> for a finding")
            out = run_test(run_dir, args.case or args.charter, root, args.label, test_name=args.test)
        elif args.op == "validate":
            out = validate(run_dir, args.case, root)
        elif args.op == "probe":
            out = probe(run_dir, args.case, root)
        else:
            out = promote(run_dir, args.case, root, args.by)
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0
