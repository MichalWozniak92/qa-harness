"""Gate 17: automation validators (`lint`) and the gate itself (`gate`), brief section 9 (review of automation).

`lint` checks the project's automation without a model:

- Maestro flows and subflows: `maestro check-syntax`; always-true and empty assertions; AI assertions (not deterministic
  evidence); a flow or subflow that does not end in a check of the end state (an assertion, `extendedWaitUntil` or
  `scrollUntilVisible`, or a `runFlow` whose subflow does); fixed pauses (`sleep`, `setTimeout` in scripts);
  coordinates (only with a `# qa-selector-gap:` line that names them); text selectors without a `# qa-selector-gap:`
  line (selector order of 2026-12-01: id, accessibility label, structure, visible text last); `when:` other than a
  platform branch; secrets and account identifiers written into the flow; a flow under `flows/` without `# qa-case:`; a
  full flow in no suite (tags `suite-pr`, `suite-nightly`, `suite-rc` or `regression`); a full flow without a
  `# qa-mutation:` or `# qa-mutation-none:` line (a warning here, an error at the gate). Missing AAA comments
  (`# Arrange`, `# Act`, `# Assert`) are a warning.
- Python API tests (`automation/api/`): Ruff, plus tests without an assertion, always-true asserts, `time.sleep` and
  secrets.
- Playwright tests (`*.spec.ts`, build step 7): ESLint with the Playwright plugin (`eslint.config.mjs`), `tsc --noEmit`
  (`config/tsconfig.playwright.json`) and own checks: a `// qa-case:` line, always-true and empty assertions,
  `test.fixme`/`test.skip`/`.only` (a skipped test is never accepted), fixed pauses, coordinates (`mouse.*`, `position:`),
  a browser action without `await`, secrets and account identifiers, imports from `./fixtures` (the navigation guard and
  the evidence), and a `// qa-mutation:` or `// qa-mutation-none:` line (a warning here, an error at the gate).

`gate <run> --case L-x` for a Playwright test written in the run (`web_gate`): lint green, three consecutive green runs of
the current test (`qa.py web validate`), the mutation probe killed in an assertion (or a recorded reason), every expected
value of its assertions found in the case's expected result, data or requirements (rule 58; otherwise the tester
approves it, rule 63) and the reviewer's verdict.

`gate <run> --case L-x` is gate 17 for one automated case: lint of its flow and subflows green, three consecutive green
validation runs of the current flow on each of its platforms, the flow's final assertions after a `# Assert` comment,
the mutation probe failed in one of them (or the flow states why no Proxyman rule can break it, `# qa-mutation-none:`), the assertion guard found no assertion change without
a requirement change (or the tester approved it), the reviewer's verdict is approve, and for a fixed defect the
before-and-after proof (rule 57) or its recorded reason. It writes `automation-gate-<case>.json` in the run folder.

Usage: python3 qa.py automation lint [paths ...] [--no-syntax] [--json]
       python3 qa.py automation gate <run> --case L-x
"""
from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

if __package__ in (None, ""):  # the post-write hook runs this file as a script (validate_written.py)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic  # noqa: E402

MAESTRO = "maestro"
SUITE_ROOT = "automation/maestro"
END_CHECKS = {"assertVisible", "assertNotVisible", "assertTrue", "extendedWaitUntil", "scrollUntilVisible"}
AI_ASSERTIONS = {"assertWithAI", "assertNoDefectsWithAI", "extractTextWithAI"}
SUITE_TAGS = {"suite-pr", "suite-nightly", "suite-rc", "regression"}
TOP_COMMAND = re.compile(r"^-\s+([A-Za-z]+)\s*:?\s*(.*)$")
TEXT_SELECTOR = re.compile(r"^-\s+(tapOn|assertVisible|assertNotVisible|doubleTapOn|longPressOn)\s*:\s*[\"']?[^\s{\"'][^\n]*$")
TEXT_KEY = re.compile(r"^\s+(text|element)\s*:\s*[\"']?[^\s{\"'$]")
POINT = re.compile(r"^\s*(point|start|end)\s*:\s*[\"']?\d+%?\s*,\s*\d+%?")
PAUSE = re.compile(r"\bsleep\s*\(|\bsetTimeout\s*\(|Thread\.sleep|\btime\.sleep\s*\(")
SECRET = re.compile(r"(?i)\b(password|passwd|secret|api[_-]?key|token|bearer)\b\s*[:=]?\s*[\"']?(?!\$\{)[A-Za-z0-9._\-+/=]{8,}")
JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.")
EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
ALWAYS_TRUE = re.compile(r"^-\s+assertTrue\s*:\s*[\"']?(\$\{\s*)?(true|1)(\s*\})?[\"']?\s*$", re.I)
MATCH_ALL = {"", '""', "''", '".*"', "'.*'", '"(?s).*"', "'(?s).*'", ".*", "(?s).*"}
GAP = re.compile(r"^#\s*qa-selector-gap:", re.M)
AAA = re.compile(r"^\s*#\s*(arrange|act|assert)\b", re.I | re.M)


def _finding(path: str, line: int, rule: str, message: str, severity: str = "error") -> dict:
    return {"file": path, "line": line, "rule": rule, "severity": severity, "message": message}


def commands(text: str) -> list[dict]:
    """Top-level commands of a Maestro file (after the `---` separator): name, inline value, first line, block lines."""
    lines = text.splitlines()
    start = next((i + 1 for i, l in enumerate(lines) if l.strip() == "---"), 0)
    found: list[dict] = []
    for number, line in enumerate(lines[start:], start + 1):
        match = TOP_COMMAND.match(line)
        if match:
            found.append({"name": match.group(1), "value": match.group(2).strip(), "line": number, "block": []})
        elif found and (line.startswith((" ", "\t")) or not line.strip()):
            found[-1]["block"].append(line)
    return found


def _run_flow_target(command: dict, base: Path) -> Path | None:
    value = command["value"]
    if not value:
        file = next((re.sub(r"^\s*file:\s*", "", l).strip().strip("'\"") for l in command["block"] if re.match(r"^\s*file:", l)), "")
        value = file
    return (base / value.strip("'\"")).resolve() if value.endswith((".yaml", ".yml")) else None


def ends_with_check(path: Path, seen: set | None = None) -> bool:
    seen = seen or set()
    if path in seen or not path.is_file():
        return False
    seen.add(path)
    items = commands(path.read_text(encoding="utf-8"))
    if not items:
        return False
    last = items[-1]
    if last["name"] in END_CHECKS:
        return True
    if last["name"] == "runFlow":
        target = _run_flow_target(last, path.parent)
        return bool(target) and ends_with_check(target, seen)
    return False


def lint_maestro(path: Path, root: Path, syntax: bool = True, runner=subprocess.run) -> list[dict]:
    rel = path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)
    text = path.read_text(encoding="utf-8")
    out: list[dict] = []
    if path.name in {"config.yaml", "config.yml"}:
        return out
    if syntax:
        try:
            proc = runner([MAESTRO, "check-syntax", str(path)], capture_output=True, text=True, timeout=120)
            if proc.returncode != 0:
                message = next((l for l in ((proc.stdout or "") + (proc.stderr or "")).splitlines()
                                if l.strip() and not l.startswith("WARNING")), "syntax error")
                out.append(_finding(rel, 1, "syntax", message[:300]))
        except FileNotFoundError:
            out.append(_finding(rel, 1, "syntax", "maestro is not installed: the syntax was not checked", "warning"))
    is_flow = "/flows/" in "/" + rel
    header = {k: v for k, v in re.findall(r"^#\s*qa-([a-z-]+):\s*(.+?)\s*$", text, re.M)}
    gap = bool(GAP.search(text))
    items = commands(text)
    for item in items:
        line = item["line"]
        if item["name"] in AI_ASSERTIONS:
            out.append(_finding(rel, line, "ai-assertion", f"{item['name']} is not deterministic evidence; assert a selector"))
        if item["name"] in {"assertVisible", "assertNotVisible"} and item["value"] in MATCH_ALL and not item["block"]:
            out.append(_finding(rel, line, "empty-assertion", f"{item['name']} without a selector or with a match-all pattern"))
        source = text.splitlines()[line - 1]
        if ALWAYS_TRUE.match(source):
            out.append(_finding(rel, line, "always-true", "assertTrue with a constant true value"))
        if TEXT_SELECTOR.match(source) and not gap:
            out.append(_finding(rel, line, "text-selector", "a text selector needs a '# qa-selector-gap:' line naming the "
                                                            "element without an id (selector order, decision 2026-12-01)"))
        for offset, block_line in enumerate(item["block"], 1):
            if TEXT_KEY.match(block_line) and not gap and item["name"] not in {"runFlow", "launchApp", "inputText"}:
                out.append(_finding(rel, line + offset, "text-selector", "a text selector needs a '# qa-selector-gap:' line"))
            if POINT.match(block_line) and not re.search(r"(?im)^#\s*qa-selector-gap:.*coordinat", text):
                out.append(_finding(rel, line + offset, "coordinates", "coordinates only with a '# qa-selector-gap:' line that "
                                                                         "names them (testability gap for the developers)"))
            if re.match(r"^\s+when\s*:", block_line):
                keys = [re.match(r"^\s+(\w+)\s*:", l).group(1) for l in item["block"][offset:offset + 4]
                        if re.match(r"^\s{4,}\w+\s*:", l)]
                if any(k != "platform" for k in keys[:1]):
                    out.append(_finding(rel, line + offset, "conditional", "runFlow with when: only for a platform branch "
                                                                           "(no conditional logic in tests)"))
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        if PAUSE.search(line):
            out.append(_finding(rel, number, "fixed-pause", "a fixed pause; wait with extendedWaitUntil or an assertion timeout"))
        if SECRET.search(line) or JWT.search(line):
            out.append(_finding(rel, number, "secret", "a secret in the flow; pass it as an environment variable from the wrapper"))
        if EMAIL.search(line):
            out.append(_finding(rel, number, "account-identifier", "an account identifier in the flow; pass it as an "
                                                                    "environment variable (rule 9)"))
    if items and not ends_with_check(path):
        out.append(_finding(rel, items[-1]["line"], "end-state", "the flow does not end with a check of the end state "
                                                                  "(assertion, extendedWaitUntil or scrollUntilVisible)"))
    if is_flow:
        status = header.get("automation", "full")
        if "case" not in header:
            out.append(_finding(rel, 1, "case-header", "a flow under flows/ declares its cases with '# qa-case: L-<hex>'"))
        if status == "full":
            from scripts.automation_index import parse_tags
            if not set(parse_tags(text)) & SUITE_TAGS:
                out.append(_finding(rel, 1, "suite", "a full flow belongs to at least one suite: tag suite-pr, suite-nightly, "
                                                      "suite-rc or regression (brief section 9)"))
            if "mutation" not in header and "mutation-none" not in header:
                out.append(_finding(rel, 1, "mutation-header", "no '# qa-mutation:' or '# qa-mutation-none:' line; gate 17 "
                                                                "needs one", "warning"))
        if not AAA.search(text):
            out.append(_finding(rel, 1, "aaa", "no Arrange, Act, Assert comments (gate 17 needs '# Assert' before the final "
                                               "assertions of a flow under flows/)", "warning"))
    return out


def _ruff() -> str | None:
    local = Path(sys.executable).parent / "ruff"
    return str(local) if local.is_file() else shutil.which("ruff")


def lint_python(path: Path, root: Path, runner=subprocess.run) -> list[dict]:
    rel = path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)
    text = path.read_text(encoding="utf-8")
    out: list[dict] = []
    ruff = _ruff()
    if ruff is None:
        out.append(_finding(rel, 1, "ruff", "Ruff is not installed in the harness venv (requirements-dev.txt)"))
    else:
        proc = runner([ruff, "check", "--output-format", "json", "--no-cache", str(path)], capture_output=True, text=True,
                      timeout=120)
        try:
            items = json.loads(proc.stdout or "[]")
        except ValueError:
            items = [{"code": "ruff", "message": (proc.stderr or proc.stdout or "ruff failed")[:300], "location": {"row": 1}}]
        out += [_finding(rel, (i.get("location") or {}).get("row", 1), f"ruff:{i.get('code')}", i.get("message", "")) for i in items]
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        return out + [_finding(rel, exc.lineno or 1, "syntax", str(exc.msg))]
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test"):
            asserts = [n for n in ast.walk(node) if isinstance(n, ast.Assert)
                       or (isinstance(n, ast.Call) and "raises" in ast.unparse(n.func))
                       or (isinstance(n, ast.Call) and ast.unparse(n.func).split(".")[-1].startswith(("expect", "assert")))]
            if not asserts:
                out.append(_finding(rel, node.lineno, "no-assertion", f"{node.name} has no assertion"))
        if isinstance(node, ast.Assert) and isinstance(node.test, ast.Constant) and node.test.value:
            out.append(_finding(rel, node.lineno, "always-true", "assert with a constant true value"))
    for number, line in enumerate(text.splitlines(), 1):
        if PAUSE.search(line):
            out.append(_finding(rel, number, "fixed-pause", "time.sleep in a test; poll the state with a timeout"))
        if (SECRET.search(line) and "environ" not in line and "getenv" not in line) or JWT.search(line):
            out.append(_finding(rel, number, "secret", "a secret in the test; the wrapper injects it as an environment variable"))
    return out


TS_ALWAYS_TRUE = re.compile(r"expect\(\s*(true|1|'[^']*'|\"[^\"]*\")\s*\)\s*\.\s*(toBeTruthy\(\)|toBe\(\s*(true|1)\s*\)|"
                            r"toEqual\(\s*(true|1)\s*\)|toBeDefined\(\))")
TS_EMPTY = re.compile(r"\.(toHaveText|toContainText|toHaveValue|toHaveURL|toHaveTitle|toMatch)\(\s*(''|\"\"|/\.\*/[a-z]*|/\^?\.\*\$?/[a-z]*)\s*[,)]")
TS_SKIP = re.compile(r"\btest\.(fixme|skip|only)\b|\bdescribe\.(skip|only|fixme)\b")
TS_PAUSE = re.compile(r"\bwaitForTimeout\s*\(|\bsetTimeout\s*\(|\bsleep\s*\(")
TS_COORDINATES = re.compile(r"\bmouse\.(click|move|down|up|dblclick|wheel)\s*\(|\bposition\s*:\s*\{\s*x\s*:")
TS_ACTION = re.compile(r"^\s*(page|locator|\w+)(\.\w+\([^)]*\))*\.(goto|click|fill|press|check|uncheck|selectOption|hover|"
                       r"dblclick|setInputFiles|dragTo|tap|focus|reload|goBack|goForward|type|pressSequentially)\(")
TS_FIXTURES = re.compile(r"""from\s+['"]\./fixtures['"]""")
TS_CASE = re.compile(r"^\s*//\s*qa-case:\s*L-[0-9a-f]{6,12}\b", re.M)
TS_CHARTER = re.compile(r"^\s*//\s*qa-charter:\s*CH-[0-9]+\b", re.M)  # a finding's run-only reproducing test
TS_MUTATION = re.compile(r"^\s*//\s*qa-mutation(-none)?:\s*\S", re.M)
TSC_LINE = re.compile(r"^(?P<file>[^\s(][^(]*)\((?P<line>\d+),\d+\):\s+error\s+(?P<code>TS\d+):\s+(?P<message>.+)$")


def _node_tool(root: Path, name: str) -> str | None:
    path = Path(root) / "node_modules/.bin" / name
    return str(path) if path.exists() else None


def lint_typescript(paths: list[Path], root: Path, runner=subprocess.run) -> list[dict]:
    """ESLint, tsc and own checks for Playwright tests (build step 7, decision 2026-12-05)."""
    root = Path(root).resolve()

    def rel(path: Path | str) -> str:
        path = Path(path).resolve()
        return path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)

    out: list[dict] = []
    specs = [p for p in paths if p.name.endswith(".spec.ts") and p.name != "seed.spec.ts"]
    eslint, tsc = _node_tool(root, "eslint"), _node_tool(root, "tsc")
    if eslint is None or tsc is None:
        out.append(_finding(rel(paths[0]), 1, "web-tools", "ESLint and tsc are not installed in the harness folder: "
                                                             "python3 qa.py web setup"))
    if eslint and specs:
        proc = runner([eslint, "--format", "json", "--no-warn-ignored", *map(str, specs)], capture_output=True, text=True,
                      timeout=180, cwd=str(root))
        try:
            reports = json.loads(proc.stdout or "[]")
        except ValueError:
            reports = [{"filePath": str(specs[0]), "messages": [{"ruleId": "eslint", "line": 1, "severity": 2,
                                                                 "message": (proc.stderr or "ESLint failed")[:300]}]}]
        for report in reports:
            for message in report.get("messages", []):
                out.append(_finding(rel(report["filePath"]), message.get("line") or 1, f"eslint:{message.get('ruleId')}",
                                    message.get("message", ""), "error" if message.get("severity") == 2 else "warning"))
    if tsc:
        config = read_json(root / "config/tsconfig.playwright.json")
        folders = sorted({p.parent for p in paths})
        files = sorted({str(p) for p in paths} | {str(f / "fixtures.ts") for f in folders if (f / "fixtures.ts").is_file()})
        scratch = root / ".cache/web"
        scratch.mkdir(parents=True, exist_ok=True)
        tsconfig = scratch / "tsconfig.lint.json"
        tsconfig.write_text(json.dumps({"compilerOptions": dict(config["compilerOptions"],
                                                                typeRoots=[str(root / "node_modules/@types")]),
                                        "files": files}))
        proc = runner([tsc, "-p", str(tsconfig), "--pretty", "false"], capture_output=True, text=True, timeout=300, cwd=str(root))
        for line in (proc.stdout or "").splitlines():
            match = TSC_LINE.match(line.strip())
            if match:
                path = Path(match["file"]) if Path(match["file"]).is_absolute() else (scratch / match["file"])
                out.append(_finding(rel(path), int(match["line"]), f"tsc:{match['code']}", match["message"]))
    for path in specs:
        text = path.read_text(encoding="utf-8")
        name = rel(path)
        charter = bool(TS_CHARTER.search(text))
        if not TS_CASE.search(text) and not charter:
            out.append(_finding(name, 1, "case-header", "a Playwright test names its case: // qa-case: L-<id> (rule 30)"))
        if not TS_FIXTURES.search(text):
            out.append(_finding(name, 1, "fixtures", "import test and expect from './fixtures' (navigation guard, evidence)"))
        if not TS_MUTATION.search(text) and not charter:
            out.append(_finding(name, 1, "mutation", "no // qa-mutation: url=<glob> or // qa-mutation-none: <reason> line "
                                                     "(required at gate 17)", "warning"))
        if "expect(" not in text:
            out.append(_finding(name, 1, "no-assertion", "the test asserts nothing"))
        for number, line in enumerate(text.splitlines(), 1):
            code = line.split("//", 1)[0] if not line.strip().startswith("//") else ""
            if TS_ALWAYS_TRUE.search(code):
                out.append(_finding(name, number, "always-true", "an assertion that cannot fail"))
            if TS_EMPTY.search(code):
                out.append(_finding(name, number, "empty-assertion", "an assertion that matches anything"))
            if TS_SKIP.search(code):
                out.append(_finding(name, number, "skipped-test", "fixme, skip and only are never accepted; a test the healer "
                                                                  "could not fix goes to log triage (rule 63)"))
            if TS_PAUSE.search(code):
                out.append(_finding(name, number, "fixed-pause", "a fixed pause; wait for the state with a web-first assertion"))
            if TS_COORDINATES.search(code):
                out.append(_finding(name, number, "coordinates", "coordinates instead of a locator"))
            if TS_ACTION.search(code) and "await" not in code.split("(")[0]:
                out.append(_finding(name, number, "missing-await", "a browser action without await"))
            if (SECRET.search(code) and "process.env" not in code) or JWT.search(code) or EMAIL.search(code):
                out.append(_finding(name, number, "secret", "a secret or account identifier in the test; the wrapper passes "
                                                            "the session (rule 9)"))
    return out


def targets(root: Path, paths: list[str] | None = None) -> list[Path]:
    root = Path(root)
    if paths:
        return [Path(p) if Path(p).is_absolute() else root / p for p in paths]
    found = []
    for folder, pattern in (("automation/maestro", "*.y*ml"), ("automation/api", "*.py"), ("automation/playwright", "*.ts")):
        if (root / folder).is_dir():
            found += sorted(p for p in (root / folder).rglob(pattern) if "__pycache__" not in p.parts)
    return found


def lint(root: Path = ROOT, paths: list[str] | None = None, syntax: bool = True, runner=subprocess.run) -> dict:
    root = Path(root).resolve()
    findings: list[dict] = []
    files = targets(root, paths)
    for path in files:
        if not path.is_file():
            findings.append(_finding(str(path), 1, "missing", "no such file"))
        elif path.suffix in {".yaml", ".yml"}:
            findings += lint_maestro(path.resolve(), root, syntax, runner)
        elif path.suffix == ".py":
            findings += lint_python(path.resolve(), root, runner)
    ts_files = [p.resolve() for p in files if p.is_file() and p.suffix == ".ts"]
    if ts_files:
        findings += lint_typescript(ts_files, root, runner)
    errors = [f for f in findings if f["severity"] == "error"]
    return {"files": len(files), "errors": errors, "warnings": [f for f in findings if f["severity"] == "warning"],
            "ok": not errors}


def render(report: dict) -> str:
    lines = [f"automation lint: {report['files']} files, {len(report['errors'])} errors, {len(report['warnings'])} warnings"]
    lines += [f"ERROR {f['file']}:{f['line']} {f['rule']}: {f['message']}" for f in report["errors"]]
    lines += [f"warning {f['file']}:{f['line']} {f['rule']}: {f['message']}" for f in report["warnings"]]
    return "\n".join(lines)


# --- gate 17 -----------------------------------------------------------------------------------------

def _flow_files(root: Path, entry: dict) -> list[str]:
    return [entry["path"]] + [p for p in entry.get("prefix") or [] if (Path(root) / p).is_file()]


def review_verdict(run_dir: Path, case_id: str) -> tuple[bool | None, str]:
    for path in sorted(Path(run_dir).glob("automation-review*.md"), reverse=True):
        text = path.read_text(encoding="utf-8")
        if case_id not in text:
            continue
        match = re.search(r"(?im)^\**verdict\**\s*:\s*\**\s*(approve|changes)", text)
        if match:
            return match.group(1).lower() == "approve", path.name
    return None, "no automation review names this case"


def gate(run_dir: Path, case_id: str, root: Path = ROOT, runner=subprocess.run, guard_diff: str | None = None) -> dict:
    from scripts import assertion_guard, automation_index
    run_dir, root = Path(run_dir).resolve(), Path(root).resolve()
    if _run_web_test(run_dir, case_id) is not None:
        return web_gate(run_dir, case_id, root, runner)
    entry = automation_index.lookup(root, case_id)
    if entry is None:
        raise HarnessError(f"{case_id} has no automation in automation/index.json: python3 qa.py automation index")
    checks = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    report = lint(root, _flow_files(root, entry), syntax=True, runner=runner)
    add("lint", report["ok"], "; ".join(f"{f['file']}:{f['line']} {f['rule']}" for f in report["errors"][:6]) or
        f"{report['files']} files clean")
    from scripts import maestro_run
    flow_file = root / entry["path"]
    marked = flow_file.is_file() and maestro_run.assert_section_start(flow_file.read_text(encoding="utf-8")) is not None
    add("assert section", marked, "the final assertions follow a '# Assert' comment" if marked else
        "mark the final assertions with a '# Assert' comment: the probe and the fixed-defect proof count only a failure there")
    for platform in entry["platforms"]:
        path = run_dir / "automation-validation" / f"{case_id}-{platform}.json"
        data = read_json(path) if path.is_file() else {}
        green = data.get("consecutive_green", 0)
        same = data.get("flow_sha") == entry.get("sha256")
        add(f"three green runs ({platform})", green >= 3 and same,
            "no validation record" if not data else f"{green} consecutive green" + ("" if same else "; the flow changed since"))
    mutation = entry.get("mutation") or {}
    for platform in entry["platforms"]:
        path = run_dir / "automation-probes" / f"{case_id}-{platform}.json"
        probe = read_json(path) if path.is_file() else {}
        if mutation.get("kind") == "none":
            add(f"mutation probe ({platform})", bool(mutation.get("reason")), f"no rule can break it: {mutation.get('reason')}")
            break
        add(f"mutation probe ({platform})", probe.get("verdict") == "killed_in_assertion" and probe.get("flow_sha") == entry.get("sha256"),
            f"{probe.get('verdict', 'not run')}: {probe.get('detail', '')}"[:300] if probe else
            "not run (python3 qa.py automation probe <run> --case <id> --platform <p>)" if mutation else
            "the flow has no '# qa-mutation:' or '# qa-mutation-none:' line")
    diff = guard_diff
    if diff is None:
        diff = subprocess.run(["git", "diff", "--unified=0", "HEAD", "--", "testcases", "automation", "requirements"],
                              cwd=root, capture_output=True, text=True).stdout
    mine = set(_flow_files(root, entry))
    items = [i for i in assertion_guard.findings(diff, lambda p: (root / p).read_text(encoding="utf-8") if (root / p).is_file() else "",
                                                  assertion_guard._case_basis(root)) if i["file"] in mine]
    approvals = read_json(run_dir / "automation-approvals.json") if (run_dir / "automation-approvals.json").is_file() else {}
    open_items = [i for i in items if i["verdict"] == "needs_decision" and case_id not in approvals]
    rejected = [i for i in items if i["verdict"] == "rejected"]
    add("assertion guard", not open_items and not rejected,
        "; ".join(f"{i['verdict']} {i['file']}" for i in open_items + rejected) or
        ("approved by " + approvals[case_id]["by"] if case_id in approvals else "no assertion change without a requirement change"))
    verdict, source = review_verdict(run_dir, case_id)
    add("reviewer verdict", verdict is True, source if verdict is None else f"{'approve' if verdict else 'changes'} in {source}")
    fixed = entry.get("fixed_defect")
    if not fixed:
        from scripts import automation_candidates
        fixed = next((c.get("fixed_defect") for c in automation_candidates.accepted(run_dir) if c["id"] == case_id), None)
    if fixed:
        path = run_dir / f"fixed-defect-{case_id}.json"
        proof = read_json(path) if path.is_file() else {}
        add("fixed defect fails before and passes after the fix (rule 57)", proof.get("verdict") in {"proven", "unbuildable"},
            f"{proof.get('verdict')}: {proof.get('detail', '')}"[:300] if proof else "not run (python3 qa.py automation defect-check)")
    result = {"schema_version": 1, "case": case_id, "flow": entry["path"], "flow_sha": entry.get("sha256"),
              "checked_at": iso(), "passed": all(c["ok"] for c in checks), "checks": checks}
    write_json_atomic(run_dir / f"automation-gate-{case_id}.json", result)
    return result


def _run_web_test(run_dir: Path, case_id: str) -> Path | None:
    folder = Path(run_dir) / "automation/playwright/tests"
    for path in sorted(folder.glob("**/*.spec.ts")) if folder.is_dir() else []:
        if re.search(rf"^\s*//\s*qa-case:\s*{re.escape(case_id)}\b", path.read_text(encoding="utf-8"), re.M):
            return path
    return None


MATCHER = re.compile(r"\.(?:not\.)?(to[A-Z]\w*)\(")
LITERAL = re.compile(r"'((?:[^'\\]|\\.)*)'|\"((?:[^\"\\]|\\.)*)\"|`([^`$]*)`|/((?:[^/\\\n]|\\.)+)/[dgimsuy]*|\b(\d+(?:\.\d+)?)\b")


def _arguments(line: str, start: int) -> str:
    """The text inside the parentheses that open at `start` (one line; a matcher's arguments)."""
    depth, quote = 0, None
    for index in range(start, len(line)):
        char = line[index]
        if quote:
            if char == quote and line[index - 1] != "\\":
                quote = None
        elif char in "'\"`":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return line[start + 1:index]
    return line[start + 1:]


def assertion_literals(text: str) -> list[tuple[int, str]]:
    """Expected values of a test: the literals in the arguments of its matchers (`toHaveText('Free')`, `toHaveURL(/cart/)`,
    `toHaveCount(2)`), with their line numbers. The locator inside `expect(...)` says where the check looks, not what it
    expects, so a healer may change it (rule 63 as refined on 2026-12-05); a timeout option is not an expected value."""
    found = []
    for number, line in enumerate(text.splitlines(), 1):
        code = line.split("//", 1)[0] if not line.strip().startswith("//") else ""
        for match in MATCHER.finditer(code):
            arguments = _arguments(code, match.end() - 1)
            arguments = re.sub(r"\{[^{}]*\btimeout\s*:[^{}]*\}", "", arguments)
            for literal in LITERAL.finditer(arguments):
                value = next(g for g in literal.groups() if g is not None)
                if value.strip():
                    found.append((number, value))
    return found


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\\(.)", r"\1", text)).strip().casefold()


def oracle_problems(text: str, oracle: str) -> list[str]:
    """Assertion values that come from nowhere in the case (rule 58): every word of a matcher's literal must appear in the
    case's expected result, data, steps or requirement texts (a number as a whole token); a regular expression counts by
    its plain words."""
    known = _norm(oracle)
    tokens = set(re.findall(r"[\w£$€%.,]+", known))
    problems = []
    for number, value in assertion_literals(text):
        words = re.findall(r"[^\W_]+(?:[.,][0-9]+)*|[£$€%]", _norm(re.sub(r"\\[sdwbSDWB]", " ", value)))
        missing = [w for w in words if (w not in tokens and not any(w in tok for tok in tokens)) if w.isdigit() or
                   len(w) > 2 or w in "£$€%"] if words else []
        numbers = [w for w in words if w.replace(".", "").replace(",", "").isdigit() and w not in tokens]
        if missing or numbers:
            problems.append(f"line {number}: {value!r} is not in the case's expected result, data or requirements")
    return problems


def _oracle_text(run_dir: Path, case_id: str, root: Path) -> str:
    from scripts import requirements_registry, state
    plan = state.load(run_dir, "plan.json", root)
    case = next((c for c in plan["cases"] if c["id"] == case_id), None)
    if case is None:
        raise HarnessError(f"{case_id} is not in the run's plan")
    parts = [case.get("expected", ""), case.get("data") or "", " ".join(case.get("steps") or []), case.get("title", "")]
    known = requirements_registry.all_requirements(root)
    basis = json.dumps(case.get("basis"))
    parts += [json.dumps(req, ensure_ascii=False) for rid, req in known.items() if rid in basis]
    return "\n".join(parts)


def web_gate(run_dir: Path, case_id: str, root: Path = ROOT, runner=subprocess.run) -> dict:
    """Gate 17 for a Playwright test the run wrote (build step 7)."""
    import hashlib
    run_dir, root = Path(run_dir).resolve(), Path(root).resolve()
    test = _run_web_test(run_dir, case_id)
    if test is None:
        raise HarnessError(f"{case_id} has no Playwright test in the run folder")
    text = test.read_text(encoding="utf-8")
    sha = hashlib.sha256(text.encode()).hexdigest()[:16]
    checks = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    report = lint(root, [str(test)], syntax=True, runner=runner)
    add("lint", report["ok"], "; ".join(f"{f['file']}:{f['line']} {f['rule']}" for f in report["errors"][:6]) or "clean")
    path = run_dir / "automation-validation" / f"{case_id}-web.json"
    data = read_json(path) if path.is_file() else {}
    add("three green runs (web)", data.get("consecutive_green", 0) >= 3 and data.get("test_sha") == sha,
        "no validation record (python3 qa.py web validate)" if not data else
        f"{data.get('consecutive_green', 0)} consecutive green" + ("" if data.get("test_sha") == sha else "; the test changed since"))
    probes = sorted((run_dir / "automation-probes").glob(f"{case_id}-web-*.json"))
    probe = read_json(probes[-1]) if probes else {}
    ok = (probe.get("verdict") == "killed_in_assertion" and probe.get("flow_sha") == sha) or \
         (probe.get("verdict") == "not_applicable" and bool(probe.get("reason")))
    add("mutation probe (web)", ok, f"{probe.get('verdict')}: {probe.get('reason') or probe.get('failure') or ''}"[:300]
        if probe else "not run (python3 qa.py web probe <run> --case <id>)")
    approvals = read_json(run_dir / "automation-approvals.json") if (run_dir / "automation-approvals.json").is_file() else {}
    oracle = oracle_problems(text, _oracle_text(run_dir, case_id, root))
    add("assertions from the case (rules 58 and 63)", not oracle or case_id in approvals,
        "; ".join(oracle[:4]) + (f" (approved by {approvals[case_id]['by']})" if case_id in approvals else "")
        if oracle else "every expected value comes from the case or its requirements")
    verdict, source = review_verdict(run_dir, case_id)
    add("reviewer verdict", verdict is True, source if verdict is None else f"{'approve' if verdict else 'changes'} in {source}")
    result = {"schema_version": 1, "case": case_id, "flow": f"<run>/{test.relative_to(run_dir).as_posix()}", "flow_sha": sha,
              "checked_at": iso(), "passed": all(c["ok"] for c in checks), "checks": checks}
    write_json_atomic(run_dir / f"automation-gate-{case_id}.json", result)
    return result


def approve_assertions(run_dir: Path, case_id: str, by: str) -> dict:
    """The tester's decision on assertion changes the guard flagged for a case (rule 63): recorded, then gate 17 passes
    that check."""
    path = Path(run_dir) / "automation-approvals.json"
    data = read_json(path) if path.is_file() else {}
    data[case_id] = {"by": by, "at": iso()}
    write_json_atomic(path, data)
    return data[case_id]


def render_gate(result: dict) -> str:
    lines = [f"gate 17 {result['case']} ({result['flow']}): {'PASS' if result['passed'] else 'FAIL'}"]
    lines += [f"  {'ok  ' if c['ok'] else 'FAIL'} {c['check']}: {c['detail']}" for c in result["checks"]]
    return "\n".join(lines)


def main(argv: list[str] | None = None, root: Path = ROOT, runner=subprocess.run) -> int:
    """`python3 scripts/automation_lint.py <file> ...`: the post-write hook's check of a flow or test the moment it is
    written, so a syntax error goes back to the author at once (brief section 16)."""
    paths = list(sys.argv[1:] if argv is None else argv)
    report = lint(root, paths, syntax=True, runner=runner)
    if report["errors"]:
        print(render(report))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
