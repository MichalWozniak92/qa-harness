"""testomat.io wrapper: credentials from the keychain, the official MCP server and the check-tests CLI.

The keychain entry `qa-harness.<project_slug>.testomat` holds the project API key (prefix `tstmt_`) with the
project ID in the account field (decision 2026-11-26). Roles never see the key: the wrapper passes it to the
child process environment and masks it in any output. Writes (push, MCP create/update) run only from the
superagent after the change list is accepted (rule 6, gate 20); `qa.py` exposes only `pull` and the conflict
check, and the guard hook blocks `check-tests push` without consent.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from scripts import keychain
from scripts.common import HarnessError
from scripts.mcp_stdio import StdioClient

MCP_PACKAGE = "@testomatio/mcp@3.2.0"
CHECK_TESTS = "check-tests@0.22.2"
TEST_ID = re.compile(r"^id:\s*(@T[0-9a-f]{8})\s*$", re.M)


def credentials(data: dict, runner=None) -> tuple[str, str]:
    kwargs = {"runner": runner} if runner else {}
    return keychain.read_account(data, "testomat", **kwargs), keychain.read_secret(data, "testomat", **kwargs)


def api_error(result: dict) -> str | None:
    """The error of an MCP tool answer. The server reports API failures as a normal answer whose JSON carries
    `error` and `status` (step 2: 403 'Token project does not match requested project' with isError false)."""
    if result.get("is_error"):
        return (result.get("text") or "tool error")[:300]
    data = result.get("data")
    if isinstance(data, dict) and data.get("error"):
        details = (data.get("details") or {}).get("error") if isinstance(data.get("details"), dict) else data.get("details")
        return f"HTTP {data.get('status', '?')}: {details or data['error']}"[:300]
    return None


def mcp(data: dict, tools: str = "read", popen=None, runner=None) -> StdioClient:
    """MCP client with TESTOMATIO_TOOLS=read|core|full; the superagent's .mcp.json uses read only."""
    if tools not in {"read", "core", "full"}:
        raise HarnessError("tools must be read, core or full")
    project, token = credentials(data, runner)
    env = {"TESTOMATIO_PROJECT_ID": project, "TESTOMATIO_PROJECT_TOKEN": token, "TESTOMATIO_TOOLS": tools}
    kwargs = {"popen": popen} if popen else {}
    return StdioClient(["npx", "-y", MCP_PACKAGE], env=env, timeout=90, **kwargs)


def check_tests(data: dict, args: list[str], cwd: Path, runner=subprocess.run, cred_runner=None, timeout: int = 600) -> dict:
    """Run check-tests with TESTOMATIO in the child environment only; the key is masked in the output."""
    project, token = credentials(data, cred_runner)
    import os
    env = dict(os.environ, TESTOMATIO=token)
    proc = runner(["npx", "-y", CHECK_TESTS, *args], cwd=str(cwd), env=env, capture_output=True, text=True, timeout=timeout)
    mask = lambda s: (s or "").replace(token, "[REDACTED:token]")
    return {"returncode": proc.returncode, "stdout": mask(proc.stdout), "stderr": mask(proc.stderr), "project": project}


def pull(data: dict, target: Path, suite_ids: list[str] | None = None, runner=subprocess.run, cred_runner=None) -> dict:
    target.mkdir(parents=True, exist_ok=True)
    args = ["pull", "-d", str(target), "--force"] + (["--suite-ids", ",".join(suite_ids)] if suite_ids else [])
    result = check_tests(data, args, target, runner, cred_runner)
    if result["returncode"] != 0:
        raise HarnessError("check-tests pull failed: " + (result["stderr"] or result["stdout"])[-400:])
    return result


def index_pulled(folder: Path) -> dict[str, dict]:
    """testomat.io test ID -> {file, text} from pulled Markdown files (one or many tests per file)."""
    found = {}
    for path in sorted(Path(folder).rglob("*.md")):
        text = path.read_text(encoding="utf-8")
        blocks = re.split(r"(?=^<!-- test\b)", text, flags=re.M)
        for block in blocks:
            match = TEST_ID.search(block)
            if match and block.startswith("<!-- test"):
                body = re.split(r"(?=^<!-- suite\b)", block, flags=re.M)[0]
                found[match.group(1)] = {"file": str(path.relative_to(folder)), "text": _normalise(body)}
    return found


def _normalise(text: str) -> str:
    return "\n".join(line.rstrip() for line in text.strip().splitlines())


def conflicts(base: Path, fresh: Path, ids: list[str]) -> list[dict]:
    """Cases changed in testomat.io after the task started: never overwritten, shown to the tester (gate 20)."""
    before, after = index_pulled(base), index_pulled(fresh)
    found = []
    for test_id in ids:
        if test_id not in before:
            continue
        if test_id not in after:
            found.append({"id": test_id, "change": "deleted upstream"})
        elif before[test_id]["text"] != after[test_id]["text"]:
            found.append({"id": test_id, "change": "changed upstream", "file": after[test_id]["file"]})
    return found


def id_map(root: Path) -> dict:
    path = Path(root) / "testcases/id-map.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def main(argv: list[str] | None = None) -> int:
    """`pull --run <run>`: baseline of existing cases at task start; `conflicts --run <run> --ids @T..`: fresh pull
    before publication and the list of cases changed upstream (gate 20). Reads only."""
    import argparse
    import sys
    from scripts import profile as profile_mod
    from scripts.common import ROOT
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("op", choices=["pull", "conflicts"])
    parser.add_argument("--run", required=True)
    parser.add_argument("--suite-ids")
    parser.add_argument("--ids", nargs="*", default=[])
    args = parser.parse_args(argv)
    try:
        data = profile_mod.load(ROOT)
        run = Path(args.run)
        suites = args.suite_ids.split(",") if args.suite_ids else None
        if args.op == "pull":
            pull(data, run / "testomat-baseline", suites)
            print(json.dumps({"baseline": str(run / "testomat-baseline"), "tests": len(index_pulled(run / "testomat-baseline"))}))
        else:
            pull(data, run / "testomat-fresh", suites)
            print(json.dumps({"conflicts": conflicts(run / "testomat-baseline", run / "testomat-fresh", args.ids)}))
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return 0
