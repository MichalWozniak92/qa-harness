"""contamination.py: project facts that must never reach the template's core (brief section 15).

Terms come from the deployment's `config/project.json` (project name, Jira key and site, environment hosts, app IDs),
`config/areas.json`, the project-context glossary and the ignored `config/contamination-terms.local.txt` (facts such as
a client organization's name). Area names are the code map's slugs, often plain words (account, shop, checkout): an
area name that the template's own core already uses is generic and not a project fact, so it is left out (0.5.10: core
files edited in a deployment and the pre-push review flagged such words). Names, keys, hosts, app IDs, glossary terms
and local terms always count.

Used by `tests/test_contamination.py` (core files of the template, or the core files a deployment changed) and by the
pre-push review of template commits:

  python3 scripts/contamination.py scan --project <deployment root> [--range origin/main..HEAD]

which reads the added lines and the messages of the commits in the range (run from the template repository) and lists
project terms, token-like strings and private network addresses.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import core_paths  # noqa: E402

TOKEN = re.compile(r"\b(tstmt_[A-Za-z0-9]{8,}|PMAK-[A-Za-z0-9-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[abp]-[A-Za-z0-9-]{10,}|"
                   r"AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}|"
                   r"Bearer\s+[A-Za-z0-9._-]{20,})")
LAN = re.compile(r"(?<![\d.])(10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|"
                 r"172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})(?![\d.])")
MIN_TERM = 3


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True).stdout


def area_terms(root: Path) -> set[str]:
    path = Path(root) / "config/areas.json"
    if not path.is_file():
        return set()
    data = json.loads(path.read_text(encoding="utf-8"))
    return set(data.get("areas", data) if isinstance(data, dict) else data)


def strict_terms(root: Path) -> set[str]:
    """Terms that always count: profile facts, glossary and local terms."""
    root = Path(root)
    terms = set()
    project = root / "config/project.json"
    if project.is_file():
        data = json.loads(project.read_text(encoding="utf-8"))
        tracker = data.get("tracker", {})
        terms |= {data.get("project_name", ""), tracker.get("project_key", ""), tracker.get("site", "")}
        for section in ("web", "api"):
            for url in (data.get(section, {}).get("base_urls") or {}).values():
                terms.add(urlsplit(url).hostname or "")
            terms |= set(data.get(section, {}).get("allowed_hosts") or [])
        for platform in (data.get("platforms") or {}).values():
            terms |= set((platform.get("app_ids") or {}).values())
    glossary = root / ".claude/skills/project-context/SKILL.md"
    if glossary.is_file():
        section = glossary.read_text(encoding="utf-8").split("## Glossary", 1)[-1]
        terms |= set(re.findall(r"^\s*[-*]\s+\*\*([^*]+)\*\*", section, re.M))
    local = root / "config/contamination-terms.local.txt"
    if local.is_file():
        terms |= {line.strip() for line in local.read_text(encoding="utf-8").splitlines() if line.strip() and not line.startswith("#")}
    return {t for t in terms if len(t.strip()) >= MIN_TERM}


def generic_in(repo: Path, ref: str | None, terms: set[str]) -> set[str]:
    """The terms the template's core already uses at `ref` (a commit of the template; None: the working tree of `repo`)."""
    if not terms:
        return set()
    sections = core_paths.load(repo)
    listed = _git(repo, "ls-tree", "-r", "--name-only", ref).splitlines() if ref else _git(repo, "ls-files").splitlines()
    core = [p for p in listed if core_paths.classify(sections, p) == "core"]
    found = set()
    for term in terms:
        args = ["grep", "-q", "-i", "-w", "-F", term] + ([ref] if ref else []) + ["--", *core]
        if core and subprocess.run(["git", *args], cwd=repo, capture_output=True).returncode == 0:
            found.add(term)
    return found


def project_terms(root: Path, template_repo: Path | None = None, ref: str | None = None) -> set[str]:
    """Strict terms plus the area names the template does not use itself. `template_repo` and `ref` name where the
    template's core is read (default: `root` at `ref`; with neither, every area name counts)."""
    areas = {t for t in area_terms(root) if len(t.strip()) >= MIN_TERM}
    if areas and (template_repo or ref):
        areas -= generic_in(Path(template_repo or root), ref, areas)
    return strict_terms(root) | areas


def matches(text: str, terms: set[str]) -> list[str]:
    found = []
    for term in sorted(terms):
        flags = 0 if term.isupper() else re.I  # Jira keys are uppercase; names match in any case
        if re.search(rf"(?<![\w.-]){re.escape(term)}(?!\w)", text, flags):
            found.append(term)
    return found


def contamination(files: list[Path], terms: set[str], root: Path) -> list[str]:
    found = []
    for path in files:
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        found += [f"{path.relative_to(root)}: {term}" for term in matches(text, terms)]
    return found


def scan_range(repo: Path, project: Path, rev_range: str) -> list[str]:
    """Pre-push review: added lines and messages of the commits in `rev_range` of the template repository."""
    base = rev_range.split("..", 1)[0] or "HEAD"
    terms = project_terms(project, repo, base)
    findings = []
    for commit in _git(repo, "rev-list", "--reverse", rev_range).split():
        message = _git(repo, "log", "-1", "--format=%B", commit)
        short = commit[:8]
        findings += [f"{short} message: {term}" for term in matches(message, terms)]
        findings += [f"{short} message: token-like {m.group(0)[:12]}..." for m in TOKEN.finditer(message)]
        findings += [f"{short} message: LAN address {m.group(0)}" for m in LAN.finditer(message)]
        path = None
        for line in _git(repo, "show", "--format=", "--unified=0", commit).splitlines():
            if line.startswith("+++ "):
                path = line[6:] if line.startswith("+++ b/") else line[4:]
                continue
            if not line.startswith("+") or line.startswith("+++"):
                continue
            text = line[1:]
            findings += [f"{short} {path}: {term}" for term in matches(text, terms)]
            findings += [f"{short} {path}: token-like {m.group(0)[:12]}..." for m in TOKEN.finditer(text)]
            findings += [f"{short} {path}: LAN address {m.group(0)}" for m in LAN.finditer(text)]
    return sorted(set(findings), key=findings.index)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="op", required=True)
    s = sub.add_parser("scan", help="pre-push review of template commits against a deployment's project terms")
    s.add_argument("--project", required=True, help="root of a deployment (its config/ holds the project terms)")
    s.add_argument("--repo", default=".", help="the template repository (default: the current folder)")
    s.add_argument("--range", default="origin/main..HEAD")
    args = parser.parse_args(argv)
    findings = scan_range(Path(args.repo).resolve(), Path(args.project).resolve(), args.range)
    print("\n".join(findings) if findings else "No project terms, tokens or LAN addresses in the range.")
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
