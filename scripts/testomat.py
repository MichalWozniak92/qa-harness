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

MCP_PACKAGE = "@testomatio/mcp@3.4.0"
CHECK_TESTS = "check-tests@0.22.2"
TEST_ID = re.compile(r"^id:\s*(@T[0-9a-f]{8})\s*$", re.M)


def api_id(testomat_id: str) -> str:
    """The ID as the API and the MCP server take it: `@T1ad0f469` in a Markdown file is `1ad0f469` in a request (an
    `@T` or `T` form answers 404, found on the first project in 0.5.9); suites likewise without `@S`."""
    text = str(testomat_id).strip()
    return text[2:] if text[:2] in {"@T", "@S"} else text


def service(data: dict, target: str = "project") -> str:
    """Keychain service of a testomat.io target: the project, or the sandbox test project the profile names for
    publication (`testomatio.publish_target: sandbox`, decision 2026-12-02); both stay in the project's namespace."""
    return "testomat-sandbox" if target == "sandbox" else "testomat"


def publish_target(data: dict) -> str:
    return (data.get("testomatio") or {}).get("publish_target") or "project"


def credentials(data: dict, runner=None, target: str = "project") -> tuple[str, str]:
    kwargs = {"runner": runner} if runner else {}
    name = service(data, target)
    return keychain.read_account(data, name, **kwargs), keychain.read_secret(data, name, **kwargs)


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


def mcp(data: dict, tools: str = "read", popen=None, runner=None, target: str = "project") -> StdioClient:
    """MCP client with TESTOMATIO_TOOLS=read|core|full; the superagent's .mcp.json uses read only."""
    if tools not in {"read", "core", "full"}:
        raise HarnessError("tools must be read, core or full")
    project, token = credentials(data, runner, target)
    env = {"TESTOMATIO_PROJECT_ID": project, "TESTOMATIO_PROJECT_TOKEN": token, "TESTOMATIO_TOOLS": tools}
    kwargs = {"popen": popen} if popen else {}
    return StdioClient(["npx", "-y", MCP_PACKAGE], env=env, timeout=90, **kwargs)


def check_tests(data: dict, args: list[str], cwd: Path, runner=subprocess.run, cred_runner=None, timeout: int = 600,
                target: str = "project") -> dict:
    """Run check-tests with TESTOMATIO in the child environment only; the key is masked in the output."""
    project, token = credentials(data, cred_runner, target)
    import os
    env = dict(os.environ, TESTOMATIO=token)
    proc = runner(["npx", "-y", CHECK_TESTS, *args], cwd=str(cwd), env=env, capture_output=True, text=True, timeout=timeout)
    mask = lambda s: (s or "").replace(token, "[REDACTED:token]")
    return {"returncode": proc.returncode, "stdout": mask(proc.stdout), "stderr": mask(proc.stderr), "project": project}


def pull(data: dict, target: Path, suite_ids: list[str] | None = None, runner=subprocess.run, cred_runner=None,
         where: str = "project") -> dict:
    target = Path(target).resolve()  # check-tests resolves -d against its cwd, which is the target itself
    target.mkdir(parents=True, exist_ok=True)
    args = ["pull", "-d", str(target), "--force"] + (["--suite-ids", ",".join(suite_ids)] if suite_ids else [])
    result = check_tests(data, args, target, runner, cred_runner, target=where)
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
    """`pull --run <run>`: baseline of existing cases at task start (of the publication target with `--target`);
    `conflicts --run <run> --ids @T..`: fresh pull and the cases changed upstream (gate 20); `publish --run <run>`: the
    accepted change list, after the tester's consent (scripts/testomat_publish.py); `delete-sandbox --run <run>`: remove
    what the run published to the sandbox test project; `retire --run <run>`: delete the retired cases the tester named
    (consent testomatio-delete) and clean up testcases/, id-map.json and the automation index; `junit --run <run> --suite
    <folder>`: the automation results of a regression run (consent testomatio-junit, scripts/testomat_junit.py)."""
    import argparse
    import sys
    from scripts import profile as profile_mod
    from scripts.common import ROOT
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("op", choices=["pull", "conflicts", "publish", "delete-sandbox", "retire", "junit"])
    parser.add_argument("--target", choices=["project", "sandbox"], default="project")
    parser.add_argument("--run", required=True)
    parser.add_argument("--suite-ids")
    parser.add_argument("--ids", nargs="*", default=[])
    parser.add_argument("--suite", help="junit: a qa.py suite folder (its main group's reports)")
    parser.add_argument("--junit", nargs="*", default=[], help="junit: report files")
    parser.add_argument("--title")
    args = parser.parse_args(argv)
    try:
        data = profile_mod.load(ROOT)
        suites =args.suite_ids.split(",") if args.suite_ids else None
        if args.op == "junit":
            from scripts import run_folder, testomat_junit
            run_dir = run_folder.resolve_run(ROOT, args.run)
            files, case_of = testomat_junit.files_from_suite(Path(args.suite)) if args.suite else ([Path(f) for f in args.junit], None)
            outcome = testomat_junit.send(run_dir, files, ROOT, args.title, case_of)
            print(json.dumps(outcome, indent=2, ensure_ascii=False))
            return 0 if outcome.get("verified") else 3
        if args.op in {"publish", "delete-sandbox", "retire"}:
            from scripts import run_folder, testomat_publish
            run_dir = run_folder.resolve_run(ROOT, args.run)
            action = {"publish": testomat_publish.publish, "delete-sandbox": testomat_publish.delete_sandbox,
                      "retire": testomat_publish.retire}[args.op]
            outcome = action(run_dir, ROOT)
            print(json.dumps(outcome, indent=2, ensure_ascii=False))
            return 0 if outcome.get("verified", True) and not outcome.get("still_present") and not outcome.get("failed") else 3
        from scripts import run_folder
        run = run_folder.resolve_run(ROOT, args.run)  # a run ID or key, not only a path (first project 2026-12-05)
        if args.op == "pull":
            pull(data, run / "testomat-baseline", suites, where=args.target)
            print(json.dumps({"baseline": str(run / "testomat-baseline"), "tests": len(index_pulled(run / "testomat-baseline"))}))
        else:
            pull(data, run / "testomat-fresh", suites)
            print(json.dumps({"conflicts": conflicts(run / "testomat-baseline", run / "testomat-fresh", args.ids)}))
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return 0
