"""Reverse dependencies for the code map (discovery step 6).

A model only names which components are shared; this script computes from imports which files, modules
and screens use them. It builds a file-level import graph of the application repository from
`git ls-files` (os.walk when the folder is not a git repository) for Dart, TypeScript/JavaScript,
Kotlin/Java and Python. External packages are ignored. Swift has no file-level imports and is reported
as unsupported.

Usage: python3 scripts/code_deps.py scan --repo PATH [--out graph.json]
       python3 scripts/code_deps.py impact (--repo PATH | --graph graph.json) --component PATH [--component ...]
                                           [--rules '["^lib/features/([^/]+)/"]']
"""
from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path, PurePosixPath

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.common import HarnessError, read_json, write_json_atomic  # noqa: E402

SCHEMA_VERSION = 1
MAX_SOURCE_BYTES = 2 * 1024 * 1024
LANGUAGES = {".dart": "dart", ".ts": "typescript", ".tsx": "typescript", ".mts": "typescript", ".cts": "typescript",
             ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
             ".kt": "kotlin", ".java": "java", ".py": "python", ".swift": "swift"}
SKIP_DIRS = frozenset({"build", "node_modules", "Pods", "DerivedData", "dist", "__pycache__"})
TS_EXTENSIONS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
SWIFT_REASON = "Swift has no file-level imports (module imports only); file dependencies need a symbol index"
LIMITATIONS = {
    "kotlin": "Kotlin/Java: same-package references need no import and are not resolved; a wildcard import links "
              "every file of that package",
    "typescript": "TypeScript/JavaScript: relative imports and root tsconfig/jsconfig `paths`/`baseUrl` aliases are "
                  "resolved; bundler aliases and package exports are not",
    "python": "Python: imports resolve against the repository root and src/; dynamic imports are not seen",
    "dart": "Dart: package: imports resolve to packages of this repository (pubspec.yaml name); others are external",
}
DEFAULT_RULES = [
    r"^lib/features/([^/]+)/",
    r"^lib/modules/([^/]+)/",
    r"^lib/src/features/([^/]+)/",
    r"^lib/screens/([^/.]+)",
    r"^(?:app|features?)/src/main/(?:java|kotlin)/(?:[^/]+/)*?(?:features?|modules?|screens?|ui)/([^/]+)/",
    r"^features?/([^/]+)/src/",
    r"^(?:app|features?)/src/main/(?:java|kotlin)/(?:[^/]+/){3}([^/]+)/",
    r"^src/(?:features|pages|screens|modules)/([^/]+)/",
]

DART_DIRECTIVE = re.compile(r"""^[ \t]*(?:import|export|part)[ \t]+(['"])(.+?)\1([^;]*);""", re.M)
DART_CONDITIONAL = re.compile(r"""\bif\s*\([^)]*\)\s*(['"])(.+?)\1""")
TS_PATTERNS = (
    re.compile(r"""\b(?:import|export)\b[^;'"`]*?\bfrom\s*(['"])([^'"\n]+)\1"""),
    re.compile(r"""^[ \t]*import\s*(['"])([^'"\n]+)\1""", re.M),
    re.compile(r"""\b(?:require|import)\s*\(\s*(['"])([^'"\n]+)\1\s*\)"""),
)
JSONC = re.compile(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', re.S)
JVM_PACKAGE = re.compile(r"^[ \t]*package[ \t]+([\w.]+)", re.M)
JVM_IMPORT = re.compile(r"^[ \t]*import[ \t]+(?:static[ \t]+)?([\w.]+?)(\.\*)?(?:[ \t]+as[ \t]+\w+)?[ \t]*;?[ \t]*(?://.*)?$",
                        re.M)
KOTLIN_DECLARATION = re.compile(
    r"^(?:(?:public|internal|private|protected|open|abstract|sealed|data|enum|annotation|inline|value|fun|const|"
    r"suspend|operator|infix|tailrec|external|expect|actual)\s+)*(?:class|interface|object|typealias|fun|val|var)\s+"
    r"(?:<[^>]*>\s*)?(?:[\w.]+\.)?(\w+)", re.M)
JAVA_DECLARATION = re.compile(
    r"^(?:(?:public|protected|private|abstract|final|static|sealed|non-sealed|strictfp)\s+)*"
    r"(?:class|interface|enum|record|@interface)\s+(\w+)", re.M)
PY_IMPORT = re.compile(r"^[ \t]*import[ \t]+([\w.]+(?:[ \t]+as[ \t]+\w+)?(?:[ \t]*,[ \t]*[\w.]+(?:[ \t]+as[ \t]+\w+)?)*)", re.M)
PY_FROM = re.compile(r"^[ \t]*from[ \t]+(\.*)([\w.]*)[ \t]+import[ \t]+(\([^)]*\)|[^\n]+)", re.M)
SCREEN_DIR = re.compile(r"(?i)^(?:screens?|pages?|views?)$")
SCREEN_NAME = re.compile(r"(?:^|[_\-.])(?i:screen|page|view)s?(?![_\-.]?(?i:model))(?=$|[_\-.])"
                         r"|(?:Screen|Page|View)s?(?!Model)(?=$|[A-Z_\-.])")


# --- file listing ---

def _skipped(rel: str) -> bool:
    return any(part.startswith(".") or part in SKIP_DIRS for part in PurePosixPath(rel).parts[:-1])


def list_files(repo: Path) -> tuple[list[str], str]:
    """Repository files (tracked plus untracked, not ignored) and the listing method."""
    try:
        proc = subprocess.run(["git", "-C", str(repo), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                              capture_output=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        proc = None
    if proc is not None and proc.returncode == 0:
        names = {name for name in proc.stdout.decode("utf-8", errors="replace").split("\0") if name}
        return sorted(n for n in names if not _skipped(n) and (repo / n).is_file()), "git ls-files"
    found = []
    for folder, dirnames, filenames in os.walk(repo):
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS]
        found += [(Path(folder) / name).relative_to(repo).as_posix() for name in filenames]
    return sorted(found), "os.walk"


# --- resolvers ---

def _dart_packages(files: list[str], read) -> dict[str, str]:
    packages = {}
    for rel in files:
        if PurePosixPath(rel).name == "pubspec.yaml":
            match = re.search(r"(?m)^name:\s*['\"]?([A-Za-z0-9_]+)", read(rel))
            if match:
                packages.setdefault(match.group(1), PurePosixPath(rel).parent.as_posix())
    return packages


def _dart_imports(source: str, text: str, files: set[str], packages: dict[str, str]) -> set[str]:
    targets = set()
    for match in DART_DIRECTIVE.finditer(text):
        uris = [match.group(2)] + [m.group(2) for m in DART_CONDITIONAL.finditer(match.group(3))]
        for uri in uris:
            if uri.startswith("package:"):
                name, _, rest = uri[len("package:"):].partition("/")
                if name not in packages:
                    continue
                target = posixpath.normpath(posixpath.join(packages[name], "lib", rest))
            elif ":" in uri.split("/")[0]:
                continue
            else:
                target = posixpath.normpath(posixpath.join(posixpath.dirname(source), uri))
            if target in files:
                targets.add(target)
    return targets


def _ts_file(base: str, files: set[str]) -> str | None:
    if base in files:
        return base
    stem = base.rsplit(".", 1)[0] if base.endswith((".js", ".jsx", ".mjs", ".cjs")) else base
    for candidate in [stem + ext for ext in TS_EXTENSIONS] + [f"{base}/index{ext}" for ext in TS_EXTENSIONS]:
        if candidate in files:
            return candidate
    return None


def _ts_aliases(files: set[str], read, limitations: list[str]) -> list[tuple[str, list[str]]]:
    for name in ("tsconfig.json", "jsconfig.json"):
        if name not in files:
            continue
        text = re.sub(r",(\s*[}\]])", r"\1", JSONC.sub(lambda m: m.group(1) or "", read(name)))
        try:
            options = (json.loads(text) or {}).get("compilerOptions") or {}
        except (ValueError, AttributeError):
            limitations.append(f"{name}: could not be parsed; path aliases are not resolved")
            return []
        base = options.get("baseUrl") or "."
        aliases = [(pattern, [posixpath.normpath(posixpath.join(base, t)) for t in targets])
                   for pattern, targets in (options.get("paths") or {}).items() if isinstance(targets, list)]
        if options.get("baseUrl"):
            aliases.append(("*", [posixpath.normpath(posixpath.join(base, "*"))]))
        return sorted(aliases, key=lambda item: (-len(item[0].split("*")[0]), item[0]))
    return []


def _ts_imports(source: str, text: str, files: set[str], aliases) -> set[str]:
    targets = set()
    for pattern in TS_PATTERNS:
        for match in pattern.finditer(text):
            spec = match.group(2)
            hit = None
            if spec.startswith("."):
                hit = _ts_file(posixpath.normpath(posixpath.join(posixpath.dirname(source), spec)), files)
            else:
                for alias, replacements in aliases:
                    prefix, star, suffix = alias.partition("*")
                    if star and spec.startswith(prefix) and spec.endswith(suffix) and len(spec) >= len(prefix + suffix):
                        middle = spec[len(prefix):len(spec) - len(suffix)]
                    elif not star and spec == alias:
                        middle = ""
                    else:
                        continue
                    hit = next((h for r in replacements if (h := _ts_file(r.replace("*", middle), files))), None)
                    if hit:
                        break
            if hit:
                targets.add(hit)
    return targets


def _path_package(rel: str) -> str | None:
    match = re.search(r"(?:^|/)src/[^/]+/(?:java|kotlin)/(.+)$", rel)
    if not match:
        return None
    return posixpath.dirname(match.group(1)).replace("/", ".")


def _jvm_index(sources: list[str], read) -> tuple[dict[str, str], dict[str, list[str]]]:
    names: dict[str, str] = {}
    packages: dict[str, list[str]] = {}
    for rel in sources:
        text = read(rel)
        declared = JVM_PACKAGE.search(text)
        package = declared.group(1) if declared else (_path_package(rel) or "")
        packages.setdefault(package, []).append(rel)
        pattern = KOTLIN_DECLARATION if rel.endswith(".kt") else JAVA_DECLARATION
        stem = PurePosixPath(rel).stem
        for name in [stem] + pattern.findall(text):
            names.setdefault(f"{package}.{name}" if package else name, rel)
        by_path = _path_package(rel)
        if by_path is not None:
            names.setdefault(f"{by_path}.{stem}" if by_path else stem, rel)
    return names, packages


def _jvm_imports(text: str, names: dict[str, str], packages: dict[str, list[str]]) -> set[str]:
    targets: set[str] = set()
    for match in JVM_IMPORT.finditer(text):
        name, wildcard = match.group(1), match.group(2)
        if wildcard:
            targets.update(packages.get(name, []))
        parts = name.split(".")
        for end in range(len(parts), 1, -1):
            candidate = ".".join(parts[:end])
            if candidate in names:
                targets.add(names[candidate])
                break
    return targets


def _py_file(path: str, files: set[str]) -> str | None:
    for candidate in (path + ".py", posixpath.join(path, "__init__.py")):
        if candidate in files:
            return candidate
    return None


def _py_module(dotted: str, roots: list[str], files: set[str], fallback: bool = True) -> str | None:
    """The module file for a dotted name; with fallback, the deepest importable parent package."""
    parts = dotted.split(".")
    for end in range(len(parts), 0 if fallback else len(parts) - 1, -1):
        for root in roots:
            hit = _py_file(posixpath.join(root, *parts[:end]), files)
            if hit:
                return hit
    return None


def _py_imports(source: str, text: str, files: set[str], roots: list[str]) -> set[str]:
    targets = set()
    for match in PY_IMPORT.finditer(text):
        for item in match.group(1).split(","):
            hit = _py_module(item.split()[0], roots, files)
            if hit:
                targets.add(hit)
    for match in PY_FROM.finditer(text):
        dots, module, names_text = match.groups()
        names = [n.split()[0] for n in re.sub(r"#[^\n]*", "", names_text).strip("()").replace("\n", " ").split(",")
                 if n.split() and n.split()[0] not in ("*", "\\")]
        if dots:
            base = posixpath.dirname(source)
            for _ in range(len(dots) - 1):
                base = posixpath.dirname(base)
            base = posixpath.join(base, *module.split(".")) if module else base
            hits = [_py_file(posixpath.join(base, name), files) for name in names]
            found = [h for h in hits if h] or [h for h in [_py_file(base, files)] if h]
        else:
            submodules = [_py_module(f"{module}.{name}", roots, files, fallback=False) for name in names]
            found = [h for h in submodules if h] or [h for h in [_py_module(module, roots, files)] if h]
        targets.update(found)
    return targets


# --- graph ---

def scan(repo: Path) -> dict:
    """File-level import graph: {"files", "imports": {file: [imported repo files]}, "unsupported", ...}."""
    repo = Path(repo)
    if not repo.is_dir():
        raise HarnessError(f"repository folder not found: {repo}")
    all_files, method = list_files(repo)
    file_set = set(all_files)
    cache: dict[str, str] = {}

    def read(rel: str) -> str:
        if rel not in cache:
            cache[rel] = (repo / rel).read_text(encoding="utf-8", errors="replace")
        return cache[rel]

    sources, unsupported = [], []
    for rel in all_files:
        language = LANGUAGES.get(PurePosixPath(rel).suffix.lower())
        if language == "swift":
            unsupported.append({"file": rel, "reason": SWIFT_REASON})
        elif language and (repo / rel).stat().st_size > MAX_SOURCE_BYTES:
            unsupported.append({"file": rel, "reason": "larger than 2 MB (generated or minified?); not parsed"})
        elif language:
            sources.append((rel, language))
    languages = Counter(language for _, language in sources)
    limitations: list[str] = []
    packages = _dart_packages(all_files, read) if languages["dart"] else {}
    aliases = _ts_aliases(file_set, read, limitations) if languages["typescript"] or languages["javascript"] else []
    jvm = [rel for rel, language in sources if language in ("kotlin", "java")]
    names, jvm_packages = _jvm_index(jvm, read) if jvm else ({}, {})
    roots = [""] + (["src"] if any(f.startswith("src/") for f in all_files) else [])
    imports: dict[str, list[str]] = {}
    for rel, language in sources:
        text = read(rel)
        if language == "dart":
            targets = _dart_imports(rel, text, file_set, packages)
        elif language in ("typescript", "javascript"):
            targets = _ts_imports(rel, text, file_set, aliases)
        elif language in ("kotlin", "java"):
            targets = _jvm_imports(text, names, jvm_packages)
        else:
            targets = _py_imports(rel, text, file_set, roots)
        imports[rel] = sorted(targets - {rel})
    for language, key in (("dart", "dart"), ("typescript", "typescript"), ("javascript", "typescript"),
                          ("kotlin", "kotlin"), ("java", "kotlin"), ("python", "python")):
        if languages[language] and LIMITATIONS[key] not in limitations:
            limitations.append(LIMITATIONS[key])
    swift = sum(1 for item in unsupported if item["reason"] == SWIFT_REASON)
    if swift:
        limitations.append(f"{swift} Swift file(s) are not in the graph: {SWIFT_REASON}")
    return {
        "schema_version": SCHEMA_VERSION,
        "listing": method,
        "files": sorted(imports),
        "imports": {rel: imports[rel] for rel in sorted(imports)},
        "dart_packages": dict(sorted(packages.items())),
        "unsupported": unsupported,
        "limitations": limitations,
        "stats": {"files": len(imports), "edges": sum(len(t) for t in imports.values()),
                  "by_language": dict(sorted(languages.items())), "unsupported": len(unsupported)},
    }


def _imports_of(graph: dict) -> dict[str, list[str]]:
    return graph["imports"] if isinstance(graph.get("imports"), dict) else graph


def reverse(graph: dict) -> dict[str, list[str]]:
    """file -> sorted list of files importing it (every file of the graph is a key)."""
    importers: dict[str, set[str]] = {}
    for source, targets in _imports_of(graph).items():
        importers.setdefault(source, set())
        for target in targets:
            importers.setdefault(target, set()).add(source)
    return {rel: sorted(importers[rel]) for rel in sorted(importers)}


def _closure(reversed_graph: dict[str, list[str]], targets: list[str]) -> set[str]:
    seen: set[str] = set()
    queue = [i for t in targets for i in reversed_graph.get(t, [])]
    while queue:
        current = queue.pop()
        if current in seen or current in targets:
            continue
        seen.add(current)
        queue.extend(reversed_graph.get(current, []))
    return seen


def dependents(graph: dict, target: str, transitive: bool = True) -> list[str]:
    reversed_graph = reverse(graph)
    if not transitive:
        return [rel for rel in reversed_graph.get(target, []) if rel != target]
    return sorted(_closure(reversed_graph, [target]))


def _rules(rules) -> list[re.Pattern]:
    if rules is None:
        rules = DEFAULT_RULES
    if not isinstance(rules, list) or not all(isinstance(rule, str) for rule in rules):
        raise HarnessError("module rules must be a JSON list of regex strings")
    compiled = []
    for rule in rules:
        try:
            pattern = re.compile(rule)
        except re.error as exc:
            raise HarnessError(f"invalid module rule {rule!r}: {exc}") from None
        if pattern.groups != 1:
            raise HarnessError(f"module rule {rule!r} needs exactly one capture group naming the module")
        compiled.append(pattern)
    return compiled


def module_of(path: str, rules=None) -> str:
    """The module a file belongs to: the first matching rule's group, else the first two folder levels."""
    for pattern in rules if rules and isinstance(rules[0], re.Pattern) else _rules(rules):
        match = pattern.search(path)
        if match:
            return match.group(1)
    parts = PurePosixPath(path).parent.parts[:2]
    return "/".join(parts) if parts else "."


def is_screen(path: str) -> bool:
    """A screen-like file: a screens/pages/views folder, or screen/page/view in the file name (not a view model)."""
    pure = PurePosixPath(path)
    name = pure.name[:-len(pure.suffix)] if pure.suffix else pure.name
    return any(SCREEN_DIR.match(part) for part in pure.parts[:-1]) or bool(SCREEN_NAME.search(name))


def impact(repo_or_graph, components: list[str], rules=None) -> dict:
    """For each component (a file or a folder prefix): importers, transitive dependents, modules and screens."""
    graph = repo_or_graph if isinstance(repo_or_graph, dict) else scan(Path(repo_or_graph))
    compiled = _rules(rules)
    reversed_graph = reverse(graph)
    unsupported = {item["file"] for item in graph.get("unsupported", [])}
    results = []
    for component in components:
        prefix = component.strip().removeprefix("./").rstrip("/")

        def within(rel: str) -> bool:
            return bool(prefix) and (rel == prefix or rel.startswith(prefix + "/"))

        matched = sorted(rel for rel in reversed_graph if within(rel))
        direct = sorted({i for t in matched for i in reversed_graph.get(t, [])} - set(matched))
        transitive = sorted(_closure(reversed_graph, matched))
        screens = [rel for rel in transitive if is_screen(rel)]
        modules = sorted({module_of(rel, compiled) for rel in transitive})
        item = {"component": prefix, "matched_files": matched, "direct_importers": direct,
                "transitive_dependents": transitive, "modules": modules, "screens": screens,
                "counts": {"matched_files": len(matched), "direct_importers": len(direct),
                           "transitive_dependents": len(transitive), "modules": len(modules), "screens": len(screens)}}
        if not matched:
            item["note"] = ("only unsupported files (Swift or oversized) match; they are not in the import graph"
                            if any(within(rel) for rel in unsupported)
                            else "no scanned source file matches this path")
        results.append(item)
    return {"schema_version": SCHEMA_VERSION, "components": results, "limitations": graph.get("limitations", [])}


def _load_rules(value: str | None):
    if value is None:
        return None
    if Path(value).is_file():
        return read_json(Path(value))
    try:
        return json.loads(value)
    except json.JSONDecodeError as exc:
        raise HarnessError(f"--rules is neither a file nor a JSON list ({exc.msg})") from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    scan_cmd = commands.add_parser("scan", help="Build the file-level import graph")
    scan_cmd.add_argument("--repo", required=True, type=Path)
    scan_cmd.add_argument("--out", type=Path, help="Write the graph JSON here and print the path")
    impact_cmd = commands.add_parser("impact", help="Who uses a component (file or folder)")
    source = impact_cmd.add_mutually_exclusive_group(required=True)
    source.add_argument("--repo", type=Path)
    source.add_argument("--graph", type=Path, help="A graph JSON written by `scan --out`")
    impact_cmd.add_argument("--component", action="append", required=True)
    impact_cmd.add_argument("--rules", help="JSON list of module regexes with one capture group, or a JSON file")
    args = parser.parse_args(argv)
    try:
        if args.command == "scan":
            graph = scan(args.repo)
            if args.out:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                write_json_atomic(args.out, graph, 0o644)
                print(str(args.out))
            else:
                print(json.dumps(graph, ensure_ascii=False))
            return 0
        if args.graph:
            if not args.graph.is_file():
                raise HarnessError(f"graph file not found: {args.graph}")
            source_graph = read_json(args.graph)
        else:
            source_graph = args.repo
        print(json.dumps(impact(source_graph, args.component, _load_rules(args.rules)), ensure_ascii=False))
        return 0
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
