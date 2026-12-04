"""Passive checks without a model (brief section 10): traffic and application logs after every batch, localization files
in discovery and static mode.

Localization: the localization files of the application repository; missing translation keys, empty values, placeholder
mismatches between languages, extra keys and values left identical to the base language.

Traffic: the Proxyman HAR exports of the run (`artifacts/<case>/<platform>/flows-<host>.har`, older runs
`artifacts/<case>/flows-<host>.har`, and `proxy/<platform>/*.har`), only entries of the project hosts (the Proxyman
session is shared by all projects, rule 64; other hosts are skipped and counted): secrets and personal data in the URL,
plain HTTP to a non-local host, stack traces and SQL errors in response bodies (also `payloads/real/`), server versions
in response headers.

Logs: application logs collected per case (`logcat.txt` and `crash.txt` limited to the app's processes, the iOS
simulator and device logs): bearer tokens, JWTs, passwords, private keys, API keys, card numbers (Luhn), e-mail
addresses and phone numbers.

Findings are hypotheses for the tester to confirm. Secret and personal values never reach a finding: they are masked to
at most four leading characters and the length. Test account identifiers (`[account:<alias>]`) and one-time codes
(`[code]`) masked by the harness are not findings. Findings the tester rejected (`docs/rejected-findings.jsonl`, matched
by `fingerprint`, which stays the same across runs) are suppressed and counted. Rules, thresholds and exceptions: the
defaults below, overridden per project in `config/passive-checks.json` (`localization`, `traffic`, `logs` sections).
`passive-findings.md` keeps one section per check family, so each command replaces only its own section.

Formats: Flutter ARB, iOS `<lang>.lproj/*.strings` and `*.xcstrings`, Android `res/values*/strings.xml`
and generic JSON i18n files under i18n/, locales/, l10n/ or lang/ (nested keys flattened with dots).

Usage: python3 scripts/passive_checks.py localization --repo PATH [--config config/passive-checks.json]
       [--rejected docs/rejected-findings.jsonl] [--out passive-findings.md] [--json]
       python3 scripts/passive_checks.py traffic|logs --run RUN_DIR [--root ROOT] [--config FILE] [--rejected FILE]
       [--host HOST ...] [--out FILE] [--json]
       python3 scripts/passive_checks.py run --run RUN_DIR [--root ROOT] [--out FILE] [--json]   (after every batch)
"""
from __future__ import annotations

import argparse
import bisect
import ipaddress
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qsl, unquote, urlsplit
from xml.etree import ElementTree as ET

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import profile as profile_mod, sanitize  # noqa: E402
from scripts.common import ROOT, HarnessError, read_json, sha256_text, write_text_atomic  # noqa: E402

DEFAULT_GLOBS = ["**/*.arb", "**/*.lproj/*.strings", "**/*.xcstrings", "**/res/values*/strings.xml",
                 "**/i18n/**/*.json", "**/locales/**/*.json", "**/l10n/**/*.json", "**/lang/**/*.json", "**/*.i18n.json"]
SKIP_DIRS = frozenset({"build", "node_modules", "Pods"})
SEVERITY = {"missing_key": "high", "placeholder_mismatch": "high", "empty_value": "medium", "extra_key": "info",
            "identical_to_base": "info"}
SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2, "info": 3}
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

# --- traffic and application logs (build step 5) ---

TRAFFIC_SEVERITY = {"secret_in_url": "high", "plain_http": "high", "personal_data_in_url": "medium",
                    "stack_trace_in_response": "medium", "server_version_header": "info"}
LOG_SEVERITY = {"secret_in_log": "high", "card_number_in_log": "high", "personal_data_in_log": "medium"}
PLATFORMS = ("ios", "android", "web", "api")
CASE_ID = re.compile(r"L-[0-9a-f]{6,12}")
REPORT = "passive-findings.md"
CONFIG = "config/passive-checks.json"
REJECTED = "docs/rejected-findings.jsonl"

STACK_TRACE_PATTERNS = {
    "java": r'Exception in thread "|^\s*at (?:com|org|net|io|java|javax|kotlin|kotlinx|android|androidx|dalvik|sun|jdk)'
            r'\.[\w$.<>]+\(|\([\w$]+\.(?:java|kt):\d+\)',
    "python": r'Traceback \(most recent call last\)|^\s*File "[^"\n]+\.py", line \d+',
    "dotnet": r"^\s*at System\.[\w.`<>]+\(|^\s*at [\w.`<>]+\(.*\) in \S.*:line \d+",
    "node": r"at Object\.<anonymous>|^\s*at (?:.+ \()?(?:/|[A-Za-z]:\\|file://)[^\s():]+\.(?:js|mjs|cjs|ts):\d+:\d+\)?",
    "php": r"Stack trace:\s*#0 |PHP (?:Fatal|Parse) error|\bin /\S+\.php(?: on line |:)\d+",
    "ruby": r"^\s*(?:from )?/\S+\.rb:\d+:in [`']",
    "go": r"goroutine \d+ \[running\]",
    "sql": r"SQLSTATE\[|You have an error in your SQL syntax|\bORA-\d{5}\b|\bPG::[A-Z]\w+|psycopg2?\.(?:errors\.)?\w+Error"
           r"|org\.hibernate\.|java\.sql\.SQL\w*Exception|\bSqlException\b|syntax error at or near"
           r"|unterminated quoted string|Incorrect syntax near|Unclosed quotation mark|\bSQLITE_ERROR\b"
           r"|sqlite3\.OperationalError|\bMySqlException\b|Warning: mysqli?_",
}
API_KEY_PATTERNS = {
    "aws_access_key": r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
    "google_api_key": r"\bAIza[0-9A-Za-z_-]{35}\b",
    "stripe_secret_key": r"\b(?:sk|rk)_(?:live|test)_[0-9A-Za-z]{16,}\b",
    "github_token": r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})\b",
    "slack_token": r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b",
    "gitlab_token": r"\bglpat-[A-Za-z0-9_-]{20,}\b",
    "sendgrid_key": r"\bSG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}\b",
    "sk_prefixed_key": r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}\b",
    "postman_key": r"\bPMAK-[A-Za-z0-9-]{20,}\b",
    "atlassian_token": r"\bATATT[A-Za-z0-9_=-]{20,}\b",
    "fcm_server_key": r"\bAAAA[A-Za-z0-9_-]{7}:[A-Za-z0-9_-]{100,}\b",
}
TRAFFIC_DEFAULTS = {
    "extra_hosts": [],                 # project hosts beyond the profile (env_dependencies URLs, api/web allowed_hosts)
    "include_subdomains": False,       # also check subdomains of the project hosts
    "ignore_hosts": [],                # host exceptions ("*.example.com" matches subdomains): skipped and counted
    "ignore_paths": [],                # regexes on the URL path of entries to skip
    "har_globs": ["artifacts/**/*.har", "proxy/**/*.har"],
    "payload_globs": ["payloads/real/**/*.json", "payloads/real/**/*.txt"],
    "secret_params": ["access_token", "id_token", "refresh_token", "token", "api_key", "apikey", "password", "passwd",
                      "pwd", "secret", "client_secret", "code", "authorization", "auth", "session", "session_id",
                      "sessionid", "otp"],
    "secret_param_suffixes": ["_token", "_secret", "_password", "_api_key", "_apikey"],
    "phone_params": ["phone", "phone_number", "phonenumber", "mobile", "msisdn", "tel", "telephone"],
    "allowed_params": [],              # parameter exceptions (names as sent; camelCase and dashes are normalised)
    "min_secret_length": 4,            # shorter values of secret parameters are not findings
    "local_hosts": ["localhost", "*.localhost", "*.local"],  # plus loopback, private and link-local addresses
    "http_allowed_hosts": [],          # hosts allowed over plain HTTP
    "version_headers": ["server", "x-powered-by"],             # findings when the value carries a version number
    "always_headers": ["x-aspnet-version", "x-aspnetmvc-version"],
    "header_exceptions": [],           # "server" (any value) or "server: ^envoy" (value regex)
    "ignore_email_domains": [],
    "max_body_chars": 500000,
    "stack_trace_patterns": STACK_TRACE_PATTERNS,             # a project sets one to null to switch it off
    "api_key_patterns": API_KEY_PATTERNS,
    "ignore_checks": [],
    "severity": {},                    # {"server_version_header": "medium"}
    "kind_severity": {},               # {"param:session": "high"}; a kind with "@<platform>" applies on that platform only
}
LOG_DEFAULTS = {
    "globs": ["artifacts/**/logcat.txt", "artifacts/**/crash.txt", "artifacts/**/simulator-log.txt",
              "artifacts/**/device-log.txt"],
    "app_only": True,                  # logcat: only lines of the app's processes (Start proc, crash Process:, app_tags)
    "app_tags": ["flutter", "ReactNativeJS"],                 # logcat tags written by the app's own process
    "password_fields": ["password", "passwd", "pwd", "passphrase"],
    "secret_fields": ["client_secret", "api_key", "apikey", "access_token", "refresh_token", "id_token", "auth_token",
                      "secret_key", "private_key"],
    "api_key_patterns": API_KEY_PATTERNS,
    "ignore_email_domains": [],
    "ignore_lines": [],                # regexes; a matching line is not checked
    "min_secret_length": 3,
    "max_line_chars": 4000,
    "ignore_checks": [],
    "severity": {},
    # Tester's decision 2026-12-04: a Google API key in iOS logs is a client key restricted to the app (low); a code,
    # session or token in a URL stays high (secret_in_url).
    "kind_severity": {"api_key:google_api_key@ios": "low"},
}
LOCAL_NETWORKS = tuple(ipaddress.ip_network(n) for n in ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                                                          "169.254.0.0/16", "::1/128", "fc00::/7", "fe80::/10"))
REGEX_MAPS = ("stack_trace_patterns", "api_key_patterns")
REGEX_LISTS = ("ignore_paths", "ignore_lines")

JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*")
AUTH_VALUE = re.compile(r"(?i)^\s*(?:bearer|basic)\s+\S{8,}")
VERSION = re.compile(r"\d+\.\d+|/\s*v?\d")
PLACEHOLDER = re.compile(r"(?i)^\s*(?:\[(?:account:[^\]]*|code|redacted(?::\w+)?|hidden|masked|filtered)\]|<[^<>]*>"
                         r"|\{\{?[^{}]*\}?\}|\*+|x{3,}|•+|null|nil|none|undefined|true|false|%[@sdi]|\$\{?\w+\}?"
                         r"|\.\.\.|…)\s*$")
COLLECTOR_REDACTED = "[REDACTED]"
FILE_SUFFIXES = frozenset("png jpg jpeg gif webp svg pdf json js css html xml txt ttf otf woff woff2 mp4 mov so dylib "
                          "dart swift kt ktx java plist zip apk aar jar dex odex vdex oat".split())
REVERSE_DNS = frozenset("com org net io android androidx java javax kotlin kotlinx dalvik".split())
PHONE_INTL = re.compile(r"(?<![\w+%])\+\d[\d ().-]{6,18}\d(?!\w)")
PHONE_KEY = re.compile(r"(?i)(?<![A-Za-z])(?:phone(?:_?(?:number|no))?|tel(?:ephone)?|mobile(?:_?(?:phone|number))?"
                       r"|msisdn|cell_?phone)[\"']?\s*[:=]\s*[\"']?(\+?\d[\d ().-]{6,18}\d)")
OPAQUE = re.compile(r"(?=.*\d)(?=.*[A-Za-z])[A-Za-z0-9._~+/=-]{20,}")
LOGCAT = re.compile(r"^\s*(?:\d{9,11}\.\d+|\d\d-\d\d\s+\d\d:\d\d:\d\d\.\d+)\s+(\d+)\s+\d+\s+([VDIWEFAS])\s+")
IOS_PREFIX = re.compile(r"^\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:?\d\d)?\s+")
DETAILS = {"private_key": "private key block", "password": "password value", "bearer": "bearer token",
           "basic_auth": "basic authorization credentials", "jwt": "JWT", "card": "card number (passes the Luhn check)",
           "email": "e-mail address", "phone": "phone number"}
SECTION = re.compile(r"<!-- passive:([a-z_]+) -->\n(.*?)\n<!-- /passive:\1 -->", re.S)
FAMILY_ORDER = ("traffic", "logs", "localization")
INTRO = ("Checks run without a model on the run's traffic (Proxyman HAR exports of the project hosts), application logs "
         "and localization files. Every finding is a hypothesis: the tester confirms it before it becomes a defect. A "
         "rejected finding goes to `docs/rejected-findings.jsonl` with its fingerprint and does not come back. Secret and "
         "personal values are masked (at most four leading characters and the length).")
LEGACY_INTRO = "Static checks of localization files, run without a model."


def mask(value: str) -> str:
    """At most the first four characters and the length: enough to recognise a token type, never the value."""
    value = str(value)
    return f"{value[:min(4, len(value) // 4)]}…[{len(value)} chars]"


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _safe(text: str, limit: int = 40) -> str:
    """A value no check flagged, for evidence: placeholders stay, opaque tokens are masked, the rest is sanitized."""
    if PLACEHOLDER.match(text) or text == COLLECTOR_REDACTED:
        return text
    if OPAQUE.fullmatch(text):
        return mask(text)
    return _clip(sanitize.sanitize(text), limit)


def _is_placeholder(value: str) -> bool:
    return not value.strip() or bool(PLACEHOLDER.match(value))


def _norm_param(name: str) -> str:
    """accessToken, access-token and ACCESS_TOKEN all become access_token."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(name)).lower().replace("-", "_").strip()


def _host_in(host: str, patterns) -> bool:
    for pattern in patterns:
        pattern = pattern.lower()
        if pattern.startswith("*.") and host.endswith(pattern[1:]) or host == pattern:
            return True
    return False


def _is_local(host: str, patterns) -> bool:
    """Loopback, private (RFC 1918, unique local) and link-local addresses, or a configured local name. Not
    `ipaddress.is_private`, which also covers documentation and reserved ranges."""
    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return _host_in(host, patterns)
    return any(address in network for network in LOCAL_NETWORKS if network.version == address.version)


def _card(value: str) -> bool:
    """A card number: a brand prefix with its length (Visa, Mastercard, Amex, Discover, JCB, Diners, UnionPay), the Luhn
    check, and either 15-16 plain digits or the printed grouping (4-4-4-4, 4-6-5). Plain 13 and 19 digit numbers are
    timestamps and IDs far more often than cards (step 5 trial on a real run: hundreds of such matches, none a card)."""
    value = value.strip(" -")
    digits = re.sub(r"\D", "", value)
    if digits == value:
        if len(digits) not in (15, 16):
            return False
    else:
        sizes = [len(g) for g in re.split(r"[ -]", value)]
        if len(set(re.sub(r"\d", "", value))) != 1 or not (
                sizes in ([4, 6, 5], [4, 6, 4]) or (all(s == 4 for s in sizes[:-1]) and 1 <= sizes[-1] <= 4)):
            return False
    if not 13 <= len(digits) <= 19 or not sanitize._luhn(digits):
        return False
    two, three, four, size = int(digits[:2]), int(digits[:3]), int(digits[:4]), len(digits)
    if digits[0] == "4":
        return size in (13, 16, 19)
    if 51 <= two <= 55 or 2221 <= four <= 2720:
        return size == 16
    if two in (34, 37):
        return size == 15
    if 300 <= three <= 305 or two in (36, 38, 39):
        return size >= 14
    return size >= 16 and (four == 6011 or 644 <= three <= 649 or two in (62, 65) or 3528 <= four <= 3589)


def _phone_digits(text: str) -> bool:
    digits = re.sub(r"\D", "", text)
    return 9 <= len(digits) <= 15 and not re.fullmatch(r"(19|20)\d{2}[01]\d[0-3]\d.*", digits)


def _email_ok(local: str, domain: str, ignored) -> bool:
    """False for file names (icon@2x.png), Android component names (<hash>@com.vendor.Component), hashes and domains
    the project excepts."""
    labels, tld = domain.lower().split("."), domain.rsplit(".", 1)[-1]
    if labels[0] in REVERSE_DNS or tld.lower() in FILE_SUFFIXES or not (tld.islower() or tld.isupper()):
        return False
    if re.fullmatch(r"[0-9a-fA-F]{16,}", local):
        return False
    return not any(domain.lower() == d.lower() or domain.lower().endswith("." + d.lower()) for d in ignored)


def _field_regex(name: str) -> str:
    return re.escape(name).replace("_", "[_-]?")


def _section_settings(config, family: str, defaults: dict, checks: dict) -> dict:
    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise HarnessError("passive checks config must be an object")
    section = config.get(family, {})
    if not isinstance(section, dict):
        raise HarnessError(f"passive checks config: `{family}` must be an object")
    unknown = sorted(set(section) - set(defaults))
    if unknown:
        raise HarnessError(f"passive checks config: unknown keys in `{family}`: {', '.join(unknown)} "
                           f"(known: {', '.join(sorted(defaults))})")
    merged = profile_mod.deep_merge(defaults, section)
    for key, default in defaults.items():
        value, where = merged[key], f"`{family}.{key}`"
        if isinstance(default, bool):
            if not isinstance(value, bool):
                raise HarnessError(f"passive checks config: {where} must be true or false")
        elif isinstance(default, int):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise HarnessError(f"passive checks config: {where} must be a non-negative integer")
        elif isinstance(default, list):
            if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
                raise HarnessError(f"passive checks config: {where} must be a list of non-empty strings")
        elif not isinstance(value, dict) or not all(v is None or isinstance(v, str) for v in value.values()):
            raise HarnessError(f"passive checks config: {where} must be an object of strings")
    for key in REGEX_MAPS:
        if key in merged:
            compiled = {}
            for name, pattern in sorted(merged[key].items()):
                if not pattern:
                    continue
                try:
                    compiled[name] = re.compile(pattern, re.M)
                except re.error as exc:
                    raise HarnessError(f"passive checks config: invalid regex `{family}.{key}.{name}` ({exc})") from None
            merged[key] = compiled
    for key in REGEX_LISTS:
        if key in merged:
            try:
                merged[key] = [re.compile(p) for p in merged[key]]
            except re.error as exc:
                raise HarnessError(f"passive checks config: invalid regex in `{family}.{key}` ({exc})") from None
    unknown = sorted(set(merged["ignore_checks"]) - set(checks))
    unknown += sorted(f"severity.{k}" for k in set(merged["severity"]) - set(checks))
    if unknown:
        raise HarnessError(f"passive checks config: unknown checks in `{family}`: {', '.join(unknown)} "
                           f"(known: {', '.join(sorted(checks))})")
    wrong = sorted(k for k, v in merged["severity"].items() if v not in SEVERITY_ORDER)
    if wrong:
        raise HarnessError(f"passive checks config: `{family}.severity` values must be one of "
                           f"{', '.join(SEVERITY_ORDER)} ({', '.join(wrong)})")
    merged["severity"] = {**checks, **merged["severity"]}
    merged["ignore_checks"] = set(merged["ignore_checks"])
    return merged


def _traffic_settings(config) -> dict:
    settings = _section_settings(config, "traffic", TRAFFIC_DEFAULTS, TRAFFIC_SEVERITY)
    for key in ("secret_params", "phone_params", "allowed_params"):
        settings[key] = {_norm_param(name) for name in settings[key]}
    exceptions = []
    for item in settings["header_exceptions"]:
        name, _, pattern = item.partition(":")
        try:
            exceptions.append((name.strip().lower(), re.compile(pattern.strip()) if pattern.strip() else None))
        except re.error as exc:
            raise HarnessError(f"passive checks config: invalid regex in `traffic.header_exceptions` ({exc})") from None
    settings["header_exceptions"] = exceptions
    for key in ("version_headers", "always_headers"):
        settings[key] = {name.lower() for name in settings[key]}
    return settings


def _log_settings(config) -> dict:
    return _section_settings(config, "logs", LOG_DEFAULTS, LOG_SEVERITY)


def _find(run_dir: Path, globs: list[str]) -> list[str]:
    found = set()
    for pattern in globs:
        found.update(p.relative_to(run_dir).as_posix() for p in run_dir.glob(pattern) if p.is_file())
    return sorted(found)


def _case_platform(rel: str) -> tuple[str | None, str | None]:
    parts = PurePosixPath(rel).parts
    case = parts[1] if len(parts) > 2 and parts[0] == "artifacts" and CASE_ID.fullmatch(parts[1]) else None
    platform = None
    if case and len(parts) > 3 and parts[2] in PLATFORMS:
        platform = parts[2]
    elif parts[0] == "proxy" and len(parts) > 2 and parts[1] in PLATFORMS:
        platform = parts[1]
    elif parts[-1] in ("logcat.txt", "crash.txt"):
        platform = "android"
    elif parts[-1] in ("simulator-log.txt", "device-log.txt"):
        platform = "ios"
    return case, platform


def _fingerprint(*parts) -> str:
    return sha256_text("|".join(str(p) for p in parts))[:16]


def _path_template(path: str) -> str:
    """The URL path with identifiers and values replaced, so the fingerprint stays the same across runs."""
    out = []
    for segment in path.split("/"):
        value = unquote(segment)
        if JWT.search(value) or sanitize.EMAIL.search(value) or PHONE_INTL.fullmatch(value):
            out.append("{value}")
        elif re.fullmatch(r"\d+|[0-9a-fA-F-]{8,}|[A-Za-z0-9_-]{24,}", value) or \
                (re.search(r"\d", value) and len(value) >= 12):
            out.append("{id}")
        else:
            out.append(segment)
    return "/".join(out)


def _unescaped(text: str) -> tuple[str, list[int]]:
    """Text with JSON escapes of line breaks undone (stack traces in JSON strings), and the start of each physical line."""
    starts, parts, position = [], [], 0
    for line in text.split("\n"):
        line = line.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\t", "\t").replace('\\"', '"').replace("\\/", "/")
        starts.append(position)
        parts.append(line)
        position += len(line) + 1
    return "\n".join(parts), starts


def _stack_traces(text: str, patterns: dict) -> list[tuple[str, int, str]]:
    """(kind, physical line, masked line) of the first match of each stack trace pattern."""
    full, starts = _unescaped(text)
    hits = []
    for kind, pattern in patterns.items():
        match = pattern.search(full)
        if match:
            begin = full.rfind("\n", 0, match.start()) + 1
            end = full.find("\n", match.start())
            line = full[begin:end if end != -1 else len(full)].strip()
            hits.append((kind, bisect.bisect_right(starts, match.start()), _clip(sanitize.sanitize(line), 160)))
    return hits


def _url_value(name: str, value: str, settings: dict) -> tuple[str, str, str] | None:
    """(check, kind, detail) for one query parameter value, or None."""
    norm = _norm_param(name)
    if norm in settings["allowed_params"]:
        return None
    secret = norm in settings["secret_params"] or any(norm.endswith(s) for s in settings["secret_param_suffixes"])
    if secret and value.strip() == COLLECTOR_REDACTED:
        return "secret_in_url", f"param:{norm}", f"`{name}` parameter carried a value in the URL (redacted by the collector)"
    if _is_placeholder(value):
        return None
    if secret and len(value) >= settings["min_secret_length"]:
        return "secret_in_url", f"param:{norm}", f"`{name}` parameter carries a value in the URL"
    return _value_kind(value, settings, f"`{name}` parameter", phone_param=norm in settings["phone_params"])


def _value_kind(value: str, settings: dict, where: str, phone_param: bool = False) -> tuple[str, str, str] | None:
    if JWT.search(value):
        return "secret_in_url", "jwt", f"JWT in the {where}"
    for name, pattern in settings["api_key_patterns"].items():
        if pattern.search(value):
            return "secret_in_url", f"api_key:{name}", f"API key ({name}) in the {where}"
    if AUTH_VALUE.match(value):
        return "secret_in_url", "authorization", f"authorization value in the {where}"
    if any(_email_ok(m.group(0).split("@")[0], m.group(1), settings["ignore_email_domains"])
           for m in sanitize.EMAIL.finditer(value)):
        return "personal_data_in_url", "email", f"e-mail address in the {where}"
    if (phone_param and re.fullmatch(r"\s*\+?[\d ().-]+", value) and _phone_digits(value)) or \
            any(_phone_digits(m.group(0)) for m in PHONE_INTL.finditer(value)):
        return "personal_data_in_url", "phone", f"phone number in the {where}"
    return None


def _check_url(parts, settings: dict) -> tuple[list[tuple[str, str, str, str]], str]:
    """Findings of the URL as (check, kind, location, detail) and the URL with every flagged value masked."""
    found, path_masks, query_masks = [], {}, {}
    segments = parts.path.split("/")
    for index, segment in enumerate(segments):
        value = unquote(segment)
        if _is_placeholder(value):
            continue
        hit = _value_kind(value, settings, "URL path")
        if hit:
            found.append((*hit[:2], "path", hit[2]))
            path_masks[index] = mask(value)
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    for index, (name, value) in enumerate(pairs):
        hit = _url_value(name, value, settings)
        if hit:
            found.append((*hit[:2], f"query:{_norm_param(name)}", hit[2]))
            query_masks[index] = value.strip() if value.strip() == COLLECTOR_REDACTED else mask(value)
    try:
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        port = ""
    path = "/".join(path_masks.get(i, _safe(unquote(s))) for i, s in enumerate(segments))
    query = "&".join(f"{_safe(n)}={query_masks.get(i, _safe(v))}" for i, (n, v) in enumerate(pairs))
    url = f"{parts.scheme}://{parts.hostname or ''}{port}{path}" + (f"?{query}" if query else "")
    return found, _clip(url, 240)


def _project_host(host: str, hosts: list[str], settings: dict) -> bool:
    if settings["include_subdomains"]:
        return _host_in(host, hosts + [f"*.{h}" for h in hosts])
    return host in hosts


def _check_entry(entry: dict, settings: dict) -> tuple[list[dict], str]:
    """Raw findings of one project HAR entry (without evidence) and its masked URL."""
    from scripts.collect_artifacts import body_text
    request = entry.get("request") if isinstance(entry.get("request"), dict) else {}
    parts = urlsplit(str(request.get("url") or ""))
    host, method = (parts.hostname or "").lower(), str(request.get("method") or "GET").upper()
    template = _path_template(parts.path)
    found, url = _check_url(parts, settings)
    raw = [{"check": check, "kind": kind, "detail": detail, "excerpt": url,
            "fingerprint": _fingerprint("traffic", check, kind, host, method, template, location)}
           for check, kind, location, detail in found]
    if parts.scheme in ("http", "ws") and not _is_local(host, settings["local_hosts"]) and \
            not _host_in(host, settings["http_allowed_hosts"]):
        raw.append({"check": "plain_http", "kind": parts.scheme, "detail": f"plain {parts.scheme.upper()} to {host}",
                    "excerpt": url, "fingerprint": _fingerprint("traffic", "plain_http", host)})
    response = entry.get("response") if isinstance(entry.get("response"), dict) else {}
    for header in response.get("headers") or []:
        if not isinstance(header, dict):
            continue
        name, value = str(header.get("name") or "").strip(), str(header.get("value") or "").strip()
        low = name.lower()
        if not (low in settings["always_headers"] or (low in settings["version_headers"] and VERSION.search(value))):
            continue
        if any(n == low and (p is None or p.search(value)) for n, p in settings["header_exceptions"]):
            continue
        raw.append({"check": "server_version_header", "kind": low,
                    "detail": f"`{name}` response header names the server software",
                    "excerpt": _clip(f"{name}: {sanitize.sanitize(value)}", 120),
                    "fingerprint": _fingerprint("traffic", "server_version_header", low, host)})
    content = response.get("content") if isinstance(response.get("content"), dict) else {}
    text = body_text(content)
    if text:
        for kind, _line, excerpt in _stack_traces(text[:settings["max_body_chars"]], settings["stack_trace_patterns"]):
            raw.append({"check": "stack_trace_in_response", "kind": kind,
                        "detail": f"{'SQL error' if kind == 'sql' else kind + ' stack trace'} in the response body "
                                  f"(status {response.get('status', '?')})",
                        "excerpt": excerpt, "fingerprint": _fingerprint("traffic", "stack_trace_in_response", kind, host,
                                                                         method, template)})
    return raw, url


def _finish(family: str, raw: list[dict], settings: dict, rejected_path) -> tuple[list[dict], dict]:
    """Drop ignored checks, set severities, group occurrences by fingerprint, suppress rejected findings."""
    grouped: dict[str, dict] = {}
    for finding in raw:
        if finding["check"] in settings["ignore_checks"]:
            continue
        kinds = settings.get("kind_severity") or {}
        severity = kinds.get(f"{finding.get('kind')}@{finding.get('platform')}") or kinds.get(finding.get("kind") or "") \
            or settings["severity"][finding["check"]]
        group = grouped.setdefault(finding["fingerprint"], {**finding, "severity": severity,
                                                            "family": family, "occurrences": 0, "cases": []})
        group["occurrences"] += 1
        if finding.get("case") and finding["case"] not in group["cases"]:
            group["cases"].append(finding["case"])
    findings = list(grouped.values())
    for finding in findings:
        finding["cases"].sort()
    rejected = load_rejected(rejected_path)
    kept = [f for f in findings if f["fingerprint"] not in rejected]
    kept.sort(key=lambda f: (SEVERITY_ORDER[f["severity"]], f["check"], f["evidence"]))
    counts = {
        "findings": len(kept),
        "occurrences": sum(f["occurrences"] for f in kept),
        "by_check": dict(sorted(Counter(f["check"] for f in kept).items())),
        "by_severity": {s: n for s in SEVERITY_ORDER if (n := sum(1 for f in kept if f["severity"] == s))},
        "suppressed": len(findings) - len(kept),
    }
    return kept, counts


def run_traffic(run_dir: Path, config: dict | None = None, hosts: list[str] | None = None,
                rejected_path: Path | None = None) -> dict:
    """Traffic checks of the run's HAR exports, only for entries whose host is a project host."""
    run_dir = Path(run_dir)
    if not run_dir.is_dir():
        raise HarnessError(f"run folder not found: {run_dir}")
    settings = _traffic_settings(config)
    project = sorted({h.strip().lower() for h in [*(hosts or []), *settings["extra_hosts"]] if h.strip()})
    notes: list[str] = []
    if not project:
        notes.append("no project hosts (profile env_dependencies check URLs, api and web allowed_hosts, "
                     "traffic.extra_hosts): every flow was skipped")
    raw, files, counts = [], [], Counter()
    for rel in _find(run_dir, settings["har_globs"]):
        try:
            entries = json.loads((run_dir / rel).read_text(encoding="utf-8"))["log"]["entries"]
            if not isinstance(entries, list):
                raise TypeError("entries is not a list")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            notes.append(f"{rel}: not a readable HAR file ({type(exc).__name__}); skipped")
            continue
        files.append({"file": rel, "entries": len(entries)})
        case, platform = _case_platform(rel)
        for index, entry in enumerate(entries):
            counts["entries"] += 1
            request = entry.get("request") if isinstance(entry, dict) and isinstance(entry.get("request"), dict) else {}
            parts = urlsplit(str(request.get("url") or ""))
            host = (parts.hostname or "").lower()
            if not host or not _project_host(host, project, settings):
                counts["skipped_other_hosts"] += 1
                continue
            if _host_in(host, settings["ignore_hosts"]) or any(p.search(parts.path) for p in settings["ignore_paths"]):
                counts["excepted_entries"] += 1
                continue
            counts["checked_entries"] += 1
            found, url = _check_entry(entry, settings)
            method = str(request.get("method") or "GET").upper()
            for finding in found:
                raw.append({**finding, "host": host, "method": method, "file": rel, "entry": index, "line": None,
                            "url": url, "case": case, "platform": platform,
                            "evidence": f"{rel} entries[{index}] {method} {url}"})
    payloads = _find(run_dir, settings["payload_globs"])
    for rel in payloads:
        text = (run_dir / rel).read_text(encoding="utf-8", errors="replace")[:settings["max_body_chars"]]
        case, platform = _case_platform(rel)
        name = re.sub(r"\d+", "#", CASE_ID.sub("L-*", PurePosixPath(rel).name))
        for kind, line, excerpt in _stack_traces(text, settings["stack_trace_patterns"]):
            raw.append({"check": "stack_trace_in_response", "kind": kind, "host": None, "method": None, "file": rel,
                        "entry": None, "line": line, "url": None, "case": case, "platform": platform,
                        "detail": f"{'SQL error' if kind == 'sql' else kind + ' stack trace'} in a saved API response",
                        "excerpt": excerpt, "evidence": f"{rel}:{line}",
                        "fingerprint": _fingerprint("traffic", "stack_trace_in_response", kind, "payload", name)})
    findings, summary = _finish("traffic", raw, settings, rejected_path)
    return {
        "schema_version": 1,
        "check": "traffic",
        "hosts": project,
        "files": files,
        "findings": findings,
        "counts": {"har_files": len(files), "entries": counts["entries"], "checked_entries": counts["checked_entries"],
                   "skipped_other_hosts": counts["skipped_other_hosts"], "excepted_entries": counts["excepted_entries"],
                   "payload_files": len(payloads), **summary},
        "notes": sorted(notes),
    }


def _strip_prefix(line: str) -> str:
    """The log message without the timestamp and process columns (they change every run)."""
    match = LOGCAT.match(line)
    if match:
        return f"{match.group(2)} {line[match.end():]}"
    match = IOS_PREFIX.match(line)
    return line[match.end():] if match else line.strip()


def _session_app_id(run_dir: Path) -> str | None:
    try:
        return json.loads((run_dir / "device-session-android.json").read_text(encoding="utf-8"))["build"]["app_id"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _app_pids(lines: list[str], app_id: str | None, tags: list[str]) -> set[str]:
    """Process IDs of the app in logcat lines: ActivityManager `Start proc <pid>:<app_id>`, the crash buffer's
    `Process: <app_id>, PID: <pid>`, and lines written under the app's own tags (Flutter, React Native)."""
    tag = re.compile(rf"(?:{'|'.join(re.escape(t) for t in tags)})\s*:", re.I) if tags else None
    named = [re.compile(rf"Start proc (\d+):{re.escape(app_id)}(?=[/:\s]|$)"),
             re.compile(rf"Process: {re.escape(app_id)}, PID: (\d+)")] if app_id else []
    pids = set()
    for line in lines:
        match = LOGCAT.match(line)
        if not match:
            continue
        rest = line[match.end():]
        if tag and tag.match(rest):
            pids.add(match.group(1))
        for pattern in named:
            found = pattern.search(rest)
            if found:
                pids.add(found.group(1))
    return pids


def _log_detectors(settings: dict) -> list[tuple[str, str, re.Pattern, int]]:
    """(check, kind, pattern, value group) in priority order: an earlier detector wins an overlapping span."""
    detectors = [("secret_in_log", "private_key", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"), 0)]
    passwords = "|".join(_field_regex(n) for n in settings["password_fields"])
    if passwords:
        detectors += [("secret_in_log", "password", re.compile(rf"(?i)\"[\w-]*?(?:{passwords})\"\s*:\s*\"([^\"]*)\""), 1),
                      ("secret_in_log", "password",
                       re.compile(rf"(?i)\b[\w-]*?(?:{passwords})['\"]?\s*[:=]\s*['\"]?([^\s,;&'\"}}\])]+)"), 1)]
    fields = "|".join(_field_regex(n) for n in settings["secret_fields"])
    if fields:
        detectors.append(("secret_in_log", "field",
                          re.compile(rf"(?i)\b[\w-]*?({fields})['\"]?\s*[:=]\s*['\"]?([A-Za-z0-9._~+/=-]{{8,}})"), 2))
    detectors += [("secret_in_log", "bearer", re.compile(r"(?i)\bbearer\s+([A-Za-z0-9._~+/=-]{16,})"), 1),
                  ("secret_in_log", "basic_auth", re.compile(r"(?i)\bbasic\s+([A-Za-z0-9+/]{16,}={0,2})"), 1),
                  ("secret_in_log", "jwt", JWT, 0)]
    detectors += [("secret_in_log", f"api_key:{name}", pattern, 0) for name, pattern in settings["api_key_patterns"].items()]
    detectors += [("card_number_in_log", "card", sanitize.CARD, 0), ("personal_data_in_log", "email", sanitize.EMAIL, 0),
                  ("personal_data_in_log", "phone", PHONE_KEY, 1), ("personal_data_in_log", "phone", PHONE_INTL, 0)]
    return detectors


def _scan_line(message: str, detectors, settings: dict) -> list[tuple[int, int, str, str, str]]:
    """Accepted (start, end, check, kind, value) spans of one log message, without overlaps."""
    accepted: list[tuple[int, int, str, str, str]] = []
    for check, kind, pattern, group in detectors:
        for match in pattern.finditer(message):
            value = match.group(group).rstrip(" -")
            start = match.start(group)
            end = start + len(value)
            name = kind
            if kind == "field":
                name = f"field:{_norm_param(match.group(1))}"
            if _is_placeholder(value):
                continue
            if kind == "password" and len(value) < settings["min_secret_length"]:
                continue
            if kind == "card" and not _card(value):
                continue
            if kind == "email" and not _email_ok(value.split("@")[0], match.group(1), settings["ignore_email_domains"]):
                continue
            if kind == "phone" and not _phone_digits(value):
                continue
            if any(start < e and s < end for s, e, *_ in accepted):
                continue
            accepted.append((start, end, check, name, value))
    return sorted(accepted)


def _context(text: str) -> str:
    """Sanitized text around a masked value; a trailing `Bearer ` stays, or the sanitizer would take it for a value."""
    keyword = re.search(r"(?i)\b(?:bearer|basic)\s*$", text)
    return sanitize.sanitize(text[:keyword.start()]) + keyword.group(0) if keyword else sanitize.sanitize(text)


def _masked_excerpt(message: str, spans, limit: int = 200) -> str:
    pieces, position, first = [], 0, None
    for start, end, _check, _kind, value in spans:
        pieces.append(_context(message[position:start]))
        if first is None:
            first = sum(len(p) for p in pieces)
        pieces.append(mask(value))
        position = end
    pieces.append(_context(message[position:]))
    text = " ".join("".join(pieces).split())
    begin = max(0, (first or 0) - 80)
    return ("…" if begin else "") + _clip(text[begin:], limit)


def _detail(kind: str) -> str:
    if kind.startswith("field:"):
        return f"value of `{kind[6:]}`"
    if kind.startswith("api_key:"):
        return f"API key ({kind[8:]})"
    return DETAILS[kind]


def run_logs(run_dir: Path, config: dict | None = None, rejected_path: Path | None = None) -> dict:
    """Secret and personal data checks of the application logs collected per case."""
    run_dir = Path(run_dir)
    if not run_dir.is_dir():
        raise HarnessError(f"run folder not found: {run_dir}")
    settings = _log_settings(config)
    detectors = _log_detectors(settings)
    app_id = _session_app_id(run_dir)
    notes: list[str] = []
    raw, files, counts = [], [], Counter()
    contents = {rel: (run_dir / rel).read_text(encoding="utf-8", errors="replace").splitlines()
                for rel in _find(run_dir, settings["globs"])}
    folders: dict[str, list[str]] = {}
    for rel, lines in contents.items():
        folders.setdefault(PurePosixPath(rel).parent.as_posix(), []).extend(lines)
    pids = {folder: _app_pids(lines, app_id, settings["app_tags"]) for folder, lines in folders.items()}
    for rel, lines in contents.items():
        case, platform = _case_platform(rel)
        logcat = settings["app_only"] and any(LOGCAT.match(line) for line in lines[:200] + lines[-200:])
        app = pids[PurePosixPath(rel).parent.as_posix()] if logcat else set()
        if logcat and not app:
            notes.append(f"{rel}: the app's process was not identified (no Start proc line, crash Process: line or app "
                         f"tag); every line was checked")
        checked = 0
        for number, line in enumerate(lines, 1):
            if app:
                match = LOGCAT.match(line)
                if not match or match.group(1) not in app:
                    counts["skipped_lines"] += 1
                    continue
            if any(p.search(line) for p in settings["ignore_lines"]):
                counts["skipped_lines"] += 1
                continue
            checked += 1
            message = _strip_prefix(line[:settings["max_line_chars"]])
            spans = _scan_line(message, detectors, settings)
            if not spans:
                continue
            excerpt = _masked_excerpt(message, spans)
            seen = set()
            for start, _end, check, kind, _value in spans:
                if (check, kind) in seen:
                    continue
                seen.add((check, kind))
                lead = re.sub(r"[0-9a-fA-F]{6,}|\d+", "#", " ".join(_masked_excerpt(message[:start], []).split()))[-48:]
                raw.append({"check": check, "kind": kind, "file": rel, "line": number, "case": case, "platform": platform,
                            "detail": f"{_detail(kind)} in a log line", "evidence": f"{rel}:{number}", "excerpt": excerpt,
                            "fingerprint": _fingerprint("logs", check, kind, f"{lead}<{kind}>")})
        counts["lines"] += len(lines)
        counts["checked_lines"] += checked
        files.append({"file": rel, "lines": len(lines), "checked_lines": checked})
    findings, summary = _finish("logs", raw, settings, rejected_path)
    return {
        "schema_version": 1,
        "check": "logs",
        "files": files,
        "findings": findings,
        "counts": {"log_files": len(files), "lines": counts["lines"], "checked_lines": counts["checked_lines"],
                   "skipped_lines": counts["skipped_lines"], **summary},
        "notes": sorted(notes),
    }


# --- report ---

def _md(text: str) -> str:
    return " ".join(str(text).split()).replace("|", "\\|")


def _code(text: str) -> str:
    return "`" + _md(text).replace("`", "'") + "`"


def _severities(counts: dict) -> str:
    return ", ".join(f"{s} {n}" for s, n in counts["by_severity"].items()) or "none"


def _notes(notes: list[str]) -> list[str]:
    return ["", "### Notes", ""] + [f"- {_md(note)}" for note in notes] if notes else []


def _seen(finding: dict) -> str:
    cases = ", ".join(finding["cases"])
    return f"{finding['occurrences']}" + (f" ({cases})" if cases else "")


def render_localization_section(result: dict) -> str:
    counts = result["counts"]
    lines = [
        "## Localization",
        "",
        "Static checks of the application's localization files (discovery and static mode).",
        "",
        f"Catalogs: {counts['catalogs']}; files: {counts['files']}; findings: {counts['findings']} ({_severities(counts)}); "
        f"suppressed as rejected: {counts['suppressed']}.",
        "",
    ]
    if result["findings"]:
        lines += ["| Check | Severity | File | Language | Key | Detail |", "| --- | --- | --- | --- | --- | --- |"]
        lines += [f"| {f['check']} | {f['severity']} | `{_md(f['file'])}` | {_md(f['language'])} | `{_md(f['key'])}` | "
                  f"{_md(f['detail'])} |" for f in result["findings"]]
    else:
        lines.append("No findings.")
    return "\n".join(lines + _notes(result["notes"])) + "\n"


def render_traffic_section(result: dict) -> str:
    counts = result["counts"]
    hosts = ", ".join(f"`{h}`" for h in result["hosts"]) or "none"
    lines = [
        "## Traffic",
        "",
        f"Proxyman flow exports (HAR) of the project hosts ({hosts}) and saved API responses. HAR files: "
        f"{counts['har_files']}; entries: {counts['entries']} (checked {counts['checked_entries']}, other hosts skipped "
        f"{counts['skipped_other_hosts']}, excepted {counts['excepted_entries']}); "
        f"payload files: {counts['payload_files']}; "
        f"findings: {counts['findings']} ({_severities(counts)}); suppressed as rejected: {counts['suppressed']}.",
        "",
    ]
    if result["findings"]:
        lines += ["| Check | Severity | Evidence | Detail | Excerpt | Seen | Fingerprint |",
                  "| --- | --- | --- | --- | --- | --- | --- |"]
        for f in result["findings"]:
            evidence = (f"{_code(f['file'])} entries[{f['entry']}] {_code(f['method'] + ' ' + f['url'])}"
                        if f["entry"] is not None else _code(f["evidence"]))
            lines.append(f"| {f['check']} | {f['severity']} | {evidence} | {_md(f['detail'])} | {_code(f['excerpt'])} | "
                         f"{_seen(f)} | `{f['fingerprint']}` |")
    else:
        lines.append("No findings.")
    return "\n".join(lines + _notes(result["notes"])) + "\n"


def render_logs_section(result: dict) -> str:
    counts = result["counts"]
    lines = [
        "## Application logs",
        "",
        f"Log files: {counts['log_files']}; lines: {counts['lines']} (checked {counts['checked_lines']}, other processes "
        f"or excepted {counts['skipped_lines']}); findings: {counts['findings']} ({_severities(counts)}); suppressed as "
        f"rejected: {counts['suppressed']}.",
        "",
    ]
    if result["findings"]:
        lines += ["| Check | Severity | Evidence | Detail | Excerpt | Seen | Fingerprint |",
                  "| --- | --- | --- | --- | --- | --- | --- |"]
        lines += [f"| {f['check']} | {f['severity']} | {_code(f['evidence'])} | {_md(f['detail'])} | "
                  f"{_code(f['excerpt'])} | "
                  f"{_seen(f)} | `{f['fingerprint']}` |" for f in result["findings"]]
    else:
        lines.append("No findings.")
    return "\n".join(lines + _notes(result["notes"])) + "\n"


def compose_report(sections: dict[str, str]) -> str:
    parts = ["# Passive findings", "", INTRO, ""]
    for key in [*FAMILY_ORDER, *sorted(set(sections) - set(FAMILY_ORDER))]:
        if key in sections:
            parts += [f"<!-- passive:{key} -->", sections[key].strip("\n"), f"<!-- /passive:{key} -->", ""]
    return "\n".join(parts)


def render_markdown(result: dict) -> str:
    """The localization result as a whole report (the localization command on a new file)."""
    return compose_report({"localization": render_localization_section(result)})


def read_sections(path: Path) -> dict[str, str]:
    """Sections of an existing report; a report written before the sections existed (localization only) becomes the
    localization section, anything else is kept as `previous`."""
    path = Path(path)
    if not path.is_file():
        return {}
    text = path.read_text(encoding="utf-8")
    found = {m.group(1): m.group(2) for m in SECTION.finditer(text)}
    if found or not text.strip():
        return found
    if text.startswith("# Passive findings") and LEGACY_INTRO in text:
        body = [line for line in text.split("\n")[1:] if not line.startswith(LEGACY_INTRO)]
        return {"localization": "## Localization\n\n" + re.sub(r"(?m)^## ", "### ", "\n".join(body)).strip("\n")}
    return {"previous": text.strip("\n")}


def write_sections(path: Path, sections: dict[str, str]) -> Path:
    """Replace the given sections of the report and keep the others; the same input gives the same file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    merged = read_sections(path)
    merged.update({key: text.strip("\n") for key, text in sections.items()})
    write_text_atomic(path, compose_report(merged), 0o644)
    return path


def project_hosts(root: Path = ROOT) -> list[str]:
    """The project's hosts as the collector exports them (profile env_dependencies check URLs, api/web allowed_hosts)."""
    from scripts.collect_artifacts import _hosts
    return _hosts(profile_mod.load(Path(root), require_project=False))


def load_config(root: Path = ROOT, path: Path | None = None) -> dict | None:
    """config/passive-checks.json of the project; None when the project has none (the defaults apply)."""
    if path is not None:
        if not Path(path).is_file():
            raise HarnessError(f"config file not found: {path}")
        return read_json(path)
    default = Path(root) / CONFIG
    return read_json(default) if default.is_file() else None


def run_all(run_dir: Path, root: Path = ROOT, out: Path | None = None) -> dict:
    """Traffic and log checks of a run (after every batch): passive-findings.md in the run folder, localization kept."""
    run_dir, root = Path(run_dir), Path(root)
    if not run_dir.is_dir():
        raise HarnessError(f"run folder not found: {run_dir}")
    config = load_config(root)
    rejected = root / REJECTED
    traffic = run_traffic(run_dir, config, project_hosts(root), rejected)
    logs = run_logs(run_dir, config, rejected)
    target = write_sections(Path(out) if out else run_dir / REPORT,
                            {"traffic": render_traffic_section(traffic), "logs": render_logs_section(logs)})
    both = traffic["findings"] + logs["findings"]
    return {
        "schema_version": 1,
        "check": "run",
        "out": str(target),
        "traffic": traffic,
        "logs": logs,
        "counts": {"findings": len(both),
                   "by_severity": {s: n for s in SEVERITY_ORDER if (n := sum(1 for f in both if f["severity"] == s))},
                   "suppressed": traffic["counts"]["suppressed"] + logs["counts"]["suppressed"]},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    loc = commands.add_parser("localization", help="Check localization files of the application repository")
    loc.add_argument("--repo", required=True, type=Path)
    loc.add_argument("--config", type=Path, help="config/passive-checks.json of the deployment")
    loc.add_argument("--rejected", type=Path, help="docs/rejected-findings.jsonl")
    loc.add_argument("--out", type=Path, help="Markdown report path (default passive-findings.md unless --json)")
    loc.add_argument("--json", action="store_true", help="Print the result as JSON")
    for name, text in (("traffic", "Check the run's Proxyman HAR exports of the project hosts"),
                       ("logs", "Check the run's application logs"),
                       ("run", "Traffic and log checks after a batch: passive-findings.md in the run folder")):
        sub = commands.add_parser(name, help=text)
        sub.add_argument("--run", required=True, type=Path, dest="run_dir", help="run folder")
        sub.add_argument("--root", type=Path, default=ROOT,
                         help="harness root: profile hosts, config/passive-checks.json, docs/rejected-findings.jsonl")
        if name != "run":
            sub.add_argument("--config", type=Path, help="default: config/passive-checks.json of the root, if present")
            sub.add_argument("--rejected", type=Path, help="default: docs/rejected-findings.jsonl of the root")
        if name == "traffic":
            sub.add_argument("--host", action="append", dest="hosts", help="project host (default: from the profile)")
        sub.add_argument("--out", type=Path, help="Markdown report (default <run>/passive-findings.md unless --json)")
        sub.add_argument("--json", action="store_true", help="Print the result as JSON")
    args = parser.parse_args(argv)
    try:
        if args.command == "localization":
            config = load_config(path=args.config) if args.config else None
            result = run_localization(args.repo, config, args.rejected)
            out, section = args.out or (None if args.json else Path("passive-findings.md")), render_localization_section
        elif args.command == "run":
            result = run_all(args.run_dir, args.root, args.out)
            out, section = None, None
        else:
            config = load_config(args.root, args.config)
            rejected = args.rejected or Path(args.root) / REJECTED
            if args.command == "traffic":
                result = run_traffic(args.run_dir, config, args.hosts or project_hosts(args.root), rejected)
                section = render_traffic_section
            else:
                result = run_logs(args.run_dir, config, rejected)
                section = render_logs_section
            out = args.out or (None if args.json else Path(args.run_dir) / REPORT)
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    if out:
        write_sections(out, {args.command: section(result)})
    print(json.dumps(result, ensure_ascii=False) if args.json else str(out or result["out"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
