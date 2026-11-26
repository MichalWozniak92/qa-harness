"""Parse config/core-paths.txt and classify repository paths as core or project."""
from __future__ import annotations

import fnmatch
import re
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
