"""Parse config/core-paths.txt and classify repository paths as core or project."""
from __future__ import annotations

import fnmatch
import json
import re
import subprocess
from pathlib import Path

from scripts.common import ROOT, HarnessError

FILE = "config/core-paths.txt"


def parse(text: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        header = re.fullmatch(r"\[(core|project)\]", line)
        if header:
            current = header.group(1)
            sections[current] = []
            continue
        if current is None:
            raise HarnessError(f"{FILE}: pattern {line!r} before a [core] or [project] header")
        sections[current].append(line)
    if set(sections) != {"core", "project"}:
        raise HarnessError(f"{FILE} needs both [core] and [project] sections")
    return sections


def load(root: Path = ROOT) -> dict[str, list[str]]:
    return parse((Path(root) / FILE).read_text(encoding="utf-8"))


def _segments_match(pattern_parts: list[str], path_parts: list[str]) -> bool:
    return len(pattern_parts) == len(path_parts) and all(
        fnmatch.fnmatchcase(part, pat) for pat, part in zip(pattern_parts, path_parts))


def _match(pattern: str, path: str) -> bool:
    """A trailing '/' matches everything below that directory; '*' never crosses a '/'."""
    parts = path.split("/")
    if pattern.endswith("/"):
        prefix = pattern.rstrip("/").split("/")
        return len(parts) > len(prefix) and _segments_match(prefix, parts[:len(prefix)])
    return _segments_match(pattern.split("/"), parts)


def in_section(patterns: list[str], path: str) -> bool:
    matched = False
    for pattern in patterns:
        if pattern.startswith("!"):
            if _match(pattern[1:], path):
                matched = False
        elif _match(pattern, path):
            matched = True
    return matched


def classify(sections: dict[str, list[str]], path: str) -> str | None:
    core, project = in_section(sections["core"], path), in_section(sections["project"], path)
    if core and project:
        return "both"
    return "core" if core else "project" if project else None


# --- core drift in a deployment (0.5.8) -----------------------------------------------------------

UPGRADE_SUBJECT = "chore: upgrade harness core"  # the commit message of qa.py upgrade


def _git(root: Path, *args: str) -> str | None:
    try:
        proc = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout if proc.returncode == 0 else None


def template_base(root: Path) -> str | None:
    """The template commit of the last `qa.py upgrade` (the merge's second parent), else the merge base with the
    template remote (a deployment never upgraded yet); None outside a deployment or without git. During an upgrade's
    checks (merged, not committed) it is the template commit being merged."""
    merging = _git(root, "rev-parse", "-q", "--verify", "MERGE_HEAD")
    if merging and merging.strip():
        return merging.strip()
    log = _git(root, "log", "--first-parent", "--merges", "-1", "--format=%P", f"--grep=^{UPGRADE_SUBJECT}")
    parents = (log or "").split()
    if len(parents) >= 2:
        return parents[1]
    remote = {}
    for name in ("config/project.defaults.json", "config/project.json"):  # the profile's own merge order
        try:
            remote.update(json.loads((Path(root) / name).read_text(encoding="utf-8")).get("template_remote") or {})
        except (OSError, ValueError, AttributeError):
            continue
    base = _git(root, "merge-base", "HEAD", f"{remote.get('name', 'template')}/{remote.get('branch', 'main')}")
    return base.strip() if base and base.strip() else None


def drift(root: Path = ROOT) -> dict | None:
    """Core files of a deployment that differ from the template commit of its last upgrade (committed, uncommitted
    or new). A core change kept in a deployment conflicts with a later upgrade: it belongs in the template."""
    root = Path(root)
    if not (root / "config/project.json").is_file():
        return None  # the template itself
    base = template_base(root)
    if not base:
        return None
    changed = _git(root, "diff", "--name-only", base, "--")
    untracked = _git(root, "ls-files", "--others", "--exclude-standard")
    if changed is None or untracked is None:
        return None
    try:
        sections = load(root)
    except (OSError, HarnessError):
        return None
    paths = sorted({p for p in changed.splitlines() + untracked.splitlines() if p})
    return {"base": base, "files": [p for p in paths if classify(sections, p) == "core"]}


def drift_message(found: dict, limit: int = 12) -> str:
    files = found["files"]
    shown = ", ".join(files[:limit]) + (f" and {len(files) - limit} more" if len(files) > limit else "")
    return (f"Core files differ from the template at {found['base'][:12]} (last qa.py upgrade): {shown}. "
            "Move these changes to the template (commit them here, git format-patch, git am in the template, then "
            "qa.py upgrade); a core change kept only in this deployment conflicts with the next upgrade.")


# --- the pre-commit hook in a deployment (0.6.1) --------------------------------------------------

SKIP_TESTS = 3  # exit code of `python -m scripts.core_paths needs-tests` when the hook may skip the suite


def staged_core(root: Path = ROOT) -> list[str] | None:
    """The staged core paths of a deployment's commit, or None when every commit runs the tests: in the template, or
    when the staged paths cannot be read. The pre-commit hook calls it before it unsets git's variables, so a commit of
    named paths (`git commit <path>`, which stages into a temporary index) is read as git will commit it."""
    root = Path(root)
    if not (root / "config/project.json").is_file():
        return None
    staged = _git(root, "diff", "--cached", "--name-only", "--no-renames")  # a rename lists both of its paths
    if staged is None:
        return None
    try:
        sections = load(root)
    except (OSError, HarnessError):
        return None
    return [p for p in staged.splitlines() if p and classify(sections, p) in ("core", "both")]


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    """`python -m scripts.core_paths needs-tests`: exit 0 when the pre-commit hook runs the suite, 3 when a
    deployment's commit stages no core file (run data, cases, ledger rows), so the suite is skipped."""
    import sys
    args = sys.argv[1:] if argv is None else argv
    if args != ["needs-tests"]:
        print("usage: python -m scripts.core_paths needs-tests", file=sys.stderr)
        return 2
    if staged_core(root) == []:
        print("pre-commit: no core file staged, tests skipped")
        return SKIP_TESTS
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
