"""Grep first, then the model (role Log triage, rules 23 and 51): error signatures from log files, no model.

Scans app logs, logcat, iOS device logs, crash reports, CI logs and Flutter output with a fixed pattern
catalogue, normalises each matching line into a signature (timestamps, IDs, addresses and numbers removed;
HTTP status codes kept), deduplicates, and keeps for each signature the count and its first occurrence with
the line number and context lines. Text is redacted with scripts/sanitize.py before it leaves the script.
Only this summary reaches the model; whole logs never do. Paths under `source/raw/` or `.local/` are refused.

Output (JSON): {"files": [{"path", "lines", "matched_lines"}], "signatures": [{"signature", "pattern", "count",
"first": {"file", "line", "text", "context": [{"line", "text"}]}}], "total_signatures", "truncated"}.
Signatures are ordered by pattern severity (catalogue order), then count, then first occurrence; at most --max.

Usage: python3 scripts/log_grep.py --file logs/app.log [--file ...] [--run <run dir>] [--max 40] [--context 2]
       [--json] [--out <run>/logs/grep.json]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import deque
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import sanitize  # noqa: E402
from scripts.common import HarnessError, dumps, write_text_atomic  # noqa: E402

DEFAULT_MAX = 40
DEFAULT_CONTEXT = 2
MAX_LINE = 4000
MAX_TEXT = 500
MAX_SIGNATURE = 300
REASON = (r"(?:Bad Request|Unauthorized|Forbidden|Not Found|Method Not Allowed|Conflict|Gone|Unprocessable Entity|"
          r"Too Many Requests|Internal Server Error|Bad Gateway|Service Unavailable|Gateway Timeout)")
# Most specific first: a line is counted under the first pattern that matches.
CATALOGUE = [
    ("android_crash", re.compile(r"FATAL EXCEPTION|E/AndroidRuntime|\bE AndroidRuntime\b|AndroidRuntime:\s+FATAL")),
    ("anr", re.compile(r"\bANR in\b|Application Not Responding|Input dispatching timed out")),
    ("ios_crash", re.compile(r"Terminating app due to uncaught exception|\bEXC_(?:BAD_ACCESS|CRASH|BREAKPOINT|BAD_INSTRUCTION)\b|"
                             r"\bSIG(?:ABRT|SEGV|BUS|ILL|TRAP)\b|\bFatal error:")),
    ("dart_unhandled", re.compile(r"Unhandled Exception:|\[ERROR:flutter/")),
    ("flutter_error", re.compile(r"EXCEPTION CAUGHT BY|Another exception was thrown")),
    ("assertion", re.compile(r"Failed assertion|AssertionError|[Aa]ssertion failed|\bassert(?:ion)? failure\b")),
    ("build_failure", re.compile(r"xcodebuild: error|\*\* BUILD FAILED \*\*|\bBUILD FAILED\b|^FAILURE:|"
                                 r"Execution failed for task|##\[error\]")),
    ("http_error", re.compile(rf"\bHTTP/\d(?:\.\d)?\"?\s+[45]\d{{2}}\b|\bHTTP\s+[45]\d{{2}}\b|"
                              rf"\b(?:status|statusCode|status_code|status code|code)[\"']?\s*[:=]\s*[\"']?[45]\d{{2}}\b|"
                              rf"\b[45]\d{{2}}\s+{REASON}\b|\b(?:GET|POST|PUT|PATCH|DELETE)\s+\S+\s+[45]\d{{2}}\b", re.I)),
    ("network", re.compile(r"SocketException|ECONNREFUSED|ECONNRESET|Connection refused|Connection reset|Network is unreachable|"
                           r"UnknownHostException|NSURLErrorDomain|Failed host lookup")),
    ("timeout", re.compile(r"TimeoutException|ETIMEDOUT|(?i:\btimed out\b|\btime-?out\b)")),
    ("fatal", re.compile(r"\bFATAL\b|\bfatal\b|(?:^|\s)F/[\w.$-]+|\bpanic\b|(?i:\bcrash(?:ed)?\b)")),
    ("exception", re.compile(r"\b\w*Exception\b|\bException:")),
    ("error", re.compile(r"\bERROR\b|\bError:|\berror:|(?:^|\s)E/[\w.$-]+|\s[EF]\s+[\w.$-]+\s*:|\[error\]")),
]
RANK = {name: index for index, (name, _) in enumerate(CATALOGUE)}
TIMESTAMP = re.compile(
    r"^\s*\[?(?:\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?|"
    r"\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}(?:\.\d+)?|"
    r"[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2}(?:\.\d+)?|"
    r"\d{2}:\d{2}:\d{2}(?:[.,]\d+)?)\]?\s*")
UUID = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
HEX = re.compile(r"\b0x[0-9a-fA-F]+\b|\b(?=[0-9a-fA-F]*\d)(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{8,}\b")
NUMBER = re.compile(r"\d+")
STATUS_BEFORE = re.compile(r"(?:HTTP(?:/\d(?:\.\d)?)?\"?|status(?:Code|_code| code)?[\"']?\s*[:=]?|code[\"']?\s*[:=]|"
                           r"(?:GET|POST|PUT|PATCH|DELETE)\s+\S+)\s*[\"']?$", re.I)
STATUS_AFTER = re.compile(rf"\s+{REASON}\b", re.I)
DENIED = re.compile(r"(^|/)(source/raw|\.local)(/|$)")


def _keep_status(text: str, match: re.Match) -> bool:
    value = match.group(0)
    if len(value) != 3 or value[0] not in "45":
        return False
    return bool(STATUS_BEFORE.search(text[:match.start()][-40:]) or STATUS_AFTER.match(text, match.end()))


def normalise(text: str) -> str:
    """A signature: the line without its timestamp, IDs, addresses and numbers; HTTP 4xx/5xx codes stay."""
    text = TIMESTAMP.sub("", text, count=1)
    text = UUID.sub("<uuid>", text)
    text = HEX.sub("<hex>", text)
    text = NUMBER.sub(lambda m: m.group(0) if _keep_status(text, m) else "<n>", text)
    return re.sub(r"\s+", " ", text).strip()[:MAX_SIGNATURE]


def classify(text: str) -> str | None:
    for name, pattern in CATALOGUE:
        if pattern.search(text):
            return name
    return None


def _clip(text: str, limit: int = MAX_TEXT) -> str:
    return text if len(text) <= limit else text[:limit] + "..."


def _display(path: Path, run_dir: Path | None) -> str:
    if run_dir is not None:
        try:
            return path.resolve().relative_to(run_dir.resolve()).as_posix()
        except ValueError:
            pass
    return path.as_posix()


def _check_path(path: Path) -> None:
    if DENIED.search(Path(path).as_posix()) or DENIED.search(Path(path).resolve().as_posix()):
        raise HarnessError(f"{path}: raw tracker data and .local/ are never read by roles (rule 51)")
    if not Path(path).is_file():
        raise HarnessError(f"{path}: file not found")


def scan(paths: list[Path], run_dir: Path | None = None, max_signatures: int = DEFAULT_MAX,
         context: int = DEFAULT_CONTEXT, rules: dict | None = None) -> dict:
    if max_signatures < 1 or context < 0:
        raise HarnessError("--max must be at least 1 and --context at least 0")
    for path in paths:
        _check_path(path)
    rules = rules or {}
    clean = lambda text: _clip(sanitize.sanitize(text[:MAX_LINE], rules))  # noqa: E731
    found: dict[tuple[str, str], dict] = {}
    files = []
    order = 0
    for path in paths:
        shown = _display(Path(path), run_dir)
        before: deque = deque(maxlen=context)
        waiting: list[tuple[dict, int]] = []
        lines = matched = 0
        with open(path, encoding="utf-8", errors="replace") as handle:
            for number, raw in enumerate(handle, 1):
                line = raw.rstrip("\n")
                lines = number
                still = []
                for entry, left in waiting:
                    entry["first"]["context"].append({"line": number, "text": clean(line)})
                    if left > 1:
                        still.append((entry, left - 1))
                waiting = still
                pattern = classify(line[:MAX_LINE])
                if pattern:
                    matched += 1
                    text = clean(line)
                    key = (pattern, normalise(text))
                    if key in found:
                        found[key]["count"] += 1
                    else:
                        entry = {"signature": key[1], "pattern": pattern, "count": 1, "order": order,
                                 "first": {"file": shown, "line": number, "text": text,
                                           "context": [{"line": n, "text": clean(t)} for n, t in before]}}
                        order += 1
                        found[key] = entry
                        if context:
                            waiting.append((entry, context))
                before.append((number, line))
        files.append({"path": shown, "lines": lines, "matched_lines": matched})
    ranked = sorted(found.values(), key=lambda e: (RANK[e["pattern"]], -e["count"], e["order"]))
    signatures = [{k: v for k, v in e.items() if k != "order"} for e in ranked[:max_signatures]]
    return {"files": files, "signatures": signatures, "total_signatures": len(ranked), "truncated": len(ranked) > max_signatures}


def render_text(result: dict) -> str:
    lines = [f"{f['path']}: {f['lines']} lines, {f['matched_lines']} matching" for f in result["files"]]
    lines += [f"{s['count']:>5}  {s['pattern']:<14} {s['first']['file']}:{s['first']['line']}  {s['signature']}"
              for s in result["signatures"]]
    if result["truncated"]:
        lines.append(f"... {result['total_signatures'] - len(result['signatures'])} more signatures (raise --max)")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--file", action="append", required=True, type=Path, help="Log file (repeatable)")
    parser.add_argument("--run", type=Path, help="Run folder: paths are reported relative to it (logs/app.log:120)")
    parser.add_argument("--max", type=int, default=DEFAULT_MAX, help=f"Signatures to keep (default {DEFAULT_MAX})")
    parser.add_argument("--context", type=int, default=DEFAULT_CONTEXT, help="Lines before and after the first match")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--out", type=Path, help="Write the JSON result to this file instead of printing it")
    args = parser.parse_args(argv)
    try:
        result = scan(args.file, args.run, args.max, args.context)
        if args.out:
            write_text_atomic(args.out, dumps(result))
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    if args.out:
        print(f"{len(result['signatures'])} of {result['total_signatures']} signatures -> {args.out}")
    elif args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(render_text(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
