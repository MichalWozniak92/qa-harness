"""herdr_ctl: every herdr call of the harness (brief section 8, "Orchestration through herdr"; step 0 B1-B7).

Entry points: `python3 qa.py herdr <op>` (runs outside the sandbox, which blocks the herdr socket) and
`scripts/herdr_ctl.sh <op>` for a terminal. Operations:
- check: inside herdr (HERDR_ENV=1), server protocol 22.
- start: split a pane without taking focus (env QA_ROLE, QA_RUN_DIR), start Claude with the role's agent definition,
  the role model, permission mode auto, project settings only, no MCP servers and no Agent tool; record the pane.
- clear: `/clear` sent as a prompt; success is a new session ID (step 0 A15; `--wait` reports a stall on /clear).
- prompt: the prompt only names the order file (long command lines are refused on macOS); the batch limits go to
  .cache/panes/<role>.json for the guard hooks.
- wait-any: waits without a model for the first event of the run's panes (done, blocked, exited, timeout) and
  enforces the batch time and cost limits from outside the pane (rule 65); prints one JSON line.
- message: one message file (orders/<role>-msg-<n>.md) to a waiting, blocked (after --interrupt) or running pane, when
  the profile allows it (exec.pane_messages, rule 54, 0.5.10); only the path goes into the pane.
- interrupt, close, notify (herdr toast, osascript when no client is attached, step 0 B4), read, start-script.
Never `herdr server stop` and never plain `herdr` in a pane (brief section 8, resilience rules).
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import time
from pathlib import Path

from scripts import profile as profile_mod
from scripts.common import ROOT, HarnessError, iso, parse_iso, read_json, write_json_atomic

PROTOCOL = 22
PANE_ROLES = {"exec-ios", "exec-android", "exec-web", "exec-auto"}
DISALLOWED = "Agent,WebFetch,WebSearch"
MAX_START_ARGS = 900  # macOS canonical line limit is 1024 bytes (herdr skill)
SETTLED = {"idle", "done"}


class Herdr:
    def __init__(self, runner=subprocess.run, session: str | None = None, env: dict | None = None):
        self.runner = runner
        self.env = dict(os.environ if env is None else env)
        self.session = session or self.env.get("QA_HERDR_SESSION")

    def argv(self, *args) -> list[str]:
        return ["herdr"] + (["--session", self.session] if self.session else []) + [str(a) for a in args]

    def call(self, *args, timeout: float = 60, ok_errors: tuple = ()) -> dict:
        try:
            proc = self.runner(self.argv(*args), capture_output=True, text=True, timeout=timeout)
        except FileNotFoundError:
            raise HarnessError("herdr is not installed (brew install herdr)") from None
        except subprocess.TimeoutExpired:
            raise HarnessError(f"herdr {' '.join(map(str, args[:2]))} timed out") from None
        text = (proc.stdout or "").strip() or (proc.stderr or "").strip()
        try:
            data = json.loads(text.splitlines()[-1]) if text else {}
        except json.JSONDecodeError:
            data = {"text": text}
        if proc.returncode != 0 or "error" in data:
            error = data.get("error") or {"code": "exit", "message": text[:300]}
            if error.get("code") in ok_errors:
                return {"error": error}
            raise HarnessError(f"herdr {' '.join(map(str, args[:2]))}: {error.get('code')}: {error.get('message')}")
        return data.get("result", data)

    def text(self, *args, timeout: float = 60) -> str:
        proc = self.runner(self.argv(*args), capture_output=True, text=True, timeout=timeout)
        return proc.stdout or proc.stderr or ""

    def socket_path(self) -> str | None:
        if self.env.get("HERDR_SOCKET_PATH"):
            return self.env["HERDR_SOCKET_PATH"]
        base = Path.home() / ".config/herdr"
        path = base / "sessions" / self.session / "herdr.sock" if self.session else base / "herdr.sock"
        return str(path) if path.exists() else None


# --- helpers -------------------------------------------------------------------------------------

def _state():
    from scripts import state
    return state


def _open_panes(run: dict, roles: list[str] | None = None) -> list[dict]:
    return [p for p in run.get("panes", []) if p["status"] == "open" and (not roles or p["role"] in roles)]


def pane_cache(root: Path, role: str) -> Path:
    return Path(root) / ".cache/panes" / f"{role}.json"


def agent_info(herdr: Herdr, name: str) -> dict:
    result = herdr.call("agent", "get", name, ok_errors=("agent_not_found", "not_found"))
    if "error" in result:
        return {"agent_status": "missing"}
    agent = result.get("agent", result)
    session = agent.get("agent_session") or {}
    return {"agent_status": agent.get("agent_status", "unknown"), "session_id": session.get("value"), "pane_id": agent.get("pane_id")}


def check(herdr: Herdr | None = None) -> dict:
    herdr = herdr or Herdr()
    if herdr.env.get("HERDR_ENV") != "1" and not herdr.session:
        raise HarnessError("Not inside herdr: start herdr, then Claude Code in the harness folder (brief section 8)")
    status = herdr.call("status", "--json")
    server = status.get("server", status)
    if not server.get("running"):
        raise HarnessError("The herdr server is not running")
    if server.get("protocol") != PROTOCOL:
        raise HarnessError(f"herdr protocol {server.get('protocol')} differs from the pinned {PROTOCOL}; re-run the step 0 herdr checks")
    return {"protocol": server.get("protocol"), "version": server.get("version"), "pane": herdr.env.get("HERDR_PANE_ID")}


WEB_MCP = "config/claude/mcp-playwright.json"


def claude_args(role: str, model: str) -> list[str]:
    args = ["--agent", role, "--model", model, "--permission-mode", "auto", "--setting-sources", "project,local",
            "--settings", "config/claude/pane-settings.json", "--strict-mcp-config", "--disallowedTools", DISALLOWED, "-n", role]
    if role == "exec-web":  # Playwright's test agents' tools (build step 7); no other pane gets an MCP server
        args[args.index("--strict-mcp-config") + 1:args.index("--strict-mcp-config") + 1] = ["--mcp-config", WEB_MCP]
    if len(" ".join(args)) > MAX_START_ARGS:
        raise HarnessError("pane start command is too long for the macOS terminal line limit")
    return args


def _role_model(root: Path, role: str, retest: bool) -> str:
    roles = read_json(Path(root) / "config/roles.json")["roles"]
    entry = roles.get(role)
    if not entry or entry["kind"] != "pane" or role not in PANE_ROLES:
        raise HarnessError(f"{role} is not a pane role in config/roles.json")
    return entry.get("retest_model") if retest and entry.get("retest_model") else entry["model"]


# --- operations ----------------------------------------------------------------------------------

def web_env(run_dir: Path, root: Path, role: str) -> list[str]:
    """The browser session for the exec-web pane's MCP server and Playwright config: base URL, hosts, viewport and the
    path of the stored session, which the role never reads (rule 9, build step 7)."""
    if role != "exec-web":
        return []
    from scripts import web
    sess = web.load_session(run_dir)
    values = {"QA_WEB_BASE_URL": sess["base_url"], "QA_WEB_ALLOWED_HOSTS": ",".join(sess["allowed_hosts"][1:]),
              "QA_WEB_VIEWPORT": sess["viewport"], "QA_WEB_LOCALE": sess.get("locale", "en-GB")}
    stored = web.storage_state_path(root, sess["environment"])
    if stored.is_file():
        values["QA_WEB_STORAGE_STATE"] = str(stored)
    cache = Path(root) / ".cache/web"
    cache.mkdir(parents=True, exist_ok=True)
    write_json_atomic(cache / "exec-web-env.json", dict(values, QA_RUN_DIR=str(Path(run_dir).resolve())))
    return [part for key, value in values.items() for part in ("--env", f"{key}={value}")]


def start(run_dir: Path, role: str, root: Path = ROOT, herdr: Herdr | None = None, retest: bool = False,
          from_pane: str | None = None) -> dict:
    herdr = herdr or Herdr()
    run_dir = Path(run_dir).resolve()
    data = profile_mod.load(root)
    model = _role_model(root, role, retest)
    run = _state().load(run_dir, "run.json", root)
    existing = _open_panes(run, [role])
    if existing and agent_info(herdr, role)["agent_status"] not in {"missing"}:
        return {"pane_id": existing[0]["pane_id"], "status": "already running"}
    split = ["pane", "split"] + (["--pane", from_pane] if from_pane else ["--current"]) + [
        "--direction", "right", "--cwd", str(Path(root).resolve()), "--no-focus",
        "--env", f"QA_ROLE={role}", "--env", f"QA_RUN_DIR={run_dir}"] + web_env(run_dir, root, role)
    pane = herdr.call(*split)["pane"]["pane_id"]
    timeout = (data.get("exec") or {}).get("pane_start_timeout_ms", 60000)
    started = herdr.call("agent", "start", role, "--kind", "claude", "--pane", pane, "--timeout", timeout, "--",
                         *claude_args(role, model), ok_errors=("agent_not_ready",))
    entry = {"role": role, "pane_id": pane, "agent_name": role, "kind": "agent", "created_at": iso(), "closed_at": None,
             "status": "open", "session_id": None}
    if "error" in started:
        screen = herdr.text("agent", "read", role, "--source", "visible", "--lines", "40")
        _state().add_pane(run_dir, entry, root)
        if "trust this folder" in screen.lower():
            return {"pane_id": pane, "status": "blocked", "reason": "workspace trust dialog: the tester accepts it once in the pane"}
        return {"pane_id": pane, "status": "blocked", "reason": "startup prompt in the pane; the tester answers it there"}
    entry["session_id"] = agent_info(herdr, role).get("session_id")
    _state().add_pane(run_dir, entry, root)
    return {"pane_id": pane, "status": "started", "model": model, "session_id": entry["session_id"]}


def start_script(run_dir: Path, role: str, command: str, root: Path = ROOT, herdr: Herdr | None = None,
                 from_pane: str | None = None, batch: str | None = None) -> dict:
    """A pane that runs a script without a model (exec-manual, brief section 8); the pane exits with the script."""
    herdr = herdr or Herdr()
    run_dir = Path(run_dir).resolve()
    if role != "exec-manual":
        raise HarnessError("Only exec-manual runs as a script pane")
    split = ["pane", "split"] + (["--pane", from_pane] if from_pane else ["--current"]) + [
        "--direction", "down", "--cwd", str(Path(root).resolve()), "--no-focus", "--env", f"QA_ROLE={role}", "--env", f"QA_RUN_DIR={run_dir}"]
    pane = herdr.call(*split)["pane"]["pane_id"]
    herdr.call("pane", "run", pane, f"{command}; exit")
    _state().add_pane(run_dir, {"role": role, "pane_id": pane, "agent_name": None, "kind": "script", "created_at": iso(),
                                "closed_at": None, "status": "open", "session_id": None, "batch": batch}, root)
    return {"pane_id": pane, "status": "started"}


def clear(run_dir: Path, role: str, root: Path = ROOT, herdr: Herdr | None = None, poll: float = 1.0) -> dict:
    """Empty conversation before every batch (rule 54): /clear, verified by a new session ID."""
    herdr = herdr or Herdr()
    data = profile_mod.load(root)
    before = agent_info(herdr, role)
    if before["agent_status"] not in SETTLED:
        raise HarnessError(f"{role} is {before['agent_status']}; clear only an idle pane")
    herdr.call("agent", "prompt", role, "/clear")
    deadline = time.monotonic() + (data.get("exec") or {}).get("clear_timeout_ms", 30000) / 1000
    while time.monotonic() < deadline:
        now = agent_info(herdr, role)
        if now["session_id"] and now["session_id"] != before["session_id"] and now["agent_status"] in SETTLED:
            _state().update_pane(run_dir, role, {"session_id": now["session_id"]}, root)
            return {"role": role, "cleared": True, "session_id": now["session_id"]}
        time.sleep(poll)
    raise HarnessError(f"{role}: no new session after /clear; plan B is a new agent start in the same pane (step 0 A15)")


def prompt(run_dir: Path, role: str, order_md: str, root: Path = ROOT, herdr: Herdr | None = None, poll: float = 1.0) -> dict:
    herdr = herdr or Herdr()
    run_dir = Path(run_dir).resolve()
    run = _state().load(run_dir, "run.json", root)
    batch = next((b for b in run.get("batches", []) if b.get("order") == order_md), None)
    if batch is None:
        raise HarnessError(f"{order_md} is not the order of a queued batch")
    info = agent_info(herdr, role)
    if info["agent_status"] not in SETTLED:
        raise HarnessError(f"{role} is {info['agent_status']}; prompt only an idle pane (a blocked pane waits for the tester)")
    order_path = run_dir / order_md  # absolute: a pane's environment may name another folder (build step 3 rehearsal)
    cache = {"role": role, "run_dir": str(run_dir), "batch_id": batch["id"], "order": order_md, "result": batch["result"],
             "limits": batch.get("limits") or {}, "prompted_at": iso(), "session_id": info["session_id"]}
    pane_cache(root, role).parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(pane_cache(root, role), cache)
    herdr.call("agent", "prompt", role, f"Execute {order_path}")
    deadline = time.monotonic() + 15
    status = "idle"
    while time.monotonic() < deadline:
        status = agent_info(herdr, role)["agent_status"]
        if status in {"working", "blocked"}:
            break
        time.sleep(poll)
    if status not in {"working", "blocked"}:
        raise HarnessError(f"{role} did not start working within 15 s (prompt stalled); read the screen with "
                           "python3 qa.py herdr read before prompting again, never re-prompt blindly")
    _state().update_batch(run_dir, batch["id"], {"status": "running", "started_at": iso(),
                                                 "attempts": int(batch.get("attempts") or 0) + 1}, root)
    return {"role": role, "batch": batch["id"], "status": status}


MESSAGE_SECTIONS = ["Reply to", "Instruction"]
MESSAGE_NAME = re.compile(r"^orders/(exec-[a-z]+)-msg-[1-9][0-9]*\.md$")
MAX_MESSAGE_CHARS = 4000
# rule 54: a message carries facts and an instruction, never the conversation or a summary of it
CONVERSATION = re.compile(r"\b(as (we|I) (discussed|agreed)|we discussed|our conversation|this conversation|the conversation|"
                          r"the chat|transcript|summary of (the|our)|earlier (in|today) (the|this) (chat|session))\b", re.I)
SECRET = re.compile(r"(\bBearer\s+[A-Za-z0-9._-]{20,}|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}|(?<!L-)\b\d{6}\b(?=.*\bcode\b))", re.I)  # L-<6>: a case ID


def check_message(run_dir: Path, rel: str, role: str, root: Path = ROOT) -> list[str]:
    """A pane message is a small order: the template sections only, facts and an instruction, no conversation, no test
    account identifier, code or token (rules 9 and 54)."""
    problems = []
    match = MESSAGE_NAME.match(rel)
    if not match:
        return [f"{rel}: a message is orders/<role>-msg-<n>.md in the run folder"]
    if match.group(1) != role:
        problems.append(f"{rel} is named for {match.group(1)}, not {role}")
    path = Path(run_dir) / rel
    if not path.is_file():
        return problems + [f"{rel} does not exist: write it first"]
    text = path.read_text(encoding="utf-8")
    if len(text) > MAX_MESSAGE_CHARS:
        problems.append(f"{rel} has {len(text)} characters; a message is short (limit {MAX_MESSAGE_CHARS}), a new batch "
                        "goes into an order")
    sections = re.findall(r"^## (.+)$", text, re.M)
    if sections != MESSAGE_SECTIONS:
        problems.append(f"sections must be exactly {MESSAGE_SECTIONS}, found {sections} (rule 54)")
    if CONVERSATION.search(text):
        problems.append(f"{rel} refers to the conversation ({CONVERSATION.search(text).group(0)!r}); write the fact or "
                        "the decision itself (rule 54)")
    if SECRET.search(text):
        problems.append(f"{rel} holds what looks like a token or a one-time code (rule 9)")
    from scripts import account_mask
    if account_mask.mask_text(text, account_mask.load(root))[1]:
        problems.append(f"{rel} names a test account identifier or password; use the account's alias (rule 9)")
    return problems


def message(run_dir: Path, role: str, rel: str, root: Path = ROOT, herdr: Herdr | None = None, interrupt_first: bool = False,
            poll: float = 1.0) -> dict:
    """Send an executor pane one message file (exec.pane_messages, rule 54; decision 2026-12-04, 0.5.10): the answer a
    waiting pane asked for, or a correction of a running batch. Only the path goes into the pane ("Read <path>"); the
    file stays in orders/ and the send is recorded on the pane in run.json. A pane with an open dialog (`blocked`) is
    answered only after `--interrupt` closes the dialog."""
    import hashlib
    herdr = herdr or Herdr()
    run_dir = Path(run_dir).resolve()
    data = profile_mod.load(root)
    if not (data.get("exec") or {}).get("pane_messages"):
        raise HarnessError("Pane messages are off for this project (exec.pane_messages in config/project.json, rule 54); "
                           "the tester answers in the pane, or interrupt the batch and send a new order")
    if role not in PANE_ROLES:
        raise HarnessError(f"{role} is not an executor pane role")
    run = _state().load(run_dir, "run.json", root)
    if not [p for p in _open_panes(run, [role]) if p["kind"] == "agent"]:
        raise HarnessError(f"{role} has no open agent pane in this run")
    rel = Path(rel).as_posix()
    if Path(rel).is_absolute():
        try:
            rel = Path(rel).resolve().relative_to(run_dir).as_posix()
        except ValueError:
            raise HarnessError(f"{rel} is outside the run folder") from None
    problems = check_message(run_dir, rel, role, root)
    if problems:
        raise HarnessError("Message refused:\n  " + "\n  ".join(problems))
    before = agent_info(herdr, role)["agent_status"]
    if before == "missing":
        raise HarnessError(f"{role} has no running agent (python3 qa.py herdr start)")
    interrupted = False
    if before == "blocked":
        if not interrupt_first:
            raise HarnessError(f"{role} shows a dialog (permission or question) that the tester answers in the pane; with "
                               "--interrupt the dialog is closed (Esc) and the message follows")
        herdr.call("agent", "send-keys", role, "esc", ok_errors=("agent_not_found",))
        interrupted = True
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and agent_info(herdr, role)["agent_status"] == "blocked":
            time.sleep(poll)
    path = run_dir / rel
    herdr.call("agent", "prompt", role, f"Read {path}: a message from the superagent for your batch.")
    after, resent = agent_info(herdr, role)["agent_status"], False
    if before != "working":  # a settled pane starts working on the message; text left in the input box gets one Enter
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and after not in {"working", "blocked"}:
            time.sleep(poll)
            after = agent_info(herdr, role)["agent_status"]
        if after not in {"working", "blocked"}:
            herdr.call("agent", "send-keys", role, "enter", ok_errors=("agent_not_found",))
            resent = True
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and after not in {"working", "blocked"}:
                time.sleep(poll)
                after = agent_info(herdr, role)["agent_status"]
    entry = {"file": rel, "sent_at": iso(), "status_before": before, "status_after": after, "interrupted": interrupted,
             "enter_resent": resent, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()[:16]}
    pane = _open_panes(_state().load(run_dir, "run.json", root), [role])[-1]
    _state().update_pane(run_dir, role, {"messages": list(pane.get("messages") or []) + [entry]}, root, pane["pane_id"])
    if before != "working" and after not in {"working", "blocked"}:
        raise HarnessError(f"{role} did not start on the message (still {after}); read the screen with python3 qa.py "
                           "herdr read before sending it again")
    return dict(entry, role=role, delivered="queued for the running batch" if before == "working" else "started",
                next="the drive reports the batch" if before == "working" else
                f"python3 qa.py herdr wait-any <run> reports when {role} has finished with it (event message_done)")


def notify(title: str, body: str, herdr: Herdr | None = None, runner=subprocess.run) -> dict:
    herdr = herdr or Herdr()
    try:
        result = herdr.call("notification", "show", title, "--body", body)
    except HarnessError as exc:
        result = {"shown": False, "reason": str(exc)}
    if result.get("shown"):
        return {"shown": True, "via": "herdr"}
    script = f"display notification {json.dumps(body)} with title {json.dumps(title)}"
    proc = runner(["osascript", "-e", script], capture_output=True, text=True, timeout=10)
    return {"shown": proc.returncode == 0, "via": "osascript", "herdr_reason": result.get("reason")}


def interrupt(run_dir: Path, role: str, root: Path = ROOT, herdr: Herdr | None = None, hard: bool = False) -> dict:
    herdr = herdr or Herdr()
    herdr.call("agent", "send-keys", role, "esc", ok_errors=("agent_not_found",))
    if hard:
        time.sleep(1)
        herdr.call("agent", "send-keys", role, "ctrl+c", ok_errors=("agent_not_found",))
    return {"role": role, "interrupted": True, "hard": hard}


def close(run_dir: Path, roles: list[str] | None = None, root: Path = ROOT, herdr: Herdr | None = None) -> list[str]:
    """Close only the panes this run created (brief section 8)."""
    herdr = herdr or Herdr()
    run = _state().load(Path(run_dir), "run.json", root)
    closed = []
    for pane in _open_panes(run, roles):
        herdr.call("pane", "close", pane["pane_id"], ok_errors=("pane_not_found", "not_found"))
        _state().update_pane(Path(run_dir), pane["role"], {"status": "closed", "closed_at": iso()}, root, pane["pane_id"])
        closed.append(pane["role"])
    return closed


def read_screen(role: str, lines: int = 120, herdr: Herdr | None = None) -> str:
    """Only after a timeout (brief section 8): never re-prompt blindly."""
    return (herdr or Herdr()).text("agent", "read", role, "--source", "recent-unwrapped", "--lines", lines)


# --- waiting without a model -----------------------------------------------------------------------

def _session_cost(root: Path, session_id: str | None) -> float:
    from scripts import usage_report
    if not session_id:
        return 0.0
    folder = usage_report.project_slug_dir(str(Path(root).resolve()))
    path = folder / f"{session_id}.jsonl"
    if not path.is_file():
        return 0.0
    return usage_report.transcript_usage(path, usage_report.prices(root))["cost_usd"]


def limit_exceeded(root: Path, role: str, herdr: Herdr, run_dir: Path | None = None) -> str | None:
    """Time or cost over the limits of the pane's batch, only while that batch runs: the cache keeps `prompted_at` after
    the batch is done, and an idle pane was interrupted again and again in the step 4 demo."""
    path = pane_cache(root, role)
    if not path.is_file():
        return None
    cache = read_json(path)
    if run_dir is not None and not _batch_running(_state().load(Path(run_dir), "run.json", root), cache.get("batch_id", "")):
        return None
    limits = cache.get("limits") or {}
    elapsed = (time.time() - parse_iso(cache["prompted_at"]).timestamp()) / 60
    if limits.get("minutes") and elapsed > float(limits["minutes"]):
        return f"time limit {limits['minutes']} min"
    session = agent_info(herdr, role).get("session_id") or cache.get("session_id")
    if limits.get("cost_usd") and _session_cost(root, session) > float(limits["cost_usd"]):
        return f"cost limit USD {limits['cost_usd']}"
    return None


def _subscribe(path: str, panes: list[str]) -> socket.socket | None:
    try:
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.connect(path)
        subs = [{"type": "pane.agent_status_changed", "pane_id": p} for p in panes] + [{"type": "pane.exited"}, {"type": "pane.closed"}]
        client.sendall((json.dumps({"id": "qa-wait", "method": "events.subscribe", "params": {"subscriptions": subs}}) + "\n").encode())
        return client
    except OSError:
        return None


def _events(client: socket.socket, buffer: bytearray, seconds: float) -> list[dict]:
    client.settimeout(max(0.1, seconds))
    try:
        chunk = client.recv(65536)
    except socket.timeout:
        return []
    if not chunk:
        raise ConnectionError("herdr socket closed")
    buffer.extend(chunk)
    events = []
    while b"\n" in buffer:
        line, _, rest = bytes(buffer).partition(b"\n")
        buffer[:] = rest
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return events


def _handle_limit(run_dir: Path, root: Path, role: str, reason: str, herdr: Herdr) -> dict:
    from scripts import exec_queue
    cache = read_json(pane_cache(root, role))
    if not _batch_running(_state().load(Path(run_dir), "run.json", root), cache["batch_id"]):
        raise HarnessError(f"{cache['batch_id']} is not running; a limit applies only to a running batch")
    interrupt(run_dir, role, root, herdr, hard=True)
    exec_queue.finalize(run_dir, cache["batch_id"], "batch_limit", f"stopped by herdr_ctl: {reason} (rule 65)", root)
    _state().update_batch(run_dir, cache["batch_id"], {"status": "interrupted", "note": reason}, root)
    return {"event": "limit", "role": role, "reason": reason, "batch": cache["batch_id"], "result": cache["result"]}


def _reported_blocked(run: dict, role: str) -> bool:
    return any(p["role"] == role and p.get("blocked_since") for p in run.get("panes", []))


def _awaiting_message(pane: dict) -> dict | None:
    """The pane's last message when the pane started on it and has not settled since (a message outside a running
    batch: an answer, a correction after the result); wait-any reports its settling as `message_done`."""
    last = (pane.get("messages") or [None])[-1]
    if last and not last.get("settled_at") and last.get("status_after") in {"working", "blocked"}:
        return last
    return None


def _message_done(run_dir: Path, root: Path, pane: dict, status: str) -> dict:
    current = next((p for p in _open_panes(_state().load(run_dir, "run.json", root), [pane["role"]])
                    if p["pane_id"] == pane["pane_id"]), pane)
    messages = list(current.get("messages") or [])
    if messages:
        messages[-1] = dict(messages[-1], settled_at=iso())
        _state().update_pane(run_dir, pane["role"], {"messages": messages}, root, pane["pane_id"])
    return {"event": "message_done", "role": pane["role"], "status": status,
            "file": (messages[-1] if messages else {}).get("file")}


def _settled_event(run_dir: Path, root: Path, role: str, status: str) -> dict:
    """The event for a pane that stopped working. A `blocked` pane is reported once and remembered (`blocked_since`):
    while the tester answers in it, the next wait-any waits for the other panes instead of returning the same event
    (build step 4: two executors in parallel)."""
    _state().update_pane(run_dir, role, {"blocked_since": iso() if status == "blocked" else None}, root)
    cache_path = pane_cache(root, role)
    result = read_json(cache_path)["result"] if cache_path.is_file() else None
    exists = bool(result and (Path(run_dir) / result).is_file())
    return {"event": "blocked" if status == "blocked" else "done", "role": role, "status": status, "result": result,
            "result_exists": exists}


def wait_any(run_dir: Path, timeout_ms: int, root: Path = ROOT, herdr: Herdr | None = None, roles: list[str] | None = None,
             poll: float | None = None) -> dict:
    herdr = herdr or Herdr()
    run_dir = Path(run_dir).resolve()
    data = profile_mod.load(root)
    poll = poll or float((data.get("exec") or {}).get("wait_poll_seconds", 15))
    run = _state().load(run_dir, "run.json", root)
    panes = _open_panes(run, roles)
    if not panes:
        return {"event": "none", "detail": "no open panes in this run"}
    by_pane = {p["pane_id"]: p for p in panes}
    agents = [p for p in panes if p["kind"] == "agent"]
    scripts_ = [p for p in panes if p["kind"] == "script"]
    started = time.monotonic()
    finished = _script_done(run_dir, run, scripts_, root, herdr)
    if finished:
        return finished
    for pane in agents:  # an event before the subscription would be lost: read the current state first
        status = agent_info(herdr, pane["role"])["agent_status"]
        if status == "blocked" and _reported_blocked(run, pane["role"]):
            continue  # already reported; the tester answers in the pane while the other panes work
        if status != "blocked" and _reported_blocked(run, pane["role"]):
            _state().update_pane(run_dir, pane["role"], {"blocked_since": None}, root, pane["pane_id"])
        if status == "blocked" or (status in SETTLED and pane_cache(root, pane["role"]).is_file()
                                   and _batch_running(run, read_json(pane_cache(root, pane["role"]))["batch_id"])):
            return _settled_event(run_dir, root, pane["role"], status)
        if status in SETTLED and _awaiting_message(pane):
            return _message_done(run_dir, root, pane, status)
        if status == "missing":
            return {"event": "exited", "role": pane["role"], "pane_id": pane["pane_id"]}
    blocked = {p["role"] for p in agents if _reported_blocked(run, p["role"])}
    path = herdr.socket_path()
    client = _subscribe(path, list(by_pane)) if path else None
    buffer = bytearray()
    try:
        while (time.monotonic() - started) * 1000 < timeout_ms:
            if client is not None:
                try:
                    events = _events(client, buffer, poll)
                except (ConnectionError, OSError):
                    client.close()
                    client, events = None, []
            else:
                time.sleep(poll)
                events = [{"event": "poll"}]
            for event in events:
                name, body = event.get("event"), event.get("data") or {}
                pane = by_pane.get(body.get("pane_id"))
                if name in {"pane.exited", "pane.closed"} and pane:
                    _state().update_pane(run_dir, pane["role"], {"status": "closed", "closed_at": iso()}, root, pane["pane_id"])
                    return {"event": "exited", "role": pane["role"], "pane_id": pane["pane_id"]}
                if name == "pane.agent_status_changed" and pane:
                    status = body.get("agent_status")
                    if status == "blocked" and pane["role"] in blocked:
                        continue
                    if pane["role"] in blocked and status != "blocked":
                        blocked.discard(pane["role"])
                        _state().update_pane(run_dir, pane["role"], {"blocked_since": None}, root, pane["pane_id"])
                    if status == "blocked" or (status in SETTLED and _cache_running(run_dir, root, pane["role"])):
                        return _settled_event(run_dir, root, pane["role"], status)  # done -> idle of a merged batch is no news
                    if status in SETTLED and _awaiting_message(pane):
                        return _message_done(run_dir, root, pane, status)
                if name == "poll":
                    for agent in agents:
                        status = agent_info(herdr, agent["role"])["agent_status"]
                        if status == "blocked" and agent["role"] in blocked:
                            continue
                        if agent["role"] in blocked and status != "blocked":
                            blocked.discard(agent["role"])
                            _state().update_pane(run_dir, agent["role"], {"blocked_since": None}, root, agent["pane_id"])
                        if status == "blocked" or (status in SETTLED and _cache_running(run_dir, root, agent["role"])):
                            return _settled_event(run_dir, root, agent["role"], status)
                        if status in SETTLED and _awaiting_message(agent):
                            return _message_done(run_dir, root, agent, status)
            finished = _script_done(run_dir, run, scripts_, root, herdr)
            if finished:
                return finished
            for agent in agents:
                reason = limit_exceeded(root, agent["role"], herdr, run_dir)
                if reason:
                    return _handle_limit(run_dir, root, agent["role"], reason, herdr)
    finally:
        if client is not None:
            client.close()
    return {"event": "timeout", "waited_ms": timeout_ms}


def _script_done(run_dir: Path, run: dict, panes: list[dict], root: Path = ROOT, herdr: Herdr | None = None) -> dict | None:
    """A script pane (exec-manual) is done when its batch result has the completion marker manual_run.py writes; the
    pane's exit event alone was missed in the first demo (two wait-any timeouts after the tester had finished). The
    script exits its pane, so the pane is closed in run.json too (step 4 demo: it stayed `open` until `herdr close`).
    A pane started with its batch is matched to that batch; an older pane entry without one to any manual batch."""
    from scripts.manual_run import done_marker
    for pane in panes:
        for batch in run.get("batches", []):
            if batch["executor"] != "exec-manual" or not batch.get("result") or pane.get("batch") not in (None, batch["id"]):
                continue
            result = Path(run_dir) / batch["result"]
            if not done_marker(result).is_file():
                continue
            if batch["status"] in {"ordered", "running"} or pane.get("batch") == batch["id"]:
                if herdr is not None:
                    herdr.call("pane", "close", pane["pane_id"], ok_errors=("pane_not_found", "not_found"))
                _state().update_pane(Path(run_dir), pane["role"], {"status": "closed", "closed_at": iso()}, root,
                                     pane["pane_id"])
                if batch["status"] in {"ordered", "running"}:
                    return {"event": "done", "role": pane["role"], "status": "script finished", "result": batch["result"],
                            "result_exists": result.is_file()}
    return None


def _cache_running(run_dir: Path, root: Path, role: str) -> bool:
    """An idle pane counts as done only while the batch it was prompted with runs (polling saw an idle pane of a merged
    batch as done again and again)."""
    cache = pane_cache(root, role)
    return cache.is_file() and _batch_running(_state().load(Path(run_dir), "run.json", root), read_json(cache).get("batch_id", ""))


def _batch_running(run: dict, batch_id: str) -> bool:
    return any(b["id"] == batch_id and b["status"] == "running" for b in run.get("batches", []))
