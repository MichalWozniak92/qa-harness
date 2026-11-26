"""Render the business test plan: validate test-plan.json, fill the generator template, print an A4 PDF.

The Planner drafts test-plan.json in a discovery run; after the tester's review the harness moves it to
docs/test-plan/test-plan.json. This script copies templates/test_plan_generator_v7.html, replaces its
`const model = {...};` literal with the reviewed model and writes test-plan-vNN.html (the generator keeps
its working editor for manual fixes) and test-plan-vNN.pdf, printed by headless Chromium. The template's
own `@media print` rules hide the editor, so the PDF holds only the rendered document.

Sources and open assumptions sit next to the model (`sources`, `assumptions_flagged`, keyed by JSON
pointers into the model), so the model itself stays exactly what the generator reads (rules 19 and 27).

Usage:
  python3 scripts/render_test_plan.py validate --plan docs/test-plan/test-plan.json
  python3 scripts/render_test_plan.py render --plan docs/test-plan/test-plan.json --out docs/test-plan [--no-pdf]
  python3 scripts/render_test_plan.py diff --old docs/test-plan/test-plan.json --new <run>/test-plan.json
Exit codes: 0 done, 1 the plan is invalid (validate), 2 user error.
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.common import ROOT, HarnessError, read_json, write_text_atomic  # noqa: E402
from scripts.jsonschema_lite import validate as schema_validate  # noqa: E402

TEMPLATE = "templates/test_plan_generator_v7.html"
SCHEMA = "config/test-plan.schema.json"
PLAYWRIGHT_CACHE = Path.home() / "Library" / "Caches" / "ms-playwright"
CHROME_APP = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
PLAYWRIGHT_BINARIES = [  # newest revision first within each pattern; the headless shell is preferred
    "chromium_headless_shell-*/chrome-headless-shell-mac*/chrome-headless-shell",
    "chromium-*/chrome-mac*/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
    "chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium",
]
PRINT_TIMEOUT = 120
MIN_PDF_BYTES = 1024
PLACEHOLDER_DATE = re.compile(r"DD\.MM\.YYYY", re.I)
VERSION_FILE = re.compile(r"^test-plan-v(\d+)\.(?:html|pdf)$")
MODEL_START = re.compile(r"\bconst\s+model\s*=\s*(?=\{)")
IDENT = re.compile(r"[A-Za-z_$][\w$]*")
NUMBER = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?")
ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}

# Enabled flag -> (free texts, lists) of that section, in the order the preview numbers the sections.
# Every list item and every non-empty text of an enabled section needs a source (rule 27).
SECTIONS = {
    "objectivesEnabled": (("introText",), ("objectives",)),
    "scopeEnabled": (("scopeIntroText",), ("modules",)),
    "languagesEnabled": (("languagesIntro",), ("languages", "languageNotes")),
    "outScopeEnabled": (("outScopeIntro",), ("outScope",)),
    "providersEnabled": (("providersIntro", "providersNote"), ("providers",)),
    "testTypesEnabled": ((), ("testTypes",)),
    "accessibilityEnabled": (("accessibilityIntro",), ("accessibilityGroups",)),
    "criteriaEnabled": (("criteriaIntro",), ("entryCriteria", "exitCriteria")),
    "environmentEnabled": ((), ("devices",)),
    "milestonesEnabled": ((), ("milestones",)),
    "assumptionsEnabled": (("assumptionsIntro",), ("assumptions",)),
    "risksEnabled": ((), ("risks",)),
    "notesEnabled": (("notes",), ()),
}
# Single facts printed in the document (field -> flag that prints it, None = always): no source is a warning.
FACTS = {
    "release": None, "technology": "metaEnabled", "osVersions": "metaEnabled",
    "accessibilityTarget": "accessibilityEnabled", "environments": "environmentEnabled",
    "platforms": "environmentEnabled", "iosVersions": "environmentEnabled", "androidVersions": "environmentEnabled",
}


# ---------------------------------------------------------------- JSON pointers

def pointer(*parts) -> str:
    return "".join("/" + str(part).replace("~", "~0").replace("/", "~1") for part in parts)


def _ancestors(ptr: str) -> list[str]:
    parts = ptr.split("/")[1:]
    return ["/" + "/".join(parts[:end]) for end in range(len(parts), 0, -1)]


def _covered(ptr: str, keys) -> bool:
    """True when the pointer or one of its ancestors is listed (a list pointer covers its items)."""
    return any(candidate in keys for candidate in _ancestors(ptr))


_MISSING = object()


def resolve(model, ptr: str):
    """The value at a JSON pointer, or _MISSING."""
    node = model
    for raw in ptr.split("/")[1:]:
        part = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and re.fullmatch(r"0|[1-9]\d*", part) and int(part) < len(node):
            node = node[int(part)]
        else:
            return _MISSING
    return node


def _sort_key(ptr: str):
    return [(0, int(part), "") if part.isdigit() else (1, 0, part) for part in ptr.split("/")]


def _short(value, limit: int = 100) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= limit else text[: limit - 3] + "..."


# ---------------------------------------------------------------- validation

def _missing_sources(model: dict, sources: dict) -> list[str]:
    missing = []
    for flag, (texts, lists) in SECTIONS.items():
        if not model[flag]:
            continue
        for name in texts:
            if model[name].strip() and not _covered(pointer(name), sources):
                missing.append(pointer(name))
        for name in lists:
            for index, item in enumerate(model[name]):
                here = pointer(name, index)
                if _covered(here, sources):
                    continue
                if name == "accessibilityGroups" and item["items"]:
                    # A group is sourced through itself or through every one of its bullets.
                    bullets = [pointer(name, index, "items", i) for i in range(len(item["items"]))]
                    missing += [b for b in bullets if not _covered(b, sources)]
                else:
                    missing.append(here)
    return missing


def validate_plan(doc, root: Path = ROOT) -> list[str]:
    """Schema errors, then the rules a schema cannot express. Empty list means the plan can be rendered."""
    errors = schema_validate(doc, read_json(Path(root) / SCHEMA))
    if errors:
        return errors  # the rules below rely on the schema's structure
    model, sources, flagged = doc["model"], doc["sources"], doc["assumptions_flagged"]
    for ptr in sources:
        if resolve(model, ptr) is _MISSING:
            errors.append(f"sources: {ptr} points to nothing in the model; keep sources in step with the model")
    for ptr in flagged:
        if resolve(model, ptr) is _MISSING:
            errors.append(f"assumptions_flagged: {ptr} points to nothing in the model")
    errors += [f"{ptr}: no source; content of an enabled section needs a source in the project (rule 27)"
               for ptr in _missing_sources(model, sources)]
    for index, milestone in enumerate(model["milestones"]):
        here = pointer("milestones", index, "date")
        if PLACEHOLDER_DATE.search(milestone["date"]) and not _covered(here, flagged):
            errors.append(f"{here}: the date is a DD.MM.YYYY placeholder; add {here} to assumptions_flagged (rule 19)")
    if model["accessibilityEnabled"] and not model["accessibilityTarget"].strip():
        errors.append("/accessibilityTarget: empty while accessibilityEnabled is true")
    return errors


def plan_warnings(doc: dict) -> list[str]:
    """Things the tester should see before sharing the plan; they do not block rendering."""
    model, sources = doc["model"], doc["sources"]
    warnings = [f"open assumption at {ptr}: {_short(resolve(model, ptr), 60)}"
                for ptr in sorted(doc["assumptions_flagged"], key=_sort_key)]
    for name, flag in FACTS.items():
        if (flag is None or model[flag]) and model[name].strip() and not _covered(pointer(name), sources):
            warnings.append(f"{pointer(name)}: no source for this fact")
    return warnings


# ---------------------------------------------------------------- the model literal

def _skip_comment(text: str, index: int) -> int | None:
    if text.startswith("//", index):
        end = text.find("\n", index)
        return len(text) if end < 0 else end
    if text.startswith("/*", index):
        end = text.find("*/", index + 2)
        if end < 0:
            raise HarnessError("unterminated comment in the model literal")
        return end + 2
    return None


def _skip_blank(text: str, index: int) -> int:
    while index < len(text):
        if text[index].isspace():
            index += 1
            continue
        after = _skip_comment(text, index) if text[index] == "/" else None
        if after is None:
            return index
        index = after
    return index


def _skip_string(text: str, index: int) -> int:
    quote, index = text[index], index + 1
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == quote:
            return index + 1
        if char == "\n" and quote != "`":
            break
        index += 1
    raise HarnessError("unterminated string in the model literal")


def find_model_literal(html: str) -> tuple[int, int]:
    """Start and end of the `{...}` after the first `const model =`, matching braces outside strings."""
    match = MODEL_START.search(html)
    if not match:
        raise HarnessError("the template has no `const model = {` literal")
    start = index = match.end()
    depth = 0
    while index < len(html):
        char = html[index]
        if char in "\"'`":
            index = _skip_string(html, index)
            continue
        if char == "/":
            after = _skip_comment(html, index)
            if after is not None:
                index = after
                continue
        if char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
            if depth == 0:
                return start, index + 1
        index += 1
    raise HarnessError("the `const model` literal is not closed")


def _hex(text: str) -> int:
    if not re.fullmatch(r"[0-9A-Fa-f]{1,6}", text):
        raise HarnessError(f"invalid escape \\u or \\x with {text!r} in the model literal")
    return int(text, 16)


def _read_js_string(text: str, index: int) -> tuple[str, int]:
    quote = text[index]
    if quote == "`":
        raise HarnessError("template literals are not supported in the model literal")
    index += 1
    out = []
    while True:
        if index >= len(text) or text[index] == "\n":
            raise HarnessError("unterminated string in the model literal")
        char = text[index]
        if char == quote:
            break
        if char != "\\":
            out.append(char)
            index += 1
            continue
        escape = text[index + 1: index + 2]
        if escape == "u" and text[index + 2: index + 3] == "{":
            end = text.find("}", index + 3)
            out.append(chr(_hex(text[index + 3: end] if end > 0 else "")))
            index = end + 1
        elif escape == "u":
            out.append(chr(_hex(text[index + 2: index + 6].ljust(4, "?"))))
            index += 6
        elif escape == "x":
            out.append(chr(_hex(text[index + 2: index + 4].ljust(2, "?"))))
            index += 4
        elif escape in ("\n", " ", " "):  # line continuation
            index += 2
        elif escape == "":
            raise HarnessError("unterminated string in the model literal")
        else:
            out.append(ESCAPES.get(escape, escape))
            index += 2
    value = "".join(out).encode("utf-16", "surrogatepass").decode("utf-16")  # joins 😀 pairs
    return value, index + 1


def js_literal_to_json(text: str) -> str:
    """Convert a JavaScript object literal made of data (bare keys, either quote, trailing commas,
    comments, true/false/null, numbers) to JSON text. Anything else (expressions, template literals,
    undefined) is rejected rather than guessed."""
    out, index = [], 0
    while index < len(text):
        char = text[index]
        if char in "\"'`":
            value, index = _read_js_string(text, index)
            out.append(json.dumps(value, ensure_ascii=False))
        elif char == "/" and (after := _skip_comment(text, index)) is not None:
            index = after
        elif char == ",":
            following = _skip_blank(text, index + 1)
            if following >= len(text) or text[following] not in "}]":
                out.append(",")
            index += 1
        elif match := IDENT.match(text, index):
            word, index = match.group(), match.end()
            if word in ("true", "false", "null"):
                out.append(word)
            elif text[_skip_blank(text, index): _skip_blank(text, index) + 1] == ":":
                out.append(json.dumps(word))
            else:
                raise HarnessError(f"unsupported JavaScript value {word!r} in the model literal")
        elif match := NUMBER.match(text, index):
            out.append(match.group())
            index = match.end()
        elif char in "{}[]:" or char.isspace():
            out.append(char)
            index += 1
        else:
            raise HarnessError(f"unexpected character {char!r} in the model literal")
    return "".join(out)


def extract_model(html: str) -> dict:
    """The model of a rendered plan (JSON) or of the original template (a JavaScript literal)."""
    start, end = find_model_literal(html)
    literal = html[start:end]
    try:
        return json.loads(literal)
    except json.JSONDecodeError:
        pass
    try:
        return json.loads(js_literal_to_json(literal))
    except json.JSONDecodeError as exc:
        raise HarnessError(f"cannot read the model literal: {exc.msg} at line {exc.lineno}") from None


def model_to_script(model: dict) -> str:
    """JSON that is safe inside <script>: `</` cannot close the element and `<!--` cannot start an
    escaped section. Both replacements are valid JSON string escapes, so the text stays JSON."""
    text = json.dumps(model, indent=2, ensure_ascii=False)
    return text.replace("</", "<\\/").replace("<!--", "\\u003c!--")


def inject_model(template_html: str, model: dict) -> str:
    start, end = find_model_literal(template_html)
    return template_html[:start] + model_to_script(model) + template_html[end:]


# ---------------------------------------------------------------- output

def next_version(out_dir: Path) -> int:
    """1 + the highest NN of test-plan-vNN.html (or .pdf, so a lone PDF is never overwritten)."""
    out_dir = Path(out_dir)
    if not out_dir.is_dir():
        return 1
    found = [int(m.group(1)) for path in out_dir.iterdir() if (m := VERSION_FILE.match(path.name))]
    return max(found, default=0) + 1


def _executable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def _revision(path: Path, cache: Path) -> int:
    folder = path.relative_to(cache).parts[0]
    tail = folder.rsplit("-", 1)[-1]
    return int(tail) if tail.isdigit() else -1


def find_chromium() -> Path | None:
    """QA_CHROMIUM, then a Playwright browser (headless shell first, newest revision), then Google Chrome."""
    explicit = os.environ.get("QA_CHROMIUM")
    if explicit:
        path = Path(explicit).expanduser()
        if not _executable(path):
            raise HarnessError(f"QA_CHROMIUM={explicit} is not an executable file")
        return path
    cache = Path(PLAYWRIGHT_CACHE)
    if cache.is_dir():
        for pattern in PLAYWRIGHT_BINARIES:
            found = sorted((p for p in cache.glob(pattern) if _executable(p)), key=lambda p: _revision(p, cache), reverse=True)
            if found:
                return found[0]
    return Path(CHROME_APP) if _executable(Path(CHROME_APP)) else None


def print_pdf(html_path: Path, pdf_path: Path, chromium: Path, runner=subprocess.run) -> Path:
    """Print the HTML to an A4 PDF with headless Chromium. The page size and the hidden editor come from
    the template's @media print rules; the virtual time budget lets the preview script finish first."""
    html_path, pdf_path = Path(html_path).resolve(), Path(pdf_path).resolve()
    if pdf_path.exists():
        pdf_path.unlink()  # a stale file must never pass the check below
    with tempfile.TemporaryDirectory(prefix="qa-chromium-", ignore_cleanup_errors=True) as profile:
        command = [
            str(chromium), "--headless", "--disable-gpu", "--no-pdf-header-footer", f"--print-to-pdf={pdf_path}",
            "--virtual-time-budget=10000", f"--user-data-dir={profile}", "--no-first-run", "--disable-extensions",
            html_path.as_uri(),
        ]
        try:
            proc = runner(command, capture_output=True, text=True, timeout=PRINT_TIMEOUT, check=False)
        except subprocess.TimeoutExpired:
            raise HarnessError(f"Chromium did not print {html_path.name} within {PRINT_TIMEOUT} s") from None
        except OSError as exc:
            raise HarnessError(f"cannot start Chromium at {chromium}: {exc.strerror or exc}") from None
    head = pdf_path.read_bytes()[:4] if pdf_path.is_file() else b""
    if head != b"%PDF" or pdf_path.stat().st_size <= MIN_PDF_BYTES:
        detail = " ".join((getattr(proc, "stderr", "") or "").strip().splitlines()[-3:])[:300]
        if pdf_path.exists():
            pdf_path.unlink()
        raise HarnessError(f"Chromium did not produce a valid PDF (exit {getattr(proc, 'returncode', '?')}). {detail}".strip())
    os.chmod(pdf_path, 0o644)
    return pdf_path


def _load(path) -> dict:
    path = Path(path)
    if not path.is_file():
        raise HarnessError(f"{path}: no such file")
    return read_json(path)


def render(plan_path: Path, out_dir: Path, root: Path = ROOT, pdf: bool = True, runner=subprocess.run) -> dict:
    """Validate the plan (refuse on errors) and write test-plan-vNN.html and, if pdf, test-plan-vNN.pdf."""
    root = Path(root)
    doc = _load(plan_path)
    errors = validate_plan(doc, root)
    if errors:
        more = f"\n... and {len(errors) - 20} more" if len(errors) > 20 else ""
        raise HarnessError(f"{plan_path} is not valid, nothing rendered:\n" + "\n".join(errors[:20]) + more)
    template = root / TEMPLATE
    if not template.is_file():
        raise HarnessError(f"template {TEMPLATE} is missing")
    chromium = find_chromium() if pdf else None
    if pdf and chromium is None:
        raise HarnessError("no Chromium found: set QA_CHROMIUM, run `npx playwright install chromium` or use --no-pdf")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    version = next_version(out_dir)
    html_path = out_dir / f"test-plan-v{version:02d}.html"
    write_text_atomic(html_path, inject_model(template.read_text(encoding="utf-8"), doc["model"]), mode=0o644)
    pdf_path = None
    if pdf:
        pdf_path = out_dir / f"test-plan-v{version:02d}.pdf"
        try:
            print_pdf(html_path, pdf_path, chromium, runner)
        except HarnessError:
            html_path.unlink()  # a version is the HTML and its PDF together
            raise
    return {"version": version, "html": str(html_path), "pdf": str(pdf_path) if pdf_path else None,
            "warnings": plan_warnings(doc)}


# ---------------------------------------------------------------- diff

SIMILAR = 0.5


def _text(value) -> str:
    if isinstance(value, dict):
        return " ".join(_text(item) for item in value.values())
    if isinstance(value, list):
        return " ".join(_text(item) for item in value)
    return str(value)


def _similar_pairs(old: list, new: list) -> list[tuple[int, int]]:
    """Pairs (old index, new index) of similar items, in order, with the highest total similarity:
    an edited risk shows as changed fields, an unrelated replacement as removed plus added."""
    texts_old, texts_new = [_text(item) for item in old], [_text(item) for item in new]
    similar = {}
    for i, a in enumerate(texts_old):
        for j, b in enumerate(texts_new):
            matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
            if matcher.quick_ratio() >= SIMILAR and (ratio := matcher.ratio()) >= SIMILAR:
                similar[i, j] = ratio
    score = [[0.0] * (len(new) + 1) for _ in range(len(old) + 1)]
    for i in range(1, len(old) + 1):
        for j in range(1, len(new) + 1):
            score[i][j] = max(score[i - 1][j], score[i][j - 1], score[i - 1][j - 1] + similar.get((i - 1, j - 1), -1.0))
    pairs, i, j = [], len(old), len(new)
    while i and j:
        if (i - 1, j - 1) in similar and score[i][j] == score[i - 1][j - 1] + similar[i - 1, j - 1]:
            pairs.append((i - 1, j - 1))
            i, j = i - 1, j - 1
        elif score[i][j] == score[i - 1][j]:
            i -= 1
        else:
            j -= 1
    return pairs[::-1]


def _diff_lists(old: list, new: list, path: str, out: list[str]) -> None:
    keys_old = [json.dumps(item, sort_keys=True, ensure_ascii=False) for item in old]
    keys_new = [json.dumps(item, sort_keys=True, ensure_ascii=False) for item in new]
    matcher = difflib.SequenceMatcher(None, keys_old, keys_new, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        pairs = _similar_pairs(old[i1:i2], new[j1:j2]) if tag == "replace" else []
        next_old, next_new = i1, j1
        for a, b in pairs + [(i2 - i1, j2 - j1)]:  # the sentinel flushes the rest of the block
            out += [f"removed {path}/{k}: {_short(old[k])}" for k in range(next_old, i1 + a)]
            out += [f"added {path}/{k}: {_short(new[k])}" for k in range(next_new, j1 + b)]
            if i1 + a < i2:
                _diff_values(old[i1 + a], new[j1 + b], f"{path}/{j1 + b}", out)
            next_old, next_new = i1 + a + 1, j1 + b + 1


def _diff_values(old, new, path: str, out: list[str]) -> None:
    if isinstance(old, dict) and isinstance(new, dict):
        for key in list(old) + [k for k in new if k not in old]:
            here = path + pointer(key)
            if key not in new:
                out.append(f"removed {here}: {_short(old[key])}")
            elif key not in old:
                out.append(f"added {here}: {_short(new[key])}")
            else:
                _diff_values(old[key], new[key], here, out)
    elif isinstance(old, list) and isinstance(new, list):
        _diff_lists(old, new, path, out)
    elif type(old) is not type(new) or old != new:
        out.append(f"changed {path or '/'}: {_short(old)} -> {_short(new)}")


def diff(prev_json_path: Path, new_json_path: Path) -> list[str]:
    """Human-readable changes between two plan documents, by JSON pointer into the model, then the
    changes of sources and flagged assumptions. Removed items carry their old index, others the new one."""
    old, new = _load(prev_json_path), _load(new_json_path)

    def part(doc, key, default):
        return doc.get(key, default) if isinstance(doc, dict) and "model" in doc else default

    lines: list[str] = []
    _diff_values(part(old, "model", old), part(new, "model", new), "", lines)
    old_sources, new_sources = part(old, "sources", {}), part(new, "sources", {})
    for ptr in sorted(set(old_sources) | set(new_sources), key=_sort_key):
        if ptr not in new_sources:
            lines.append(f"source removed {ptr}: {_short(old_sources[ptr])}")
        elif ptr not in old_sources:
            lines.append(f"source added {ptr}: {_short(new_sources[ptr])}")
        elif old_sources[ptr] != new_sources[ptr]:
            lines.append(f"source changed {ptr}: {_short(old_sources[ptr])} -> {_short(new_sources[ptr])}")
    old_flags, new_flags = set(part(old, "assumptions_flagged", [])), set(part(new, "assumptions_flagged", []))
    lines += [f"assumption resolved {ptr}" for ptr in sorted(old_flags - new_flags, key=_sort_key)]
    lines += [f"assumption flagged {ptr}" for ptr in sorted(new_flags - old_flags, key=_sort_key)]
    return lines


# ---------------------------------------------------------------- CLI

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    render_cmd = commands.add_parser("render", help="Validate, then write test-plan-vNN.html and .pdf")
    render_cmd.add_argument("--plan", required=True, help="test-plan.json")
    render_cmd.add_argument("--out", required=True, help="Output folder, usually docs/test-plan")
    render_cmd.add_argument("--no-pdf", action="store_true", help="Write the HTML only")
    validate_cmd = commands.add_parser("validate", help="Check the schema and the source and assumption rules")
    validate_cmd.add_argument("--plan", required=True)
    diff_cmd = commands.add_parser("diff", help="Changes between two plan documents")
    diff_cmd.add_argument("--old", required=True)
    diff_cmd.add_argument("--new", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "render":
            result = render(Path(args.plan), Path(args.out), pdf=not args.no_pdf)
            print(f"Test plan v{result['version']:02d}: {result['html']}")
            if result["pdf"]:
                print(f"PDF: {result['pdf']}")
            for warning in result["warnings"]:
                print(f"Warning: {warning}")
            return 0
        if args.command == "validate":
            errors = validate_plan(_load(args.plan))
            for error in errors:
                print(error)
            print(f"{len(errors)} error(s)." if errors else "Test plan is valid.")
            return 1 if errors else 0
        lines = diff(Path(args.old), Path(args.new))
        print("\n".join(lines) if lines else "No differences.")
        return 0
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
