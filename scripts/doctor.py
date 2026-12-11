"""qa.py doctor: local setup checks for the enabled modules only (gate 25) and device health (gate 28).

Each check returns (status, name, detail) with status OK, WARN or FAIL. Doctor never changes the
system: version commands and DevToolsSecurity -status are read-only (memory: no bare system tool calls).
"""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

from scripts import keychain, profile as profile_mod, tool_versions
from scripts.common import ROOT, HarnessError, read_json

HOME = Path.home()
CORE_DENY = ["Agent(fork)", "Bash(security find-generic-password:*)", "Read(./.local/**)", "Read(**/source/raw/**)"]
CORE_ENV = {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "CLAUDE_CODE_FORK_SUBAGENT": "0", "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH": "1",
            "DISABLE_AUTOUPDATER": "1"}  # Claude Code never updates itself in a harness session (decision 2026-12-01)


def _git(root: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=20)
    return proc.stdout if proc.returncode == 0 else ""


def check_python() -> list:
    ok = sys.version_info >= (3, 11)
    return [("OK" if ok else "FAIL", "python", f"{sys.version.split()[0]} (needs 3.11+, sqlite FTS5)")]


def check_profile(root: Path) -> tuple[list, dict | None]:
    if not profile_mod.has_project(root):
        return [("WARN", "profile", "template mode: config/project.json is missing; /qa-init creates it in a deployment")], None
    try:
        data = profile_mod.load(root)
    except HarnessError as exc:
        return [("FAIL", "profile", str(exc))], None
    results = [("OK", "profile", f"modules: {', '.join(data['modules'])}")]
    required = {
        "project_slug": data["project_slug"], "project_name": data["project_name"],
        "tracker.project_key": data["tracker"]["project_key"], "environments": data["environments"],
        "default_environment": data["default_environment"],
    }
    missing = [name for name, value in required.items() if not value]
    if data["project_slug"] in profile_mod.RESERVED_SLUGS:
        results.append(("FAIL", "profile.project_slug", f"{data['project_slug']!r} is reserved for building the template"))
    if missing:
        results.append(("FAIL", "profile.required", "empty: " + ", ".join(missing)))
    if not data["ai_policy"]["confirmed"]:
        results.append(("FAIL", "profile.ai_policy", "the client's AI and data policy is not confirmed (rule 25)"))
    if any(v is None for v in data["run_budget"].values()):
        results.append(("FAIL", "profile.run_budget", "tokens, cost_usd and minutes must be set (rule 44)"))
    later = {"scenario_limit": data["scenario_limit"], "suite_pr_max_minutes": data["suite_pr_max_minutes"]}
    unset = [name for name, value in later.items() if value is None]
    if unset:
        results.append(("WARN", "profile.interview", "not set yet: " + ", ".join(unset)))
    return results, data


def check_versions(root: Path, modules: list[str], runner=tool_versions.run_version_command) -> list:
    data = tool_versions.load(root)
    results = []
    for row in tool_versions.compare_installed(data, modules, root, runner):
        if row["state"] == "ok":
            results.append(("OK", f"version {row['tool']}", row["installed"]))
        elif row["state"] == "skipped":
            results.append(("OK", f"version {row['tool']}", f"pinned {row['pinned']} (not checked locally)"))
        elif row["state"] == "missing":
            hint = ("; create the test venv: python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt"
                    if data["tools"][row["tool"]]["version_command"].startswith(".venv/") else "")
            results.append(("FAIL", f"version {row['tool']}", f"not found; pinned {row['pinned']}{hint}"))
        else:
            results.append(("FAIL", f"version {row['tool']}", f"installed {row['installed']}, pinned {row['pinned']}"))
    age = tool_versions.last_check_age_days(root)
    if age is None or age > 7:
        results.append(("WARN", "update check", "no qa.py update --check in the last 7 days; run it between tasks"))
    return results


def remotes(root: Path) -> dict:
    """{name: {"fetch": url, "push": url}} from git remote -v."""
    found: dict = {}
    for line in _git(root, "remote", "-v").splitlines():
        parts = line.split()
        if len(parts) >= 3:
            found.setdefault(parts[0], {})[parts[2].strip("()")] = parts[1]
    return found


def _pushes_disabled(url: str) -> bool:
    """A push URL that is neither a URL, an scp-like address nor a path cannot send anything."""
    return "://" not in url and "@" not in url and ":" not in url and not Path(url).expanduser().exists()


def _local_repo(url: str) -> bool:
    path = Path(url).expanduser()
    return "://" not in url and path.is_dir() and ((path / ".git").exists() or (path / "HEAD").is_file())


def check_remotes(root: Path, data: dict | None, defaults: dict, listing: dict | None = None) -> list:
    listing = remotes(root) if listing is None else listing
    template = (data or defaults)["template_remote"]
    deployment_pattern = (data or defaults)["allowed_remote_pattern"]
    if not listing:
        return [("WARN", "remote", "no git remote configured; nothing leaves this Mac")]
    results = []
    for name, urls in sorted(listing.items()):
        urls = urls if isinstance(urls, dict) else {"fetch": urls, "push": urls}
        fetch, push = urls.get("fetch", ""), urls.get("push", urls.get("fetch", ""))
        if data is None or name == template["name"]:
            pattern, expected = template["pattern"], "template account"
        else:
            pattern, expected = deployment_pattern, "company organization (allowed_remote_pattern)"
        if _pushes_disabled(push) and push != fetch:
            if re.match(template["pattern"], fetch, re.I) or re.match(deployment_pattern, fetch, re.I) or _local_repo(fetch):
                results.append(("OK", f"remote {name}", f"{fetch} (pushes disabled)"))
            else:
                results.append(("FAIL", f"remote {name}", f"{fetch} does not match the {expected}"))
            continue
        if data is not None and _local_repo(push):
            results.append(("WARN", f"remote {name}", f"{push} is a local repository (temporary build remote); remove it when done"))
            continue
        ok = re.match(pattern, push, re.I)
        results.append(("OK" if ok else "FAIL", f"remote {name}", push if ok else f"{push} does not match the {expected}"))
    return results


def _read_json_quiet(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def check_isolation(root: Path, home: Path = HOME) -> list:
    """Rule 64: no auto memory, no global Claude content acting in every project."""
    results = []
    project = _read_json_quiet(Path(root) / ".claude/settings.json")
    local = _read_json_quiet(Path(root) / ".claude/settings.local.json")
    memory_off = project.get("autoMemoryEnabled") is False and local.get("autoMemoryEnabled") is not True \
        and project.get("env", {}).get("CLAUDE_CODE_DISABLE_AUTO_MEMORY") == "1"
    results.append(("OK" if memory_off else "FAIL", "auto memory", "disabled in project settings and env" if memory_off
                    else "auto memory must be off in .claude/settings.json (autoMemoryEnabled false and env) and not re-enabled locally"))
    user = _read_json_quiet(home / ".claude/settings.json")
    if user.get("autoMemoryEnabled", True) is not False:
        results.append(("WARN", "auto memory (user)", "on at user level; project settings override it in harness sessions"))
    if (user.get("env") or {}).get("DISABLE_AUTOUPDATER") != "1":
        results.append(("WARN", "auto-updates (user)", "Claude Code is one installation for every project: a session outside "
                        "the harness may still update it past the pin; set DISABLE_AUTOUPDATER to 1 in the env of "
                        "~/.claude/settings.json to keep the pinned version"))
    claude_md = home / ".claude/CLAUDE.md"
    if claude_md.is_file() and claude_md.read_text(encoding="utf-8", errors="ignore").strip():
        results.append(("WARN", "global CLAUDE.md", f"{claude_md} applies to every project"))
    for kind in ("skills", "agents"):
        folder = home / ".claude" / kind
        names = sorted(p.name for p in folder.iterdir() if not p.name.startswith(".")) if folder.is_dir() else []
        if names:
            results.append(("WARN", f"global {kind}", f"{len(names)} active in every project: {', '.join(names)}"))
    account = _read_json_quiet(home / ".claude.json")
    connectors = sorted(c for c in account.get("claudeAiMcpEverConnected") or [] if isinstance(c, str))
    if connectors:  # build step 4 Y11: claude.ai connectors of the account load in every harness session
        writers = [c for c in connectors if "atlassian" in c.lower()]
        results.append(("WARN", "claude.ai connectors", f"{len(connectors)} of the account load in every session: "
                        f"{', '.join(connectors)}" + (f"; Jira write tools of {', '.join(writers)} are refused by the guard "
                                                      "outside the superagent and while jira_comment_publish is draft"
                                                      if writers else "")))
    servers = sorted((account.get("mcpServers") or {}).keys())
    if servers:
        results.append(("WARN", "global MCP servers", ", ".join(servers)))
    plugins = sorted(k for k, v in (user.get("enabledPlugins") or {}).items() if v)
    if plugins:
        results.append(("WARN", "global plugins", ", ".join(plugins)))
    hooks = sorted((user.get("hooks") or {}).keys())
    if hooks:
        results.append(("WARN", "global hooks", f"user hooks on {', '.join(hooks)} (the herdr integration hook is expected)"))
    needle = re.compile("[\"']find-generic" + "-password[\"']")
    readers = sorted(p.relative_to(root).as_posix() for p in Path(root).glob("scripts/**/*.py")
                     if needle.search(p.read_text(encoding="utf-8")))
    ok = readers == ["scripts/keychain.py"]
    results.append(("OK" if ok else "FAIL", "keychain readers", "only scripts/keychain.py reads the keychain, inside the project namespace"
                    if ok else f"unexpected keychain readers: {readers}"))
    return results


def check_parent_content(root: Path) -> list:
    """Rule 64: Claude Code also loads CLAUDE.md files of parent folders, so the application repository's own
    CLAUDE.md (and .claude/ rules) reach every harness session started in the harness folder."""
    results = []
    for folder in Path(root).resolve().parents:
        for name in ("CLAUDE.md", "CLAUDE.local.md", ".claude/CLAUDE.md"):
            path = folder / name
            if path.is_file() and path.read_text(encoding="utf-8", errors="ignore").strip():
                results.append(("WARN", "parent CLAUDE.md", f"{path} is loaded into harness sessions; check it holds no "
                                "instructions that conflict with the harness, or keep a copy without them"))
        if (folder / ".git").exists():
            rules = folder / ".claude/rules"
            if rules.is_dir() and any(rules.iterdir()):
                results.append(("WARN", "parent .claude/rules", f"{rules} may load into harness sessions"))
            break
    return results


def check_settings(root: Path) -> list:
    settings = _read_json_quiet(Path(root) / ".claude/settings.json")
    problems = []
    deny = settings.get("permissions", {}).get("deny", [])
    problems += [f"missing deny rule {rule}" for rule in CORE_DENY if rule not in deny]
    env = settings.get("env", {})
    problems += [f"env {k} must be {v}" for k, v in CORE_ENV.items() if env.get(k) != v]
    if not settings.get("sandbox", {}).get("enabled"):
        problems.append("sandbox is off")
    if not settings.get("permissions", {}).get("defaultMode"):
        problems.append("no explicit permissions.defaultMode (step 0, A22)")
    return [("FAIL" if problems else "OK", "harness settings", "; ".join(problems) or "deny rules, env, sandbox and mode present")]


REGISTRY = "config/test-accounts.local.json"
REGISTRY_DENY = [f"Read(./{REGISTRY})", f"Edit(./{REGISTRY})"]


def check_account_registry(root: Path) -> list:
    """The test account registry may hold passwords (0.7.6, rule 9): never tracked by git, mode 600, closed to every
    session by deny rules and the sandbox in the project settings and the pane settings; only harness scripts read it."""
    from scripts import common
    root = Path(root)
    results = []
    problems = []
    for rel in (".claude/settings.json", "config/claude/pane-settings.json"):
        settings = _read_json_quiet(root / rel)
        deny = (settings.get("permissions") or {}).get("deny") or []
        problems += [f"{rel} lacks the deny rule {rule}" for rule in REGISTRY_DENY if rule not in deny]
        if f"./{REGISTRY}" not in (((settings.get("sandbox") or {}).get("filesystem") or {}).get("denyRead") or []):
            problems.append(f"{rel} lacks ./{REGISTRY} in sandbox.filesystem.denyRead")
    results.append(("FAIL" if problems else "OK", "account registry rules", "; ".join(problems) or
                    "deny rules and the sandbox close the registry to every session; scripts read it"))
    path = root / REGISTRY
    if not path.is_file():
        return results
    if _git(root, "ls-files", "--", REGISTRY).strip():
        why = (f"{REGISTRY} is tracked by git and may hold passwords: git rm --cached {REGISTRY}, commit, and change "
               "every password that reached a remote")
        results.append(("FAIL", "account registry in git", why))
    problem = common.registry_mode_problem(root)
    results.append(("WARN" if problem else "OK", "account registry mode", problem or "600"))
    try:
        short = sorted(a.get("alias") or "?" for a in common.registry_secrets(root)
                       if isinstance(a.get("password"), str) and len(a["password"]) < common.PASSWORD_MIN_LENGTH)
    except HarnessError as exc:
        return results + [("FAIL", "account registry", str(exc))]
    if short:
        why = (f"{', '.join(short)}: shorter than {common.PASSWORD_MIN_LENGTH} characters, so it cannot be masked; the "
               "harness never types it and the tester signs in")
        results.append(("WARN", "account registry passwords", why))
    return results


def check_workspace(root: Path, home: Path = HOME) -> list:
    """Claude Code keys workspace trust by the git top level (live check, build step 1)."""
    projects = _read_json_quiet(home / ".claude.json").get("projects") or {}
    candidates = {str(Path(root).resolve())}
    top = _git(Path(root), "rev-parse", "--show-toplevel").strip()
    if top:
        candidates.add(str(Path(top).resolve()))
    if any((projects.get(c) or {}).get("hasTrustDialogAccepted") for c in candidates):
        return [("OK", "workspace trust", "accepted")]
    return [("WARN", "workspace trust", "start claude here once and accept the trust dialog; until then project allow rules are ignored")]


def check_git_hooks(root: Path) -> list:
    path = _git(root, "config", "--get", "core.hooksPath").strip()
    if path == ".githooks":
        scope = "for commits that stage core files" if (root / "config/project.json").is_file() else "for every commit"
        return [("OK", "git hooks", f"pre-commit runs the fast harness tests {scope}")]
    return [("WARN", "git hooks", "run: git config core.hooksPath .githooks")]


def check_dev_venv(root: Path, runner=subprocess.run) -> list:
    python = Path(root) / ".venv/bin/python"
    if not python.is_file():
        return [("WARN", "test venv", "python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt")]
    wanted = [line.split("==")[0].strip() for line in (Path(root) / "requirements-dev.txt").read_text(encoding="utf-8").splitlines()
              if line.strip() and not line.startswith("#")] if (Path(root) / "requirements-dev.txt").is_file() else []
    code = "import importlib.metadata as m, sys\nfor n in sys.argv[1:]:\n    try: m.version(n)\n    except m.PackageNotFoundError: print(n)"
    proc = runner([str(python), "-c", code, *wanted], capture_output=True, text=True, timeout=60)
    missing = proc.stdout.split()
    if missing:  # e.g. pytest-xdist after 0.5.7: the hook and upgrade then run the suite serially (10 minutes)
        return [("WARN", "test venv", f"missing {', '.join(missing)}: .venv/bin/pip install -r requirements-dev.txt")]
    return [("OK", "test venv", ".venv has requirements-dev.txt")]


def check_herdr(home: Path = HOME) -> list:
    config = home / ".config/herdr/config.toml"
    text = config.read_text(encoding="utf-8") if config.is_file() else ""
    ok = re.search(r"\[ui\.toast\][^\[]*delivery\s*=\s*\"system\"", text, re.S) is not None
    results = [("OK" if ok else "WARN", "herdr notifications", "[ui.toast] delivery = \"system\"" if ok
                else "set [ui.toast] delivery = \"system\" in ~/.config/herdr/config.toml (step 0, B4)")]
    if os.environ.get("HERDR_ENV") != "1":
        results.append(("WARN", "herdr session", "not inside herdr; the superagent refuses to run a task outside herdr"))
    return results


def check_mobile(modules: list[str], runner=subprocess.run) -> list:
    results = []
    if "mobile-ios" in modules:
        proc = runner(["/usr/sbin/DevToolsSecurity", "-status"], capture_output=True, text=True, timeout=20)
        ok = "enabled" in (proc.stdout + proc.stderr).lower() and "disabled" not in (proc.stdout + proc.stderr).lower()
        results.append(("OK" if ok else "FAIL", "Developer Tools security", "enabled" if ok else
                        "disabled: run /usr/sbin/DevToolsSecurity -enable as an admin user without sudo (step 0, C2)"))
    return results


def check_devices(data: dict | None, modules: list[str], runner=subprocess.run) -> list:
    """Gate 28 without repairs: doctor never changes a device (waking a locked phone happens at reservation)."""
    from scripts import android, devices
    results = []
    if "mobile-android" in modules:
        try:
            connected = android.list_devices(runner)
        except HarnessError as exc:
            return [("FAIL", "Android devices", str(exc))]
        if not connected:
            results.append(("WARN", "Android devices", "none connected; connect the test phone before a run (gate 28)"))
        for device in connected:
            health = devices.health("android", device["serial"], data or {}, runner, repair=False)
            failed = [c for c in health["checks"] if c["status"] == "failed"]
            detail = "; ".join(f"{c['name']}: {c['detail']} -> {c.get('fix', '')}" for c in failed) or \
                ", ".join(f"{c['name']} {c['detail']}" for c in health["checks"])
            results.append(("FAIL" if failed else "OK", f"device {device['ref']} ({device['model'] or device['kind']})", detail))
    if "mobile-ios" in modules:
        from scripts import ios
        try:
            listed = ios.list_physical(runner)
        except HarnessError as exc:
            return results + [("FAIL", "iOS devices", str(exc))]
        phones = [d for d in listed if d["connected"]]
        waiting = [d for d in listed if d["reachable"] and not d["connected"] and d["paired"]]
        for phone in waiting:  # doctor never raises the tunnel; health and the reservation do (0.7.4)
            results.append(("WARN", f"device {phone['ref']} ({phone['model']})",
                            (f"CoreDevice reaches it over {phone['transport']}, tunnel not up yet: python3 qa.py device "
                             f"health --device {phone['ref']} or the reservation raises it")))
        if not phones and not waiting:
            results.append(("WARN", "iOS devices", "no iPhone connected; connect the test iPhone before a run (gate 28)"))
        for phone in phones:
            health = devices.ios_health(phone["udid"], data or {}, runner)
            failed = [c for c in health["checks"] if c["status"] == "failed"]
            detail = "; ".join(f"{c['name']}: {c['detail']} -> {c.get('fix', '')}" for c in failed) or \
                ", ".join(f"{c['name']} {c['detail']}" for c in health["checks"])
            results.append(("FAIL" if failed else "OK", f"device {phone['ref']} ({phone['model']})", detail))
    return results


def check_proxy(home: Path = HOME, mcp_factory=None) -> list:
    path = home / "Library/Application Support/com.proxyman.NSProxy/mcp-handshake.json"
    if not path.is_file():
        return [("WARN", "Proxyman MCP", "handshake file not found: enable MCP in Proxyman")]
    mode = stat.S_IMODE(path.stat().st_mode)
    results = [("OK" if mode == 0o600 else "FAIL", "Proxyman MCP handshake", f"mode {oct(mode)} (expected 0o600, step 0 D5)")]
    return results + (check_proxyman_licence(mcp_factory) if mcp_factory else [])


def check_proxyman_licence(mcp_factory) -> list:
    """D4: Proxyman Free limits MCP calls per session, which rule commands and flow exports need (0.5.10)."""
    try:
        with mcp_factory() as client:
            answer = client.call("get_license_status")
    except Exception as exc:  # noqa: BLE001 - Proxyman not running: a warning, not a failure
        return [("WARN", "Proxyman licence", f"not read ({str(exc)[:120]}); start Proxyman")]
    text = (answer.get("text") or "").lower()
    if answer.get("is_error") or not text:
        return [("WARN", "Proxyman licence", "get_license_status answered nothing")]
    if "pro is active" in text and '"is_expired" : true' not in text:
        return [("OK", "Proxyman licence", "Pro active (MCP calls not limited)")]
    return [("WARN", "Proxyman licence", "not Pro: MCP calls per session are limited; rule commands and flow exports may "
                                         "stop (step 0 D4)")]


def check_code_map(root: Path, runner=subprocess.run) -> list:
    """The code map against the checked-out application code, without a fetch (decision 2026-12-03)."""
    from scripts import app_repo
    try:
        state = app_repo.status(root, runner)
    except HarnessError:
        return []
    if not state.get("commit"):
        return [("WARN", "code map", state.get("note", "no code map"))]
    behind = state.get("commits_behind")
    if behind is None:
        return [("WARN", "code map", state.get("note", "its commit cannot be compared"))]
    if behind >= app_repo.STALE_MAP_COMMITS:
        areas = ", ".join(list(state.get("changed_areas") or {})[:5])
        return [("WARN", "code map", f"{behind} commits behind the application code ({areas}): run /qa-init --refresh")]
    return [("OK", "code map", f"{behind} commits behind the application code")]


def check_core_drift(root: Path) -> list:
    """Core files changed in the deployment since its last upgrade (0.5.8: three core fixes stayed in a clone)."""
    from scripts import core_paths
    found = core_paths.drift(root)
    if found is None:
        return []
    if found["files"]:
        return [("WARN", "core files", core_paths.drift_message(found))]
    return [("OK", "core files", f"same as the template at {found['base'][:12]} (last qa.py upgrade)")]


def check_finished_runs(root: Path, data: dict) -> list:
    """Runs still active (or paused) although every step is done or skipped. The close step closes a task run since 0.5.7,
    the last final step a run of a kind without one since 0.5.8; runs finished before stayed open, so their consents still
    count for the guard and a new run of their ticket is refused. A run.json that cannot be read is skipped."""
    from scripts import run_folder
    try:
        base = run_folder.artifact_root(root, data)
    except (HarnessError, KeyError):
        return []
    results = []
    for path in sorted(base.glob("*/*/run.json")) + sorted(base.glob("*/run.json")):
        try:
            run = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(run, dict) or not isinstance(run.get("steps"), list):
            continue
        steps = [s for s in run["steps"] if isinstance(s, dict)]
        if run.get("status") not in {"active", "paused"} or not steps \
                or any(s.get("status") not in {"done", "skipped"} for s in steps):
            continue
        closer = next((s for s in steps if s.get("id") == "close"), None) \
            or max(reversed(steps), key=lambda s: str(s.get("finished_at") or ""))
        where = path.parent.relative_to(Path(root).resolve()).as_posix()  # artifact_root is resolved inside the root
        issue = run.get("issue")
        label = f"{run.get('kind') or 'run'} {issue}" if issue else run.get("kind") or "run"
        effects = (["its consents still count for the guard"] if run["status"] == "active" else []) \
            + ([f"a new run of {issue} is refused"] if issue else [])
        why = "set before 0.5.7 or skipped" if closer.get("id") == "close" else "set before 0.5.8"
        results.append(("WARN", "finished run", f"{where} ({label}) is still {run['status']} although every step is done "
                        f"or skipped: its {closer.get('id')} step should have closed it ({why}, it closed nothing)"
                        + (f", so {' and '.join(effects)}" if effects else "") + "; when its work is over, close it: "
                        f"python3 qa.py state status {path.parent.name} closed"))
    return results


def check_credentials(data: dict, runner=subprocess.run) -> list:
    sources = data.get("provenance_sources", [])
    suffixes = sorted({s for c in data.get("test_commands", []) for s in c.get("secrets", {}).values()}
                      | {p["keychain_service"] for p in sources if p.get("keychain_service")}
                      | {"codemagic" for p in sources if p.get("type") == "codemagic" and not p.get("keychain_service")})
    results = []
    for suffix in suffixes:
        present = keychain.entry_exists(data, suffix, runner)
        service = keychain.service_name(data, suffix)
        results.append(("OK" if present else "FAIL", f"keychain {service}", "present" if present else
                        "missing; add it yourself: " + keychain.ADD_HINT.format(service=service)))
    return results


def check_web(root: Path, data: dict | None, runner=subprocess.run) -> list:
    """Web module (build step 7): the pinned Chromium in the browser cache, the project's automation/playwright/ with the
    template's managed files, and a web environment in the profile."""
    from scripts import web
    results = []
    if not (Path(root) / web.PLAYWRIGHT_BIN).exists():
        return [("FAIL", "web", "Playwright is not installed in the harness folder: python3 qa.py web setup")]
    try:
        status = web.browser_status(root, runner)
    except Exception as exc:  # noqa: BLE001 - a doctor line, never a crash
        status = {"ok": False, "missing": [str(exc)[:120]], "builds": []}
    results.append(("OK" if status["ok"] else "FAIL", "web chromium", ", ".join(status["builds"]) if status["ok"] else
                    "missing " + ", ".join(status["missing"]) + ": python3 qa.py web setup --browsers (with the tester's consent)"))
    project = Path(root) / web.PROJECT
    stale = [rel for rel in web.MANAGED if not (project / rel).is_file() or (project / rel).read_text(encoding="utf-8")
             != (Path(root) / web.TEMPLATES / rel).read_text(encoding="utf-8")]
    results.append(("WARN" if stale else "OK", "web project", f"{', '.join(stale)} differ from the template: python3 qa.py "
                    "web setup" if stale else f"{web.PROJECT} matches the template"))
    urls = ((data or {}).get("web") or {}).get("base_urls") or {}
    results.append(("OK" if urls else "WARN", "web environment", ", ".join(urls) if urls else
                    "no web.base_urls in the profile (/qa-init --change)"))
    return results


def run(root: Path = ROOT, versions_only: bool = False) -> list:
    root = Path(root)
    results = check_python()
    profile_results, data = check_profile(root)
    results += profile_results
    defaults = read_json(root / profile_mod.DEFAULTS)
    modules = (data or defaults)["modules"]
    results += check_versions(root, modules)
    results += check_remotes(root, data, defaults)
    if versions_only:
        return results
    results += check_settings(root) + check_account_registry(root) + check_isolation(root) + check_parent_content(root)
    results += check_workspace(root) + check_git_hooks(root)
    results += check_dev_venv(root) + check_herdr() + check_finished_runs(root, data or defaults)
    if {"mobile-ios", "mobile-android"} & set(modules):
        results += check_mobile(modules)
        if data:
            results += check_devices(data, modules)
    if "web" in modules:
        results += check_web(root, data)
    if "proxy" in modules:
        from scripts.proxy_ctl import _mcp
        results += check_proxy(HOME, mcp_factory=None if versions_only else _mcp)
    if data:
        results += check_credentials(data) + check_code_map(root) + check_core_drift(root)
    return results


def render(results: list) -> tuple[str, int]:
    lines = [f"{status} {name}: {detail}" for status, name, detail in results]
    failed = sum(1 for status, _, _ in results if status == "FAIL")
    lines.append(f"{failed} failed, {sum(1 for s, _, _ in results if s == 'WARN')} warnings")
    return "\n".join(lines), int(failed > 0)
