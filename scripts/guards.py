"""Guard logic for the harness hooks (rule 24: a rule without exceptions is a hook or a deny rule).

.claude/hooks/*.py are thin entry points; the decisions live here so tests cover them. Context:
- superagent: the interactive main session (no agent_id in the hook input, no QA_ROLE),
- subagent: a background subagent (agent_id or agent_type in the hook input),
- pane: a herdr pane session started with QA_ROLE=<role> (exec-ios, exec-android, ...).
Unexpected errors fail closed for tools that change things (see hook entry points).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from scripts.common import ROOT, iso, read_json, write_json_atomic

WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
READ_TOOLS = {"Read", "Grep", "Glob", "NotebookRead"}
AGENT_TOOLS = {"Agent", "Task"}
STATE_NAMES = {"run.json", "plan.json", "run-results.json", "created-records.jsonl", "risk-acceptance.json",
               "knowledge-proposals.json"}
PROJECT_STATE = [re.compile(r"^requirements/[^/]+\.json$"), re.compile(r"^ledger/(executions|consents|exploration)\.jsonl$"),
                 re.compile(r"^docs/app-knowledge\.(json|md)$")]
PROTECTED_PATHS = (".claude/settings.json", ".claude/settings.local.json", ".claude/hooks/", "scripts/guards.py",
                   "scripts/keychain.py", "scripts/secrets_exec.py", "config/roles.json", "config/core-paths.txt", ".githooks/")
EXTERNAL_HOSTS = re.compile(r"(atlassian\.net|api\.atlassian\.com|testomat\.io|getpostman\.com|postman\.com|postman\.co)\b", re.I)
# A host named in plain text (a ticket link written into a file) is not a call; a network client or inline interpreter
# code is. Step 2: a heredoc with the ticket link was blocked and the role worked around the hook. The sandbox has no
# route to these hosts either; only the harness wrappers (python3 qa.py) run outside it.
# 0.7.6: interpreter code read from stdin counted as a call by itself, so a `python3 - <<'EOF'` heredoc that only wrote
# Markdown digests with their atlassian.net links was refused. A call now needs a network client in the shell text
# (heredoc bodies that are data excluded), interpreter code that uses a network API, or a service's own CLI.
NETWORK_CLIENT = re.compile(r"(^|[\s;&|(`$])(curl|wget|httpie|xh|nc|ncat|socat|telnet|openssl|aria2c|lynx|w3m)\b",
                            re.IGNORECASE)
# Network or process APIs in code, as calls or imports: the words alone ("requests", "system", "WebSocket") are common
# in the requirement documents a heredoc may write.
NETWORK_API = re.compile(r"\burllib\b|\burlopen\b|\bhttp\.client\b|\bhttplib2?\b|\b(import|from)\s+(requests|httpx|aiohttp|"
                         r"socket|websockets?|urllib3|pycurl)\b|\b(requests|httpx|socket|websockets?|urllib3)\.\w+\s*\(|"
                         r"\bfetch\s*\(|\bXMLHttpRequest\b|\bnew\s+WebSocket\s*\(|\baxios(\.\w+)?\s*\(|['\"](axios|undici|"
                         r"node-fetch|https?|net)['\"]|Net::HTTP|open-uri|\bLWP::|HTTP::Tiny|\bcurl_\w+\s*\(|"
                         r"\bfile_get_contents\s*\(|\bsubprocess\b|\bos\.(system|popen|exec\w*|spawn\w*)\s*\(|"
                         r"\bchild_process\b|\b(execSync|spawnSync|spawn|system|exec|popen|eval)\s*\(|\bdo\s+shell\s+script\b")
# Jira, testomat.io and Postman CLIs in a command position: they reach the service without naming its host.
SERVICE_CLI = re.compile(r"(^|[;&|(`\n]|\$\()\s*(\w+=\S*\s+)*((sudo|env|exec|command|time|nohup|xargs)\s+)*"
                         r"((npx|bunx)\s+(-y\s+|--yes\s+)?|(pnpm|yarn)\s+dlx\s+)?"
                         r"(jira|acli|postman|newman|testomatio|@testomatio/reporter(@\S*)?)(\s|$)")
HEREDOC = re.compile(r"(?<!<)<<(-?)(?!<)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")
SHELL_FEED = re.compile(r"(^|[\s;&|(`])((ba|z|da|k|fi)?sh|source)(\s|$)")
CODE_FEED = re.compile(r"\b(python3?|node|ruby|perl|php|deno|bun|osascript)\b")
NO_WORKAROUND = (" Do not reach the same result another way (a script, another tool or a copy of the data); report the "
                 "block and its reason in your result so the tester decides.")
SHELL_META = re.compile(r"[;&|`$<>(){}\n]")
HARNESS_ENTRY = re.compile(r"^python3 (qa\.py|scripts/[a-z_]+\.py)(\s|$)")
EXCLUDED_ENTRY = re.compile(r"^(python3 (qa\.py|scripts/[a-z_]+\.py)|agent-device)(\s|$)")
# the same command in any command position of a chain: after cd ... &&, VAR=...;, a pipe or inside $(...)
EXCLUDED_ANYWHERE = re.compile(r"(^|[;&|(\n]|\$\()\s*(\w+=\S*\s+)*(python3 (\S*/)?(qa\.py|scripts/[a-z_]+\.py)|agent-device)(\s|$)")
WRITE_HINT = re.compile(r"(>|\btee\b|\bsed\b.*\s-i|\bperl\b.*\s-i|\bmv\b|\bcp\b|\brm\b|\btruncate\b|\bdd\b|\binstall\b|"
                        r"\bln\b|\bchmod\b|\btouch\b|python3?\s+-c|\bnode\s+-e|\bjq\b.*>|\bwrite_text\b|\bopen\()")
KEYCHAIN = re.compile(r"\bsecurity\s+(find-generic-password|find-internet-password|dump-keychain|export|unlock-keychain|"
                      r"show-keychain-info|find-certificate)", re.I)
BUILTIN_AGENTS = {"general-purpose", "Explore", "Plan", "claude", "statusline-setup", "web-fetch", "claude-code-guide"}
WRITE_VERB = r"(create|add|edit|update|transition|delete|assign|link|upload|move|set|import|push|run)"
ATLASSIAN_WRITE = re.compile(rf"^mcp__.*atlassian.*__{WRITE_VERB}", re.I)
# The Atlassian MCP runs discovered operations through executeWrite (creates, updates) and executeDestructive (deletes,
# irreversible changes); neither name starts with a write verb, so both passed the rule 6 check (0.7.5).
ATLASSIAN_EXECUTE_WRITE = re.compile(r"^mcp__.*atlassian.*__executeWrite", re.IGNORECASE)
ATLASSIAN_DESTRUCTIVE = re.compile(r"^mcp__.*atlassian.*__executeDestructive", re.IGNORECASE)
TESTOMAT_WRITE = re.compile(rf"^mcp__.*testomat.*__{WRITE_VERB}", re.I)
ATLASSIAN_SEARCH = re.compile(r"^mcp__.*atlassian.*__.*search", re.I)
# Rule 52 limits Jira searches only: searchConfluence has no `fields` parameter, so the check denied every Confluence search
# and discovery could not read the client's space (0.7.5, the tester's decision: Confluence browsing is free).
# executeRead runs any discovered read operation ({name, cloudId, inputs}), a Jira search included; its own name has no
# "search", so the check reads the operation name and `inputs` instead (0.7.5, the tester's decision).
ATLASSIAN_EXECUTE_READ = re.compile(r"^mcp__.*atlassian.*__executeRead", re.IGNORECASE)
DEFAULT_GRACE_CALLS = 15
RESULT_FILE = re.compile(r"/results/exec-[a-z]+(-[a-z]+)?(-b\d+)?\.json$")
IMAGE = re.compile(r"\.(png|jpe?g|gif|webp|heic)$", re.I)
DEVICE_CLI = re.compile(r"(^|[\s;&|(`])(adb|maestro|xcrun\s+(simctl|devicectl)|idevice[a-z]*)(\s|$)")
AGENT_DEVICE = re.compile(r"(^|[\s;&|(`])agent-device(\s|$)")
# agent-device commands that install, reset, reconfigure or expose a device: never from an executor (rule 14);
# OS settings change only through harness scripts that record before and after (device_conditions.py, step 4).
AGENT_DEVICE_DENY = re.compile(r"\bagent-device\s+(install|install-from-source|reinstall|uninstall|settings|proxy|mcp|connect|"
                               r"disconnect|auth|plugins|push|shutdown|boot|metro|telephony|daemon\s+stop|trigger-app-event)\b")
TESTER_CONFIRMS = re.compile(r"^python3 qa\.py (state (consent|accept-plan|accept-risk|accept-requirements|promote|status|"
                             r"resolve-request|reopen-plan|budget-limits|tester-note)|init|upgrade|consent add|postman sync|stop|"
                             r"device proxy (set|restore)|"
                             r"testomat (publish|delete-sandbox|retire|junit)|maintenance candidate|"
                             r"automation (decide|approve-assertions)|figma (decide|verdict)|web (login|promote))\b")
# The automation module (build step 6): the automation agent's pane runs its own target's flows and the lint only; the
# superagent reserves targets, writes orders, merges, probes, reviews and runs suites and reports.
AUTOMATION_AGENT_OPS = {"run", "validate", "hierarchy", "lint", "index", "restart"}
AUTOMATION_SUPERAGENT = re.compile(r"^python3 qa\.py (automation (candidates|target|release|order|merge|gate|probe|review-order|"
                                   r"defect-check|diff|propose)|suite|regression|release-readiness|build-apk|impact)\b")
AUTOMATION_OP = re.compile(r"^python3 qa\.py automation ([a-z-]+)")
# Superagent-only harness commands that are not tester decisions: Proxyman rules, SSL domains, captured flows and mocked
# payloads of a run (an executor may switch a rule of its run on or off and write a proof, 0.5.10 and 0.8.0) and
# messages to executor panes (rule 54, 0.5.10).
SUPERAGENT_ONLY = re.compile(r"^python3 qa\.py (proxy (rule (add|remove|cleanup)|ssl|flows|payload)|herdr message|"
                            r"figma (request|import|decline|compare|order|review|gate|library|login|export)|"
                            r"web (setup|state|session|release|smoke|spec|validate|probe))\b")
# The web module (build step 7): the exec-web pane runs the case's Playwright test through the wrapper and drives its own
# browser through the playwright-test MCP server; it writes only in its run folder; the light healer keeps every
# expected value (rule 63 as refined on 2026-12-05); fixme, skip and only are never accepted.
WEB_PANE_OPS = re.compile(r"^python3 qa\.py (web test|image prep|collect|knowledge|exec status)\b")
PLAYWRIGHT_MCP = re.compile(r"^mcp__playwright-test__")
# The playwright-test MCP server offers 92 tools (1.65.1); the pane uses the generator's and the healer's, without
# arbitrary page code (browser_evaluate, browser_run_code_unsafe: document.cookie), single request bodies, cookies,
# storage and storage state (rule 9), coordinates, routes outside the run's record and recordings (build step 7).
# browser_find searches the same accessibility snapshot as browser_snapshot (read-only, step 7 demo B).
PLAYWRIGHT_ALLOWED = {
    "browser_click", "browser_drag", "browser_file_upload", "browser_find", "browser_handle_dialog", "browser_hover",
    "browser_navigate",
    "browser_navigate_back", "browser_press_key", "browser_select_option", "browser_snapshot", "browser_type",
    "browser_verify_element_visible", "browser_verify_list_visible", "browser_verify_text_visible", "browser_verify_value",
    "browser_wait_for", "browser_close", "browser_console_messages", "browser_generate_locator", "browser_network_requests",
    "generator_read_log", "generator_setup_page", "generator_write_test", "test_debug", "test_list", "test_run"}
WEB_SKIP = re.compile(r"\btest\.(fixme|skip|only)\b|\bdescribe\.(skip|only|fixme)\b")
SPEC_FILE = re.compile(r"\.spec\.ts$")
# Proxyman MCP writes bypass the run's record of rules, tools and SSL domains (rule 14): qa.py proxy does them.
PROXYMAN_WRITE = re.compile(r"^mcp__.*proxyman.*__(create|update|delete|toggle|enable|disable|set|import|install|uninstall|"
                            r"retry|quit|clear|resolve|rename)", re.I)


class Decision:
    def __init__(self, kind: str, reason: str):
        self.kind, self.reason = kind, reason  # kind: deny | ask

    def output(self, event: str = "PreToolUse") -> dict:
        return {"hookSpecificOutput": {"hookEventName": event, "permissionDecision": self.kind,
                                       "permissionDecisionReason": self.reason}}

    def __repr__(self):
        return f"Decision({self.kind!r}, {self.reason!r})"


def deny(reason: str) -> Decision:
    return Decision("deny", reason + NO_WORKAROUND)


# --- context -------------------------------------------------------------------------------------

def role_of(payload: dict, env: dict) -> str:
    if env.get("QA_ROLE"):
        return "pane:" + env["QA_ROLE"]
    if payload.get("agent_id") or payload.get("agent_type"):
        return "subagent:" + str(payload.get("agent_type") or "unknown")
    return "superagent"


def _profile(root: Path) -> dict:
    from scripts import profile as profile_mod
    try:
        return profile_mod.load(root, require_project=False)
    except Exception:  # an invalid profile must not disable unrelated guards
        return read_json(Path(root) / "config/project.defaults.json")


def active_runs(root: Path) -> list[dict]:
    data = _profile(root)
    base = Path(root) / data.get("artifact_root", "runs")
    runs = []
    for path in list(base.glob("*/*/run.json")):
        try:
            run = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if run.get("status") == "active":
            runs.append(run)
    return runs


def consented(root: Path, action: str, session_id: str | None = None, role: str = "superagent") -> bool:
    """A consent recorded in an active run, or for the superagent a session consent of this Claude session (rule 43)."""
    if any(c.get("action") == action for run in active_runs(root) for c in run.get("consents", [])):
        return True
    from scripts import session_consent
    return role == "superagent" and session_consent.has(root, action, session_id)


# --- paths ---------------------------------------------------------------------------------------

def _paths(tool: str, tool_input: dict) -> list[str]:
    keys = ("file_path", "notebook_path", "path")
    found = [tool_input[k] for k in keys if isinstance(tool_input.get(k), str)]
    if tool in {"Glob", "Grep"}:
        found += [tool_input[k] for k in ("pattern", "glob") if isinstance(tool_input.get(k), str) and "/" in tool_input[k]]
    return found


def rel(root: Path, path: str, cwd: str | None) -> str | None:
    """Path relative to the harness root, or None when it is outside."""
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = Path(cwd or root) / candidate
    try:
        return Path(os.path.normpath(candidate)).relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        try:
            return Path(os.path.normpath(candidate)).relative_to(Path(root)).as_posix()
        except ValueError:
            return None


def is_sensitive(relpath: str | None, raw: str) -> str | None:
    text = relpath if relpath is not None else raw
    if relpath is not None and (relpath == ".local" or relpath.startswith(".local/")):
        return ".local/ holds client data and credentials; only harness scripts read it (brief section 4)"
    if re.search(r"(^|/)\.env\.local$", text):
        return ".env.local holds secrets; only harness scripts read it (rule 9)"
    if re.search(r"(^|/)source/raw(/|$)", text):
        return "source/raw/ keeps raw tracker JSON for audit only; read source/ticket.md instead (rule 51)"
    return None


ACCOUNTS_FILE = "config/test-accounts.local.json"
ACCOUNTS_REASON = ("The test account registry may hold passwords: no role and no superagent reads or edits it; only harness "
                   "scripts do (rule 9, 0.7.6). An executor gets one account with python3 qa.py device account <run> "
                   "--platform <platform> --alias <alias> and types its stored password with python3 qa.py device "
                   "type-secret; the tester edits the file.")
# Names of the registry in a path or a shell command; a glob around it (cat config/*.local.json) meets the sandbox's
# denyRead and the Read and Edit deny rules instead.
ACCOUNTS_MENTION = re.compile(r"test-accounts|accounts\.local\.json", re.IGNORECASE)
# The only shell commands on the registry that read nothing from it: the fixes doctor prints for its mode and for a
# copy tracked by git.
ACCOUNTS_HOUSEKEEPING = re.compile(r"^(chmod\s+0?600|git\s+rm\s+(-q\s+)?--cached(\s+-q)?)\s+(\./)?config/test-accounts\.local\.json$")
TYPE_SECRET = re.compile(r"^python3 qa\.py device type-secret\b")


def reads_accounts(role: str) -> bool:
    """Before 0.7.6 only executors (herdr panes, exec-* subagents) were kept from the registry; since it may hold
    passwords nobody reads it: every role and the superagent get accounts through the harness."""
    return True


def _registry_path_values(tool: str, tool_input: dict) -> list[str]:
    """The path-like inputs of a file tool: Grep's `pattern` searches file contents and may name the file as text."""
    keys = ["file_path", "notebook_path", "path", "glob"] + (["pattern"] if tool == "Glob" else [])
    return [tool_input[k] for k in keys if isinstance(tool_input.get(k), str)]


# Rule 61 in the shell: only a write whose target is a state file is refused. Build step 7 demo: `cat run-results.json
# 2>&1`, `python3 -c "json.load(open('plan.json'))"` and `jq . requirements/X.json > $TMPDIR/r.json` were refused as
# writes because any `>`, `python3 -c` or `open(` next to a state file name counted; the superagent, the Verifier, the
# Reporter, the Planner and Requirements all lost turns on it.
HARMLESS_REDIRECT = re.compile(r"&?\d*>{1,2}\s*/dev/null\b|\d*>&\d+|\d*<&\d+")
REDIRECT_TARGET = re.compile(r"(?<![<>=&-])>{1,2}\|?\s*([^\s;&|()<>]+)")
FILE_COMMAND = re.compile(r"(?:^|[\s;&|(`])(tee|mv|cp|rm|truncate|touch|ln|chmod|install|dd|sed|perl)\s+([^;&|\n]*)")
INLINE_WRITE = re.compile(r"write_text|write_bytes|\.write\(|json\.dump\(|\bopen\([^)]*['\"][wax]b?\+?['\"]|"
                          r"\.open\(\s*['\"][wax]|\bunlink\b|os\.remove|os\.rename|os\.replace|\.rename\(|shutil\.|"
                          r"writeFileSync|appendFileSync|fs\.write|\.truncate\(")
# Code the command runs itself; a heredoc into `cat > file` only writes a script file (its target is checked as a redirect).
INLINE_CODE = re.compile(r"\b(python3?|node|ruby|perl|php|deno|bun)\b(\s+-[A-Za-z]*\s)*\s*(-[ce]\b|-(\s|$)|<<)")
STATE_NAME = re.compile(r"(^|/)(" + "|".join(re.escape(n) for n in sorted(STATE_NAMES)) + r")$|(^|/)requirements/[^/]+\.json$|"
                        r"(^|/)ledger/(executions|consents|exploration)\.jsonl$|(^|/)docs/app-knowledge\.(json|md)$")
STATE_MENTION = re.compile(r"(^|[/\s'\"])(" + "|".join(re.escape(n) for n in sorted(STATE_NAMES)) + r")\b|"
                           r"(^|[\s'\"/])(requirements/[^\s'\"]+\.json|ledger/(executions|consents|exploration)\.jsonl|docs/app-knowledge\.(json|md))")


def _names_state(token: str) -> bool:
    return bool(STATE_NAME.search(token.strip("'\"")))


def writes_state_file(command: str) -> bool:
    """A shell command that writes a state file: a redirect into it, a file command (tee, mv, cp, rm, sed -i, ...) on it,
    or inline code (python3 -c, node -e, a heredoc) with a write call that names one."""
    bare = HARMLESS_REDIRECT.sub(" ", command)
    if any(_names_state(m.group(1)) for m in REDIRECT_TARGET.finditer(bare)):
        return True
    for match in FILE_COMMAND.finditer(bare):
        verb, args = match.group(1), match.group(2).split()
        files = [a for a in args if not a.startswith("-")]
        if verb in {"sed", "perl"} and not any(a == "-i" or a.startswith("-i") for a in args):
            continue
        if verb in {"cp", "ln", "install"}:
            files = files[-1:]
        if verb == "dd":
            files = [a[3:] for a in args if a.startswith("of=")]
        if any(_names_state(f) for f in files):
            return True
    return bool(INLINE_CODE.search(command) and INLINE_WRITE.search(command) and STATE_MENTION.search(command))


def is_state_file(relpath: str | None) -> bool:
    if relpath is None:
        return False
    parts = relpath.split("/")
    if parts[-1] in STATE_NAMES and len(parts) >= 3 and (parts[-3].startswith("task-")
                                                         or parts[-3] in {"discovery", "explore"}):
        return True
    return any(p.match(relpath) for p in PROJECT_STATE)


# --- checks --------------------------------------------------------------------------------------

def check_agent(tool_input: dict, root: Path, session_id: str | None = None, role: str = "superagent") -> Decision | None:
    kind = tool_input.get("subagent_type")
    if not kind or kind == "fork":
        return deny("Forks and untyped Agent calls are disabled: they copy the conversation (rule 54). "
                    "Start a role from config/roles.json, or ask the Consultant with a list of files.")
    roles = read_json(Path(root) / "config/roles.json")["roles"]
    defined = (Path(root) / ".claude/agents" / f"{kind}.md").is_file()
    registry = Path(root) / "docs/agents-registry.md"
    registered = registry.is_file() and re.search(rf"\|\s*`?{re.escape(kind)}`?\s*\|", registry.read_text(encoding="utf-8"))
    if defined and (roles.get(kind, {}).get("kind") == "subagent" or registered):
        return None
    if consented(root, f"subagent:{kind}", session_id, role):
        return None
    why = "a built-in agent" if kind in BUILTIN_AGENTS else "not in the role table or docs/agents-registry.md"
    return deny(f"Subagent {kind!r} is {why}. Ask the tester first (goal, model, tools, files, savings); "
                f"after consent record it with {_consent_commands(f'subagent:{kind}')} (rule 43, gate 24).")


def _consent_commands(action: str) -> str:
    return (f"qa.py state consent <run> --action {action} inside a run, or qa.py consent add --action {action} "
            "--scope \"<goal>\" --by <tester> without one")


def _in_run_folder(relpath: str) -> bool:
    parts = relpath.split("/")
    return any(p.startswith("task-") or p in {"discovery", "explore"} for p in parts[:-1])


def check_paths(tool: str, tool_input: dict, root: Path, cwd: str | None, role: str = "superagent",
                session_id: str | None = None) -> Decision | None:
    if reads_accounts(role) and tool in READ_TOOLS | WRITE_TOOLS and any(
            ACCOUNTS_MENTION.search(v) for v in _registry_path_values(tool, tool_input)):
        return deny(ACCOUNTS_REASON)
    for raw in _paths(tool, tool_input):
        relpath = rel(root, raw, cwd)
        reason = is_sensitive(relpath, raw)
        if reason:
            return deny(reason)
        if relpath == ACCOUNTS_FILE and reads_accounts(role):
            return deny(ACCOUNTS_REASON)
        if tool == "Read" and relpath and IMAGE.search(relpath) and relpath.startswith("exploration-inbox/"):
            return deny("Originals in exploration-inbox/ are never viewed: python3 qa.py explore import copies them into "
                        "the run and masks them; the Reporter reads those copies through python3 qa.py image prep.")
        if tool == "Read" and relpath and IMAGE.search(relpath) and _in_run_folder(relpath):
            if role == "superagent":
                return deny("The superagent never views screenshots or recordings; it reads result files and summaries "
                            "(brief section 4). Ask the tester or the Verifier.")
            if "/prepped/" not in relpath:
                return deny("Images reach a model only shrunk and cropped: python3 qa.py image prep <run> <file> "
                            "[--crop x,y,w,h], then read the file in prepped/ (brief section 8).")
        if tool not in WRITE_TOOLS or relpath is None:
            continue
        if is_state_file(relpath):
            return deny(f"{relpath} is a state file: change it only with python3 qa.py state, app knowledge with python3 qa.py "
                        "knowledge, session consents with python3 qa.py consent add (rule 61). Write a proposal in "
                        "proposals/ or a result in results/ instead.")
        if relpath.startswith(".claude/agents/"):
            name = Path(relpath).stem
            if not consented(root, f"agent-definition:{name}", session_id, role):
                return deny("Writing in .claude/agents/ needs the tester's consent recorded with "
                            f"{_consent_commands(f'agent-definition:{name}')} (rule 43, gate 24).")
        if relpath.startswith(".claude/skills/") and active_runs(root):
            return deny("Skills do not change during a task; propose the change on a branch with golden-ticket results "
                        "after the task (rules 33 and 48).")
        if any(relpath == p or (p.endswith("/") and relpath.startswith(p)) for p in PROTECTED_PATHS):
            return deny(f"{relpath} is a protected harness file (hooks, settings, wrappers, role table). "
                        "Change it in the template repository through a pull request.")
    return None


def unquoted(command: str) -> str:
    """The command with quoted text removed; inside double quotes `$` and backticks stay, because the shell expands them."""
    command = re.sub(r"'[^']*'", "''", command)
    return re.sub(r'"((?:[^"\\]|\\.)*)"', lambda m: '"' + "".join(c for c in m.group(1) if c in "$`") + '"', command)


def is_harness_invocation(command: str) -> bool:
    command = command.strip()
    return bool(HARNESS_ENTRY.match(command)) and not SHELL_META.search(unquoted(command))


def check_excluded_form(command: str) -> Decision | None:
    """Sandbox exclusions match only the bare command (step 2 S4b, build step 3 rehearsal): a pipe, redirect or chain
    runs `python3 qa.py` or `agent-device` inside the sandbox, where it cannot reach the device, the keychain or .local/."""
    stripped = command.strip()
    bare = unquoted(stripped)
    if EXCLUDED_ANYWHERE.search(bare) and SHELL_META.search(bare):
        return deny("Run python3 qa.py ... and agent-device ... alone: no cd before it, no pipes, redirects (2>&1, > file), "
                    ";, && or $(...). The sandbox exclusion matches only the bare command; decorated, it runs sandboxed "
                    "and cannot reach the device, the keychain, the test account registry or .local/. When the shell is "
                    "elsewhere, run cd <project root> as a command of its own first. Read the output as it is.")
    return None


def check_bash(command: str, root: Path, role: str) -> Decision | None:
    decision = check_excluded_form(command)
    if decision:
        return decision
    if KEYCHAIN.search(command):
        return deny("Reading the keychain from the shell is refused. Harness wrappers inject secrets into the test process (rule 9, rule 64).")
    if "--fork-session" in command:
        return deny("Session forks copy the conversation and are disabled (rule 54).")
    harness = is_harness_invocation(command)
    # Harness commands too: they run outside the sandbox, and one handed the file as an argument (a validator, ingest)
    # could echo its content; no harness command takes the registry's path.
    if reads_accounts(role) and ACCOUNTS_MENTION.search(command) and not ACCOUNTS_HOUSEKEEPING.match(command.strip()):
        return deny(ACCOUNTS_REASON)
    if harness and TYPE_SECRET.match(command.strip()):
        decision = check_type_secret(command.strip(), role)
        if decision:
            return decision
    if not harness:
        for match in re.finditer(r"[^\s'\"]+", command):
            reason = is_sensitive(rel(root, match.group(0), None), match.group(0))
            if reason:
                return deny(reason + " Use the harness script for it.")
        if reaches_services(command):
            return deny("Jira, testomat.io and Postman are reached only through harness wrappers (brief section 4).")
        if writes_state_file(command):
            return deny("State files change only through python3 qa.py state, app knowledge through python3 qa.py "
                        "knowledge (rule 61). Reading them is fine (Read, cat, jq, python3 -c with json.load).")
        if WRITE_HINT.search(command):
            if ".claude/agents" in command:
                return deny("Writing in .claude/agents/ needs consent and goes through the Write tool (rule 43).")
            if any(p.rstrip("/") in command for p in PROTECTED_PATHS):
                return deny("Protected harness files change only in the template repository.")
    # The superagent records these after the tester's answer, without a permission prompt (decision 2026-12-03:
    # the prompt repeated the answer); roles and panes never record them.
    if harness and TESTER_CONFIRMS.match(command.strip()) and role != "superagent":
        return deny("Consents, acceptances, run status, init, upgrade and external syncs belong to the superagent and the tester.")
    if harness and SUPERAGENT_ONLY.match(command.strip()) and role != "superagent":
        return deny("Proxyman rules, SSL domains, flows, payloads and pane messages belong to the superagent; an executor "
                    "switches a rule of its run on or off with python3 qa.py proxy rule on|off when its order says so.")
    decision = check_device_command(command, role)
    if decision:
        return decision
    if re.search(r"\bcheck-tests\b.*\bpush\b", command):
        if role != "superagent" or not consented(root, "testomatio-publish"):
            return deny("testomat.io writes need the tester's acceptance of the change list and run only from the "
                        "superagent (rule 6, gate 20).")
    for match in re.finditer(r"--(?:environment|env)[= ](\S+)", command):
        from scripts.profile import is_production
        if is_production(match.group(1).strip("'\""), _profile(root)):
            return deny("Production is never a QA target (rule 8).")
    return None


def split_heredocs(command: str) -> tuple[str, list[tuple[str, str]]]:
    """The shell text of a command without its heredoc bodies, and each body with the line whose command reads it."""
    lines = command.split("\n")
    shell, bodies, i = [], [], 0
    while i < len(lines):
        line = lines[i]
        shell.append(line)
        i += 1
        for match in HEREDOC.finditer(line):  # bodies follow the line in the order of their operators
            strip, delimiter, body = match.group(1) == "-", match.group(3), []
            while i < len(lines) and (lines[i].lstrip("\t") if strip else lines[i]) != delimiter:
                body.append(lines[i])
                i += 1
            i += 1  # the delimiter line
            bodies.append((line, "\n".join(body)))
    return "\n".join(shell), bodies


def reaches_services(command: str) -> bool:
    """Whether a shell command can reach Jira, testomat.io or Postman outside the harness wrappers: a service's own CLI,
    or a host of theirs together with a network client in the shell text or a network API in interpreter code. A heredoc
    that a shell runs is shell text, one an interpreter runs is code, any other (cat > notes.md) is data (0.7.6)."""
    shell, bodies = split_heredocs(command)
    shell_text = "\n".join([shell] + [body for line, body in bodies if SHELL_FEED.search(line)])
    if SERVICE_CLI.search(shell_text):
        return True
    if not EXTERNAL_HOSTS.search(command):
        return False
    if NETWORK_CLIENT.search(shell_text):
        return True
    # a body is code when an interpreter runs anywhere in the command (python3 - <<EOF, or cat > x.py <<EOF && python3 x.py)
    runs_code = CODE_FEED.search(shell_text)
    code = [body for line, body in bodies if runs_code and not SHELL_FEED.search(line)]
    inline = INLINE_CODE.search(shell_text) or re.search(r"\bosascript\s+-e\b", shell_text)
    return bool(NETWORK_API.search("\n".join(code + ([shell_text] if inline else []))))


def check_type_secret(command: str, role: str) -> Decision | None:
    """A stored password is typed only by the executor pane of the platform it names (0.7.6); the script checks the
    same through QA_ROLE and the run's aliases."""
    match = re.search(r"--platform[= ]+['\"]?(\w+)", command)
    platform = match.group(1) if match else "ios"  # the device parser's default
    if role != f"pane:exec-{platform}":
        return deny(f"python3 qa.py device type-secret runs only in the {platform} executor's pane: the superagent, the "
                    "roles and the other panes never type a password (rule 9).")
    return None


def check_device_command(command: str, role: str) -> Decision | None:
    """Device control belongs to executor panes and harness scripts (brief section 4, rule 14)."""
    if is_harness_invocation(command):
        return None
    if role == "superagent" and (AGENT_DEVICE.search(command) or DEVICE_CLI.search(command)):
        return deny("The superagent never steers devices: executors do it in their panes, scripts through python3 qa.py.")
    if role.startswith("pane:") or role.startswith("subagent:"):
        if AGENT_DEVICE_DENY.search(command):
            return deny("This agent-device command installs, resets, reconfigures or exposes the device; executors never do "
                        "that (rule 14). OS settings change only through harness scripts that record them.")
        if DEVICE_CLI.search(command):
            return deny("Use agent-device for the UI and python3 qa.py device|exec ... for screenshots, trees, recordings, "
                        "Maestro and logs: raw adb, maestro and xcrun calls bypass the device session record (rule 14).")
    return None


def check_mcp(tool: str, tool_input: dict, root: Path, role: str) -> Decision | None:
    if PROXYMAN_WRITE.match(tool):
        return deny("Proxyman changes go through python3 qa.py proxy rule|ssl ...: the run records each rule, tool and SSL "
                    "domain and restores them at cleanup (rule 14, gate 12). Proxyman MCP stays for reading flows.")
    if TESTOMAT_WRITE.match(tool):
        return deny("testomat.io writes go through check-tests after the tester accepts the change list (rule 6, gate 20).")
    if ATLASSIAN_DESTRUCTIVE.match(tool):
        return deny("The harness never deletes or irreversibly changes Jira or Confluence content (rule 6); the tester does "
                    "it in Jira or Confluence when it is needed.")
    execute = ATLASSIAN_EXECUTE_WRITE.match(tool)
    if ATLASSIAN_WRITE.match(tool) or execute:
        if role != "superagent":
            return deny("Only the superagent may write to Jira, after consent (rule 6).")
        if _profile(root).get("tracker", {}).get("jira_comment_publish", "draft") == "draft":
            return deny("jira_comment_publish is 'draft': prepare the comment locally; the tester copies it (rule 6, gate 16).")
        what = f" ({tool_input.get('name') or 'unnamed operation'} through executeWrite)" if execute else ""
        return Decision("ask", f"Jira write{what}: confirm this exact action (rule 6, gate 16).")
    search = _jira_search(tool, tool_input)
    if search is not None:
        what, args = search
        limit = _profile(root).get("tracker", {}).get("mcp_search_max_results", 50)
        fields = args.get("fields")
        size = args.get("maxResults", args.get("limit"))
        if not fields or not isinstance(size, int) or size > limit:
            return deny(f"Atlassian search{what} needs an explicit field list and maxResults <= {limit}; for counts use "
                        "qa.py stats (rule 52).")
    return None


def _confluence_tool(tool: str) -> bool:
    """The tool's own name (after mcp__<server>__) names Confluence; the cross-product `search` can return Jira issues."""
    return "confluence" in tool.split("__", 2)[-1].lower()


def _jira_search(tool: str, tool_input: dict) -> tuple[str, dict] | None:
    """The rule 52 search a call runs, with the arguments to check: an Atlassian MCP search tool and its input, or a
    search operation run through executeRead and its `inputs` (an operation name with "search" and without
    "confluence", as for the tools). None for any other call."""
    if ATLASSIAN_EXECUTE_READ.match(tool):
        name = tool_input.get("name")
        if not isinstance(name, str) or "search" not in name.lower() or "confluence" in name.lower():
            return None
        inputs = tool_input.get("inputs")
        return f" ({name} through executeRead, in inputs)", inputs if isinstance(inputs, dict) else {}
    if ATLASSIAN_SEARCH.match(tool) and not _confluence_tool(tool):
        return "", tool_input
    return None


# --- pane limits (rule 65) -----------------------------------------------------------------------

def _context_usage(payload: dict, root: Path, env: dict) -> tuple[float | None, int | None]:
    """Context of the pane session as (percent, tokens): status line metrics first, else the transcript tail."""
    session = payload.get("session_id", "")
    metrics = Path(root) / ".cache/context" / f"{re.sub(r'[^A-Za-z0-9_-]', '_', session)}.json"
    window = float(env.get("QA_CONTEXT_WINDOW", 1_000_000))
    if session and metrics.is_file():
        try:
            data = read_json(metrics)
            pct = data.get("used_percentage")
            if pct is not None:
                size = data.get("context_window_size") or window
                tokens = data.get("context_tokens")
                return float(pct), int(tokens if tokens is not None else float(pct) * float(size) / 100)
        except Exception:
            pass
    transcript = payload.get("transcript_path")
    if not transcript or not Path(transcript).is_file():
        return None, None
    with open(transcript, "rb") as handle:
        handle.seek(0, os.SEEK_END)
        handle.seek(max(0, handle.tell() - 400_000))
        tail = handle.read().decode("utf-8", "ignore").splitlines()
    for line in reversed(tail):
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        usage = (entry.get("message") or {}).get("usage")
        if entry.get("type") == "assistant" and usage:
            used = sum(usage.get(k, 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens"))
            return 100.0 * used / window, int(used)
    return None, None


def pane_limits(root: Path, env: dict) -> dict:
    """Batch limits of the pane: .cache/panes/<role>.json written by qa.py herdr prompt, then env, then the profile."""
    limits = {}
    role = env.get("QA_ROLE", "")
    cache = Path(root) / ".cache/panes" / f"{role}.json"
    if role and cache.is_file():
        try:
            limits = dict(read_json(cache).get("limits") or {})
        except Exception:
            limits = {}
    profile = _profile(root)
    if env.get("QA_MAX_TOOL_CALLS"):
        limits["tool_calls"] = int(env["QA_MAX_TOOL_CALLS"])
    if env.get("QA_CONTEXT_THRESHOLD_PCT"):
        limits["context_threshold_pct"] = float(env["QA_CONTEXT_THRESHOLD_PCT"])
    if env.get("QA_CONTEXT_THRESHOLD_TOKENS"):
        limits["context_threshold_tokens"] = int(env["QA_CONTEXT_THRESHOLD_TOKENS"])
    limits.setdefault("context_threshold_pct", float(profile.get("context_threshold_pct", 60)))
    limits.setdefault("context_threshold_tokens", int(profile.get("context_threshold_tokens", 150_000)))
    return limits


def _signature(tool: str, tool_input: dict) -> str:
    return hashlib.sha1((tool + json.dumps(tool_input, sort_keys=True, default=str)).encode()).hexdigest()


def _writes_result(tool: str, tool_input: dict) -> bool:
    path = tool_input.get("file_path", "")
    return tool in WRITE_TOOLS and bool(RESULT_FILE.search(path))


def check_automation(tool: str, tool_input: dict, root: Path, cwd: str | None, role: str) -> Decision | None:
    """The automation agent writes only automation/ and its result, drives only its own target through the harness and
    never a phone (rule 39); executors never write automation; the reviewer writes only its review (build step 6)."""
    if tool in WRITE_TOOLS:
        relpath = rel(root, tool_input.get("file_path", "") or "", cwd)
        in_automation = bool(relpath) and relpath.startswith("automation/")
        if role == "pane:exec-auto":
            own_result = bool(relpath) and bool(re.search(r"/results/exec-auto-[a-z]+-b\d+\.json$", "/" + relpath))
            mocked_body = bool(relpath) and bool(re.match(r"runs/.+/payloads/mocked/[^/]+$", relpath))  # a mutation rule's body
            if not (in_automation or own_result or mocked_body):
                return deny("The automation agent writes only under automation/, its result file and mocked bodies in "
                            "payloads/mocked/ of the run (brief section 4).")
        elif role.startswith("pane:") and in_automation:
            return deny("Executors never write automation; accepted candidates go to the automation agent (rule 31).")
        elif role == "subagent:automation-reviewer" and not (relpath and re.search(r"(^|/)automation-review[^/]*\.md$", relpath)):
            return deny("The automation reviewer writes only automation-review.md in the run folder (brief section 9).")
    if tool != "Bash":
        return None
    command = (tool_input.get("command") or "").strip()
    if role == "pane:exec-auto":
        if AGENT_DEVICE.search(command) or re.match(r"^python3 qa\.py (device|exec)\b", command):
            return deny("The automation agent never drives the executors' phones (rule 39): python3 qa.py automation "
                        "hierarchy|run|validate act on its own simulator or emulator.")
        match = AUTOMATION_OP.match(command)
        if match and match.group(1) not in AUTOMATION_AGENT_OPS:
            return deny(f"python3 qa.py automation {match.group(1)} belongs to the superagent; the automation agent runs "
                        f"{', '.join(sorted(AUTOMATION_AGENT_OPS))}.")
        return None
    if role != "superagent" and AUTOMATION_OP.match(command) and not (role == "subagent:automation-reviewer"
                                                                     and AUTOMATION_OP.match(command).group(1) == "lint"):
        return deny("python3 qa.py automation belongs to the superagent and the automation agent (build step 6).")
    if role != "superagent" and AUTOMATION_SUPERAGENT.match(command):
        return deny("Suites, impact, regression plans, readiness reports and automation orders belong to the superagent.")
    return None


def _web_session(root: Path, env: dict) -> dict:
    run_dir = env.get("QA_RUN_DIR")
    path = Path(run_dir) / "browser-session-web.json" if run_dir else None
    try:
        return read_json(path) if path and path.is_file() else {}
    except Exception:  # noqa: BLE001 - a broken session file only loses the host check
        return {}


def _approved(env: dict, case_ids: list[str]) -> bool:
    run_dir = env.get("QA_RUN_DIR")
    path = Path(run_dir) / "automation-approvals.json" if run_dir else None
    try:
        approvals = read_json(path) if path and path.is_file() else {}
    except Exception:  # noqa: BLE001
        approvals = {}
    return bool(case_ids) and all(c in approvals for c in case_ids)


def _expected_changed(before: str, after: str, additions: bool = False) -> bool:
    """Whether the expected values (assertion literals) differ. With `additions` (a charter's own reproducing test)
    only a changed or removed value counts: a new assertion makes the observation stricter, while changing one would
    turn a refuted hypothesis into a confirmed one (step 7 demo B: an added URL check was refused)."""
    from collections import Counter
    from scripts.automation_lint import assertion_literals
    old, new = Counter(v for _, v in assertion_literals(before)), Counter(v for _, v in assertion_literals(after))
    return bool(old - new) if additions else old != new


def check_web_design(tool: str, tool_input: dict, root: Path, cwd: str | None, role: str, env: dict) -> Decision | None:
    """The exec-web pane and the figma-compare subagent (build step 7)."""
    if role == "subagent:figma-compare" and tool in WRITE_TOOLS:
        relpath = rel(root, tool_input.get("file_path", "") or "", cwd) or ""
        if not re.search(r"(^|/)proposals/design-review-\d+\.json$", relpath):
            return deny("The Figma comparison writes only proposals/design-review-<n>.json in the run folder (brief section 8).")
        return None
    if role != "pane:exec-web":
        return None
    run_dir = env.get("QA_RUN_DIR") or ""
    if tool in WRITE_TOOLS:
        path = tool_input.get("file_path", "") or ""
        target = Path(path) if Path(path).is_absolute() else Path(cwd or root) / path
        if not run_dir or not Path(os.path.normpath(target)).is_relative_to(Path(run_dir).resolve()):
            return deny("The web executor writes only in its run folder: its result file and the tests in "
                        "automation/playwright/tests/ of the run (brief section 9).")
        if SPEC_FILE.search(path):
            edits = tool_input.get("edits") or ([{"old_string": tool_input.get("old_string", ""),
                                                  "new_string": tool_input.get("new_string", "")}] if tool != "Write" else [])
            new_text = tool_input.get("content", "") if tool == "Write" else "\n".join(e.get("new_string", "") for e in edits)
            if WEB_SKIP.search(new_text):
                return deny("test.fixme, test.skip and .only are never accepted: a test the healer cannot fix goes to log "
                            "triage as a possible defect (rule 63, brief section 9).")
            from scripts.web import CASE_HEADER
            current = target.read_text(encoding="utf-8") if target.is_file() else ""
            cases = CASE_HEADER.findall(current or new_text)
            after = new_text if tool == "Write" else current
            for e in edits:  # the file as it will be: an edit's snippet alone may cut a matcher in half
                after = after.replace(e.get("old_string", ""), e.get("new_string", ""),
                                      -1 if (e.get("replace_all") or tool_input.get("replace_all")) else 1)
            from scripts.web import CHARTER_HEADER
            changed = _expected_changed(current, after, additions=bool(CHARTER_HEADER.search(current)))
            if current and changed and not _approved(env, cases):
                return deny("This change alters an expected value of an assertion (the literal a matcher checks). The healer "
                            "may change locators, matchers, waits and input data, never what the case expects (rule 63). "
                            "Keep the assertion and report the case as a FAIL candidate, or name the proposed value in "
                            "assertion_proposals of your result for the tester.")
        return None
    if PLAYWRIGHT_MCP.match(tool):
        if tool.split("__")[-1] not in PLAYWRIGHT_ALLOWED:
            return deny(f"{tool.split('__')[-1]} is not one of the generator's and healer's tools the web executor uses: no "
                        "page code, cookies, storage, request bodies, coordinates or routes (rules 9 and 63; skill qa-exec-web).")
        if tool.endswith("generator_write_test"):
            code = tool_input.get("code", "") or ""
            name = str(tool_input.get("fileName", "") or "")
            target = Path(os.path.normpath(Path(name) if Path(name).is_absolute() else Path(root) / name))
            tests = Path(run_dir).resolve() / "automation/playwright/tests" if run_dir else None
            if tests is None or not target.is_relative_to(tests) or not name.endswith(".spec.ts"):
                return deny("generator_write_test writes <run>/automation/playwright/tests/<case id>-<name>.spec.ts of the "
                            "order's run (fileName from the harness root), nowhere else (brief section 9).")
            if WEB_SKIP.search(code):
                return deny("A generated test never uses fixme, skip or only (rule 63).")
            if not re.search(r"^\s*//\s*qa-(case:\s*L-[0-9a-f]{6,12}|charter:\s*CH-[0-9]+)\b", code, re.M) \
                    or "./fixtures" not in code:
                return deny("A generated test starts with // qa-case: L-<id> (or // qa-charter: CH-<n> for a finding of an "
                            "exploratory session) and imports test and expect from './fixtures' (skill qa-exec-web).")
        url = tool_input.get("url")
        if tool.endswith("browser_navigate") and isinstance(url, str) and re.match(r"https?://", url):
            hosts = [h for h in (_web_session(root, env).get("allowed_hosts") or []) if h]
            from urllib.parse import urlsplit
            host = urlsplit(url).hostname or ""
            if hosts and not any(host == h or host.endswith("." + h) for h in hosts):
                return deny(f"{host} is not a host of the run's environment (browser-session-web.json); never production "
                            "(rule 8).")
        return None
    if tool == "Bash":
        command = (tool_input.get("command") or "").strip()
        if command.startswith("python3 qa.py web") and not WEB_PANE_OPS.match(command):
            return deny("The web executor runs python3 qa.py web test only; sessions, specs, validation, probes and "
                        "promotion belong to the superagent.")
        if AGENT_DEVICE.search(command) or re.match(r"^python3 qa\.py (device|exec maestro)\b", command):
            return deny("The web executor has no device: its browser is the playwright-test MCP server and qa.py web test.")
        if re.search(r"(^|[\s;&|(])(npx|node_modules/\.bin/)?playwright\s", command):
            return deny("Run Playwright through python3 qa.py web test (the wrapper passes the session and writes the "
                        "evidence, rule 9) or through the playwright-test MCP tools.")
    return None


def check_pane_limits(payload: dict, root: Path, env: dict) -> Decision | None:
    """Loop guard (three identical calls) and context or tool-call limits with a grace period."""
    tool, tool_input = payload.get("tool_name", ""), payload.get("tool_input") or {}
    session = payload.get("session_id") or "unknown"
    store = Path(root) / ".cache/hooks" / f"{re.sub(r'[^A-Za-z0-9_-]', '_', session)}.json"
    store.parent.mkdir(parents=True, exist_ok=True)
    data = read_json(store) if store.is_file() else {"calls": 0, "recent": [], "limit_hit_at": None}
    data["calls"] += 1
    signature = _signature(tool, tool_input)
    data["recent"] = (data["recent"] + [signature])[-3:]
    decision = None
    if len(data["recent"]) == 3 and len(set(data["recent"])) == 1:
        data["recent"] = []
        decision = deny("Loop detected: the same tool call three times in a row. Stop, write your result file with "
                        "carry_over and the remaining cases in returned[], and end the batch (rule 65).")
    else:
        reasons = []
        limits = pane_limits(root, env)
        max_calls = int(limits.get("tool_calls") or 0)
        if max_calls and data["calls"] > max_calls:
            reasons.append(f"tool-call limit {max_calls}")
        pct, tokens = _context_usage(payload, root, env)
        threshold = float(limits["context_threshold_pct"])
        cap = int(limits["context_threshold_tokens"])
        if pct is not None and pct >= threshold:
            reasons.append(f"context {pct:.0f}% >= {threshold:.0f}%")
        elif tokens is not None and tokens >= cap:
            reasons.append(f"context {tokens} tokens >= {cap} (decision 2026-11-30)")
        if reasons:
            grace = int(env.get("QA_GRACE_CALLS", DEFAULT_GRACE_CALLS))
            if data["limit_hit_at"] is None:
                data["limit_hit_at"] = data["calls"]
                decision = deny(f"Batch limit reached ({', '.join(reasons)}). Finish only the current case, write "
                                f"results with carry_over and the rest in returned[], then end the batch. "
                                f"You have {grace} more tool calls (rule 65).")
            elif data["calls"] - data["limit_hit_at"] > grace and not _writes_result(tool, tool_input):
                decision = deny("Batch limit grace is used up: only writing results/exec-<role>.json is allowed now (rule 65).")
    write_json_atomic(store, data)
    return decision


# --- entry points --------------------------------------------------------------------------------

def pre_tool_use(payload: dict, root: Path = ROOT, env: dict | None = None) -> Decision | None:
    env = dict(os.environ if env is None else env)
    tool = payload.get("tool_name", "")
    tool_input = payload.get("tool_input") or {}
    role = role_of(payload, env)
    if tool in AGENT_TOOLS:
        decision = check_agent(tool_input, root, payload.get("session_id"), role)
        if decision:
            return decision
    decision = check_paths(tool, tool_input, root, payload.get("cwd"), role, payload.get("session_id"))
    if decision:
        return decision
    decision = check_automation(tool, tool_input, root, payload.get("cwd"), role)
    if decision:
        return decision
    decision = check_web_design(tool, tool_input, root, payload.get("cwd"), role, env)
    if decision:
        return decision
    if tool == "Bash":
        decision = check_bash(tool_input.get("command", ""), root, role)
        if decision:
            return decision
    if tool.startswith("mcp__"):
        decision = check_mcp(tool, tool_input, root, role)
        if decision:
            return decision
    if role.startswith("pane:"):
        return check_pane_limits(payload, root, env)
    return None


def session_start(payload: dict, root: Path = ROOT, env: dict | None = None) -> dict | None:
    if payload.get("source") == "fork":
        return {"continue": False, "stopReason": "Forked sessions are disabled in the QA harness (rule 54)."}
    env = dict(os.environ if env is None else env)
    register_pane_session(payload, root, env)
    if env.get("QA_ROLE") or payload.get("source") == "compact":
        return None  # panes and subagents never change core files; a compaction repeats the session's warning
    return core_drift_warning(root)


def core_drift_warning(root: Path) -> dict | None:
    """The superagent and the tester see core files the deployment changed since its last upgrade (0.5.8)."""
    from scripts import core_paths
    try:
        found = core_paths.drift(root)
    except Exception:  # noqa: BLE001 - a session start never fails on this check
        return None
    if not found or not found["files"]:
        return None
    text = core_paths.drift_message(found)
    return {"systemMessage": text, "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}


def register_pane_session(payload: dict, root: Path, env: dict) -> Path | None:
    """A pane session (QA_ROLE, QA_RUN_DIR) appends its ID and transcript to <run>/pane-sessions.jsonl, so the run
    budget counts it, also after /clear started a new session (step 0 A15, rule 44)."""
    role, run_dir = env.get("QA_ROLE"), env.get("QA_RUN_DIR")
    if not role or not run_dir or not payload.get("session_id"):
        return None
    run_path = Path(run_dir).resolve()
    if not run_path.is_relative_to(Path(root).resolve()) or not (run_path / "run.json").is_file():
        return None
    line = json.dumps({"role": role, "session_id": payload["session_id"], "transcript": payload.get("transcript_path"),
                       "source": payload.get("source"), "kind": "pane"})
    target = run_path / "pane-sessions.jsonl"
    try:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        return None
    return target


def statusline(payload: dict, root: Path = ROOT) -> str:
    """Write context metrics for the guards and return a one-line status (step 0, A18)."""
    session = payload.get("session_id") or "unknown"
    window = payload.get("context_window") or {}
    usage = window.get("current_usage") or {}
    tokens = sum(usage.get(k, 0) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens",
                                                "output_tokens")) if isinstance(usage, dict) and usage else None
    metrics = {"used_percentage": window.get("used_percentage"), "context_window_size": window.get("context_window_size"),
               "context_tokens": tokens, "cost_usd": (payload.get("cost") or {}).get("total_cost_usd"),
               "rate_limits": payload.get("rate_limits"), "updated_at": iso()}
    target = Path(root) / ".cache/context"
    target.mkdir(parents=True, exist_ok=True)
    write_json_atomic(target / f"{re.sub(r'[^A-Za-z0-9_-]', '_', session)}.json", metrics)
    model = (payload.get("model") or {}).get("display_name", "?")
    pct = metrics["used_percentage"]
    cost = metrics["cost_usd"]
    return f"{model} · ctx {pct if pct is not None else '?'}% · ${cost:.2f}" if cost is not None else \
        f"{model} · ctx {pct if pct is not None else '?'}%"

