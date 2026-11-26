"""Passive checks of localization files (brief section 10; discovery and static mode).

Without a model, the harness reads the localization files of the application repository and reports
missing translation keys, empty values, placeholder mismatches between languages, extra keys and values
left identical to the base language. Findings are hypotheses for the tester to confirm. Findings the
tester rejected (`docs/rejected-findings.jsonl`, matched by `fingerprint`) are suppressed. Traffic and
log checks come in a later build step.

Formats: Flutter ARB, iOS `<lang>.lproj/*.strings` and `*.xcstrings`, Android `res/values*/strings.xml`
and generic JSON i18n files under i18n/, locales/, l10n/ or lang/ (nested keys flattened with dots).

Usage: python3 scripts/passive_checks.py localization --repo PATH [--config config/passive-checks.json]
       [--rejected docs/rejected-findings.jsonl] [--out passive-findings.md] [--json]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as ET

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.common import HarnessError, read_json, sha256_text, write_text_atomic  # noqa: E402

DEFAULT_GLOBS = ["**/*.arb", "**/*.lproj/*.strings", "**/*.xcstrings", "**/res/values*/strings.xml",
                 "**/i18n/**/*.json", "**/locales/**/*.json", "**/l10n/**/*.json", "**/lang/**/*.json", "**/*.i18n.json"]
SKIP_DIRS = frozenset({"build", "node_modules", "Pods"})
SEVERITY = {"missing_key": "high", "placeholder_mismatch": "high", "empty_value": "medium", "extra_key": "info",
            "identical_to_base": "info"}
SEVERITY_ORDER = {"high": 0, "medium": 1, "info": 2}
ISO_639_1 = frozenset((
    "aa ab ae af ak am an ar as av ay az ba be bg bh bi bm bn bo br bs ca ce ch co cr cs cu cv cy da de dv dz ee el "
    "en eo es et eu fa ff fi fj fo fr fy ga gd gl gn gu gv ha he hi ho hr ht hu hy hz ia id ie ig ii ik in io is it "
    "iu iw ja ji jv ka kg ki kj kk kl km kn ko kr ks ku kv kw ky la lb lg li ln lo lt lu lv mg mh mi mk ml mn mr ms "
    "mt my na nb nd ne ng nl nn no nr nv ny oc oj om or os pa pi pl ps pt qu rm rn ro ru rw sa sc sd se sg si sk sl "
    "sm sn so sq sr ss st su sv sw ta te tg th ti tk tl tn to tr ts tt tw ty ug uk ur uz ve vi vo wa wo xh yi yo za "
    "zh zu fil haw yue ckb ast gsw kab kok mai sat chr ceb nds sah").split())
LANGUAGE = re.compile(r"^([a-z]{2,3})(?:[-_](?:[A-Za-z]{2}|[A-Za-z]{4}|\d{3}))*$")
PRINTF = re.compile(r"%#@\w+@"
                    r"|%(?:\d+\$)?[-+0#']*(?:\d+|\*)?(?:\.(?:\d+|\*))?(?:hh|h|ll|l|q|L|z|j|t)?[@dDiuUxXoOfFeEgGcCsSaAp]")
MUSTACHE = re.compile(r"\{\{\s*([^{}\s]+)\s*\}\}")
ICU_NAME = re.compile(r"\s*([^\s,{}]+)\s*[,}]")
PLURAL = re.compile(r"^(.*)\[(zero|one|two|few|many|other)\]$")
JSON_PLURAL = re.compile(r"^(.*)_(zero|one|two|few|many|other)$")
STRINGS_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "'": "'", "0": "\0"}
STRINGS_BARE = re.compile(r"[A-Za-z0-9_.$:/-]+")


# --- discovery ---

def is_language(code: str) -> bool:
    match = LANGUAGE.match(code)
    return bool(match) and match.group(1) in ISO_639_1


def android_language(folder: str) -> str | None:
    """`values` -> default, `values-pl` -> pl, `values-pt-rBR` -> pt-BR, `values-b+sr+Latn` -> sr-Latn."""
    if folder == "values":
        return "default"
    qualifiers = folder.split("-")[1:]
    if not qualifiers or qualifiers[0] == "":
        return None
    if qualifiers[0].startswith("b+"):
        parts = qualifiers[0][2:].split("+")
        return "-".join(parts) if is_language(parts[0]) and len(qualifiers) == 1 else None
    language, rest = qualifiers[0], qualifiers[1:]
    if not is_language(language):
        return None
    if rest and re.fullmatch(r"r[A-Z]{2}", rest[0]):
        language, rest = f"{language}-{rest[0][1:]}", rest[1:]
    return None if rest else language


def _walk(repo: Path):
    for folder, dirnames, filenames in os.walk(repo):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS)
        for name in sorted(filenames):
            yield (Path(folder) / name).relative_to(repo).as_posix()


def _read_text(path: Path) -> str:
    data = path.read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    if b"\x00" in data[:200]:
        return data.decode("utf-16-le")
    return data.decode("utf-8-sig")


def _classify(repo: Path, rel: str) -> dict:
    path = PurePosixPath(rel)
    folder = path.parent.as_posix()
    entry = {"file": rel, "format": None, "language": None, "catalog": rel}
    suffix = path.suffix.lower()
    if suffix == ".arb":
        locale = None
        try:
            data = json.loads(_read_text(repo / rel))
            locale = data.get("@@locale") if isinstance(data, dict) else None
        except (ValueError, OSError):
            pass
        if not locale:
            suffixes = [path.stem] + [path.stem[m.end():] for m in re.finditer("_", path.stem)]
            locale = next((s for s in suffixes if is_language(s)), None)
        entry.update(format="arb", language=locale, catalog=f"{folder}/*.arb")
    elif suffix == ".strings" and path.parent.suffix == ".lproj":
        entry.update(format="strings", language=path.parent.stem,
                     catalog=f"{path.parent.parent.as_posix()}/*.lproj/{path.name}")
    elif suffix == ".xcstrings":
        entry.update(format="xcstrings")
    elif path.name == "strings.xml" and path.parent.name.startswith("values"):
        entry.update(format="android", language=android_language(path.parent.name),
                     catalog=f"{path.parent.parent.as_posix()}/values*/strings.xml")
    elif suffix == ".json":
        if is_language(path.parent.name):
            entry.update(format="json", language=path.parent.name,
                         catalog=f"{path.parent.parent.as_posix()}/*/{path.name}")
        elif is_language(path.stem):
            entry.update(format="json", language=path.stem, catalog=f"{folder}/*.json")
        elif path.name.endswith(".i18n.json") and is_language(path.name.removesuffix(".i18n.json").replace("_", "-").split("-")[0]):
            # slang (Flutter): <lang>.i18n.json or <lang>_<REGION>.i18n.json
            entry.update(format="json", language=path.name.removesuffix(".i18n.json"), catalog=f"{folder}/*.i18n.json")
    entry["catalog"] = entry["catalog"].removeprefix("./")
    return entry


def find_localization_files(repo: Path, globs: list[str] | None = None) -> list[dict]:
    """Localization files as {file, format, language, catalog}; format or language is None when unknown."""
    patterns = globs or DEFAULT_GLOBS
    found = [_classify(Path(repo), rel) for rel in _walk(Path(repo))
             if any(PurePosixPath(rel).full_match(pattern) for pattern in patterns)]
    return sorted(found, key=lambda e: (e["catalog"], e["language"] or "", e["file"]))


def _arb_templates(repo: Path) -> set[str]:
    """Template ARB files named by l10n.yaml files (Flutter gen-l10n defaults: lib/l10n, app_en.arb)."""
    templates = set()
    for rel in _walk(repo):
        if PurePosixPath(rel).name != "l10n.yaml":
            continue
        text = (repo / rel).read_text(encoding="utf-8", errors="replace")
        values = dict(re.findall(r"(?m)^\s*([\w-]+)\s*:\s*['\"]?([^'\"#\n]+?)['\"]?\s*(?:#.*)?$", text))
        base = PurePosixPath(rel).parent / values.get("arb-dir", "lib/l10n") / values.get("template-arb-file", "app_en.arb")
        templates.add(base.as_posix().removeprefix("./"))
    return templates


# --- parsers ---

def parse_strings(text: str) -> dict[str, str]:
    """Apple `.strings`: comments, quoted or bare keys, escapes, multi-line values."""
    values: dict[str, str] = {}
    i, n = 0, len(text)

    def fail(message: str):
        raise ValueError(f"line {text.count(chr(10), 0, i) + 1}: {message}")

    def skip() -> None:
        nonlocal i
        while i < n:
            if text[i].isspace():
                i += 1
            elif text.startswith("/*", i):
                end = text.find("*/", i + 2)
                if end == -1:
                    fail("unterminated comment")
                i = end + 2
            elif text.startswith("//", i):
                end = text.find("\n", i)
                i = n if end == -1 else end + 1
            else:
                break

    def token() -> str:
        nonlocal i
        if text[i:i + 1] == '"':
            i += 1
            out = []
            while i < n:
                char = text[i]
                if char == "\\":
                    following = text[i + 1:i + 2]
                    if following in ("U", "u"):
                        out.append(chr(int(text[i + 2:i + 6], 16)))
                        i += 6
                        continue
                    out.append(STRINGS_ESCAPES.get(following, following))
                    i += 2
                elif char == '"':
                    i += 1
                    return "".join(out)
                else:
                    out.append(char)
                    i += 1
            fail("unterminated string")
        match = STRINGS_BARE.match(text, i)
        if not match:
            fail(f"unexpected character {text[i:i + 1]!r}")
        i = match.end()
        return match.group(0)

    while True:
        skip()
        if i >= n:
            return values
        key = token()
        skip()
        if text[i:i + 1] != "=":
            fail("expected '='")
        i += 1
        skip()
        value = token()
        skip()
        if text[i:i + 1] != ";":
            fail("expected ';'")
        i += 1
        values[key] = value


def _xcstrings_values(key: str, node: dict) -> dict[str, str]:
    values = {}
    unit = node.get("stringUnit")
    if isinstance(unit, dict):
        values[key] = str(unit.get("value", ""))
    for kind, cases in sorted((node.get("variations") or {}).items()):
        for case, sub in sorted(cases.items()):
            name = f"{key}[{case}]" if kind == "plural" else f"{key}[{kind}={case}]"
            values.update(_xcstrings_values(name, sub))
    return values


def parse_xcstrings(text: str) -> tuple[str, dict[str, dict[str, str]]]:
    """Xcode string catalog: (source language, {language: {key: value}}); stale and untranslatable keys skipped."""
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("not a string catalog object")
    source = data.get("sourceLanguage") or "en"
    languages: dict[str, dict[str, str]] = {source: {}}
    for key, entry in sorted((data.get("strings") or {}).items()):
        if not isinstance(entry, dict) or entry.get("shouldTranslate") is False or entry.get("extractionState") == "stale":
            continue
        localizations = entry.get("localizations") or {}
        if source not in localizations:
            languages[source][key] = key
        for language, node in localizations.items():
            languages.setdefault(language, {}).update(_xcstrings_values(key, node))
    return source, languages


def _android_text(element: ET.Element) -> str:
    text = "".join(element.itertext()).strip()
    if len(text) >= 2 and text[0] == text[-1] == '"':
        text = text[1:-1]
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), text)


def parse_android(data: bytes) -> dict[str, str]:
    """Android strings.xml: <string>, <plurals> items as key[quantity], <string-array> items as key[i]."""
    values = {}
    for element in ET.fromstring(data):
        name = element.get("name")
        if not name or element.get("translatable") == "false":
            continue
        if element.tag == "string":
            values[name] = _android_text(element)
        elif element.tag == "plurals":
            for item in element.findall("item"):
                values[f"{name}[{item.get('quantity')}]"] = _android_text(item)
        elif element.tag == "string-array":
            for number, item in enumerate(element.findall("item")):
                values[f"{name}[{number}]"] = _android_text(item)
    return values


def flatten(data, prefix: str = "") -> dict[str, str]:
    values: dict[str, str] = {}
    items = data.items() if isinstance(data, dict) else enumerate(data) if isinstance(data, list) else None
    if items is None:
        values[prefix] = "" if data is None else data if isinstance(data, str) else json.dumps(data)
        return values
    for key, value in items:
        values.update(flatten(value, f"{prefix}.{key}" if prefix else str(key)))
    return values


def parse_arb(text: str) -> dict[str, str]:
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return {k: v if isinstance(v, str) else json.dumps(v) for k, v in data.items() if not k.startswith("@")}


def parse_json(text: str) -> dict[str, str]:
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return flatten(data)


# --- placeholders ---

def icu_arguments(message: str) -> list[str]:
    """Top-level ICU argument names: `{count, plural, one{{count} item} other{...}}` -> ["count"]."""
    names, depth = [], 0
    for index, char in enumerate(message):
        if char == "{":
            if depth == 0:
                match = ICU_NAME.match(message, index + 1)
                if match:
                    names.append(match.group(1))
            depth += 1
        elif char == "}":
            depth = max(depth - 1, 0)
    return names


def placeholders(value: str, fmt: str) -> list[str]:
    if fmt == "arb":
        return sorted("{" + name + "}" for name in icu_arguments(value))
    if fmt in ("strings", "xcstrings", "android"):
        return sorted(PRINTF.findall(value.replace("%%", "")))
    found = ["{{" + name + "}}" for name in MUSTACHE.findall(value)]
    rest = MUSTACHE.sub(" ", value)
    found += ["{" + name + "}" for name in icu_arguments(rest)]
    found += PRINTF.findall(rest.replace("%%", ""))
    return sorted(found)


# --- checks ---

def _settings(config) -> dict:
    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise HarnessError("passive checks config must be an object")
    section = config.get("localization", {})
    if not isinstance(section, dict):
        raise HarnessError("passive checks config: `localization` must be an object")
    globs = section.get("globs")
    if globs is not None and (not isinstance(globs, list) or not all(isinstance(g, str) and g for g in globs)):
        raise HarnessError("passive checks config: `localization.globs` must be a list of glob strings")
    base = section.get("base_language")
    if base is not None and not isinstance(base, str):
        raise HarnessError("passive checks config: `localization.base_language` must be a string")
    patterns = []
    for pattern in section.get("ignore_keys") or []:
        try:
            patterns.append(re.compile(pattern))
        except (re.error, TypeError) as exc:
            raise HarnessError(f"passive checks config: invalid ignore_keys regex {pattern!r} ({exc})") from None
    ignored = section.get("ignore_checks") or []
    unknown = sorted(set(ignored) - set(SEVERITY))
    if unknown:
        raise HarnessError(f"passive checks config: unknown checks in ignore_checks: {', '.join(unknown)} "
                           f"(known: {', '.join(sorted(SEVERITY))})")
    return {"globs": globs, "base_language": base, "ignore_keys": patterns, "ignore_checks": set(ignored)}


def load_rejected(path: Path | None) -> set[str]:
    """Fingerprints from the rejected-findings JSONL; a missing file means nothing is rejected."""
    if not path or not Path(path).is_file():
        return set()
    fingerprints = set()
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise HarnessError(f"{Path(path).name} line {number}: invalid JSON ({exc.msg})") from None
        if isinstance(record, dict) and record.get("fingerprint"):
            fingerprints.add(str(record["fingerprint"]))
    return fingerprints


def fingerprint(check: str, file: str, language: str, key: str) -> str:
    return sha256_text(f"{check}|{file}|{language}|{key}")[:16]


def _units(values: dict[str, str], fmt: str) -> dict[str, dict[str, str]]:
    """Group plural variants (key[one], key_few) so languages with other plural categories still match."""
    units: dict[str, dict[str, str]] = {}
    for key, value in values.items():
        match = PLURAL.match(key) or (JSON_PLURAL.match(key) if fmt == "json" else None)
        unit = (f"{match.group(1)}[*]" if key.endswith("]") else f"{match.group(1)}_*") if match else key
        units.setdefault(unit, {})[key] = value
    return units


def _short(text: str, limit: int = 160) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _check_catalog(catalog: dict, settings: dict) -> list[dict]:
    fmt, base = catalog["format"], catalog["base_language"]
    ignored = settings["ignore_keys"]
    results: list[dict] = []

    def add(check, file, language, key, detail, evidence):
        if check in settings["ignore_checks"] or any(p.search(key) for p in ignored):
            return
        results.append({"check": check, "severity": SEVERITY[check], "file": file, "language": language, "key": key,
                        "detail": detail, "evidence": _short(evidence), "fingerprint": fingerprint(check, file, language, key)})

    base_entry = catalog["languages"][base]
    base_units = _units(base_entry["values"], fmt)
    for language, entry in sorted(catalog["languages"].items()):
        file, values = entry["file"], entry["values"]
        for key, value in sorted(values.items()):
            if not value.strip():
                add("empty_value", file, language, key, "empty value", f'{language}: "{value}"')
        if language == base:
            continue
        units = _units(values, fmt)
        for unit in sorted(set(base_units) - set(units)):
            sample = next(iter(base_units[unit].values()))
            add("missing_key", file, language, unit, f"key exists in {base} but not in {language}", f"{base}: {sample}")
        for unit in sorted(set(units) - set(base_units)):
            sample = next(iter(units[unit].values()))
            add("extra_key", file, language, unit, f"key exists in {language} but not in the base language {base}",
                f"{language}: {sample}")
        for unit in sorted(set(units) & set(base_units)):
            ours, theirs = units[unit], base_units[unit]
            if unit in theirs and unit in ours:
                mine, reference = Counter(placeholders(ours[unit], fmt)), Counter(placeholders(theirs[unit], fmt))
                if mine != reference:
                    add("placeholder_mismatch", file, language, unit,
                        f"placeholders differ: {base} {sorted(reference.elements())} vs {language} {sorted(mine.elements())}",
                        f"{base}: {theirs[unit]} | {language}: {ours[unit]}")
                elif ours[unit] == theirs[unit] and len(ours[unit]) > 3 and \
                        re.search(r"[^\W\d_]", PRINTF.sub("", MUSTACHE.sub("", ours[unit]))):
                    add("identical_to_base", file, language, unit, f"same text as {base}; translation may be missing",
                        f"{language}: {ours[unit]}")
            else:
                mine = set().union(*(placeholders(v, fmt) for v in ours.values()))
                reference = set().union(*(placeholders(v, fmt) for v in theirs.values()))
                if mine != reference:
                    add("placeholder_mismatch", file, language, unit,
                        f"placeholders differ across plural forms: {base} {sorted(reference)} vs {language} {sorted(mine)}",
                        f"{base}: {next(iter(theirs.values()))} | {language}: {next(iter(ours.values()))}")
    return results


def _base_language(fmt: str, languages: set[str], configured: str | None, preferred: str | None) -> str:
    defaults = {"android": "default", "strings": "Base"}
    for candidate in (configured, preferred, defaults.get(fmt), "en"):
        if candidate and candidate in languages:
            return candidate
    return sorted(languages)[0]


def _catalogs(repo: Path, files: list[dict], settings: dict, notes: list[str]) -> list[dict]:
    templates = _arb_templates(repo) if any(f["format"] == "arb" for f in files) else set()
    grouped: dict[str, dict] = {}
    for entry in files:
        rel, fmt = entry["file"], entry["format"]
        if fmt is None:
            notes.append(f"{rel}: not a recognised localization format; skipped")
            continue
        if fmt != "xcstrings" and not entry["language"]:
            notes.append(f"{rel}: language not recognised from the path or @@locale; skipped")
            continue
        try:
            if fmt == "xcstrings":
                source, languages = parse_xcstrings(_read_text(repo / rel))
                grouped[rel] = {"catalog": rel, "format": fmt, "preferred": source,
                                "languages": {lang: {"file": rel, "values": vals} for lang, vals in languages.items()}}
                continue
            parser = {"arb": parse_arb, "strings": parse_strings, "json": parse_json}.get(fmt)
            values = parser(_read_text(repo / rel)) if parser else parse_android((repo / rel).read_bytes())
        except (ValueError, ET.ParseError, OSError) as exc:
            notes.append(f"{rel}: could not parse ({exc}); skipped")
            continue
        catalog = grouped.setdefault(entry["catalog"], {"catalog": entry["catalog"], "format": fmt, "preferred": None,
                                                        "languages": {}})
        if rel in templates:
            catalog["preferred"] = entry["language"]
        if entry["language"] in catalog["languages"]:
            notes.append(f"{rel}: a second file for language {entry['language']} in {entry['catalog']}; skipped")
            continue
        catalog["languages"][entry["language"]] = {"file": rel, "values": values}
    catalogs = []
    for label in sorted(grouped):
        catalog = grouped[label]
        catalog["base_language"] = _base_language(catalog["format"], set(catalog["languages"]),
                                                  settings["base_language"], catalog.pop("preferred"))
        catalogs.append(catalog)
    return catalogs


def run_localization(repo: Path, config: dict | None = None, rejected_path: Path | None = None) -> dict:
    repo = Path(repo)
    if not repo.is_dir():
        raise HarnessError(f"repository folder not found: {repo}")
    settings = _settings(config)
    files = find_localization_files(repo, settings["globs"])
    notes: list[str] = []
    catalogs = _catalogs(repo, files, settings, notes)
    findings = [finding for catalog in catalogs for finding in _check_catalog(catalog, settings)]
    rejected = load_rejected(rejected_path)
    kept = [f for f in findings if f["fingerprint"] not in rejected]
    kept.sort(key=lambda f: (SEVERITY_ORDER[f["severity"]], f["check"], f["file"], f["language"], f["key"]))
    return {
        "schema_version": 1,
        "check": "localization",
        "catalogs": [{"catalog": c["catalog"], "format": c["format"], "base_language": c["base_language"],
                      "languages": sorted(c["languages"]),
                      "files": sorted({e["file"] for e in c["languages"].values()})} for c in catalogs],
        "findings": kept,
        "counts": {
            "catalogs": len(catalogs),
            "files": len({e["file"] for c in catalogs for e in c["languages"].values()}),
            "findings": len(kept),
            "by_check": dict(sorted(Counter(f["check"] for f in kept).items())),
            "by_severity": {s: n for s in SEVERITY_ORDER if (n := sum(1 for f in kept if f["severity"] == s))},
            "suppressed": len(findings) - len(kept),
        },
        "notes": sorted(notes),
    }


def _md(text: str) -> str:
    return " ".join(str(text).split()).replace("|", "\\|")


def render_markdown(result: dict) -> str:
    counts = result["counts"]
    severities = ", ".join(f"{s} {n}" for s, n in counts["by_severity"].items()) or "none"
    lines = [
        "# Passive findings",
        "",
        "Static checks of localization files, run without a model. Every finding is a hypothesis: the tester "
        "confirms it before it becomes a defect.",
        "",
        f"Catalogs: {counts['catalogs']}; files: {counts['files']}; findings: {counts['findings']} ({severities}); "
        f"suppressed as rejected: {counts['suppressed']}.",
        "",
    ]
    if result["findings"]:
        lines += ["| Check | Severity | File | Language | Key | Detail |", "| --- | --- | --- | --- | --- | --- |"]
        lines += [f"| {f['check']} | {f['severity']} | `{_md(f['file'])}` | {_md(f['language'])} | `{_md(f['key'])}` | "
                  f"{_md(f['detail'])} |" for f in result["findings"]]
    else:
        lines.append("No findings.")
    if result["notes"]:
        lines += ["", "## Notes", ""] + [f"- {_md(note)}" for note in result["notes"]]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    loc = commands.add_parser("localization", help="Check localization files of the application repository")
    loc.add_argument("--repo", required=True, type=Path)
    loc.add_argument("--config", type=Path, help="config/passive-checks.json of the deployment")
    loc.add_argument("--rejected", type=Path, help="docs/rejected-findings.jsonl")
    loc.add_argument("--out", type=Path, help="Markdown report path (default passive-findings.md unless --json)")
    loc.add_argument("--json", action="store_true", help="Print the result as JSON")
    args = parser.parse_args(argv)
    try:
        config = None
        if args.config:
            if not args.config.is_file():
                raise HarnessError(f"config file not found: {args.config}")
            config = read_json(args.config)
        result = run_localization(args.repo, config, args.rejected)
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    out = args.out or (None if args.json else Path("passive-findings.md"))
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(out, render_markdown(result), 0o644)
    print(json.dumps(result, ensure_ascii=False) if args.json else str(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
