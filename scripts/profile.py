"""Project profile: core defaults deep-merged with the project's config/project.json.

The template ships only config/project.defaults.json (core). /qa-init writes config/project.json
(project path) with the values that differ from the defaults, so qa.py upgrade never touches it.
"""
from __future__ import annotations

import copy
import re
from pathlib import Path
from urllib.parse import urlsplit

from scripts.common import ROOT, HarnessError, read_json
from scripts.jsonschema_lite import validate

DEFAULTS = "config/project.defaults.json"
PROJECT = "config/project.json"
SCHEMA = "config/project.schema.json"
RESERVED_SLUGS = {"build"}
SAFE_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


def deep_merge(base, override):
    """Merge dicts recursively; lists and scalars from override replace base values."""
    if isinstance(base, dict) and isinstance(override, dict):
        merged = copy.deepcopy(base)
        for key, value in override.items():
            merged[key] = deep_merge(base[key], value) if key in base else copy.deepcopy(value)
        return merged
    return copy.deepcopy(override)


def has_project(root: Path = ROOT) -> bool:
    return (Path(root) / PROJECT).is_file()


def load(root: Path = ROOT, require_project: bool = True) -> dict:
    """Return the merged profile. Without config/project.json no task starts (brief section 3)."""
    root = Path(root)
    defaults = read_json(root / DEFAULTS)
    if not has_project(root):
        if require_project:
            raise HarnessError("config/project.json is missing: run /qa-init (qa.py init) before starting a task")
        data = defaults
    else:
        data = deep_merge(defaults, read_json(root / PROJECT))
    errors = validate(data, read_json(root / SCHEMA))
    if errors:
        raise HarnessError("Invalid project profile:\n  " + "\n  ".join(errors[:20]))
    return data


def enabled_modules(data: dict) -> list[str]:
    return list(data.get("modules", []))


def module_enabled(data: dict, name: str) -> bool:
    return name in data.get("modules", [])


def platforms(data: dict) -> list[str]:
    """Platforms implied by enabled modules, in a stable order."""
    mapping = [("mobile-ios", "ios"), ("mobile-android", "android"), ("web", "web"), ("api", "api")]
    return [platform for module, platform in mapping if module_enabled(data, module)]


def is_production(environment: str, data: dict) -> bool:
    """An environment named like production is never a QA target, whatever the profile lists (rule 8)."""
    name = environment.lower()
    markers = [m.lower() for m in data.get("production_markers", ["prod", "production", "live"])]
    return any(re.search(r"(?:^|[^a-z])" + re.escape(m) + r"(?:[^a-z]|$)", name) for m in markers)


def check_environment(environment: str | None, data: dict) -> str | None:
    environment = environment or data.get("default_environment")
    if environment is None:
        return None
    if is_production(environment, data):
        raise HarnessError(f"Environment {environment!r} matches a production marker; production is never a QA target (rule 8)")
    if environment not in data.get("environments", []):
        raise HarnessError(f"Environment {environment!r} is not listed in the profile environments")
    return environment


def issue_key(value: str, data: dict) -> str:
    """Normalise a Jira key or a plain https://<site>/browse/KEY-1 URL into a safe run identifier."""
    tracker = data.get("tracker", {})
    project = (tracker.get("project_key") or "").strip().upper()
    site = (tracker.get("site") or "").strip().lower()
    value = value.strip()
    if "://" in value:
        parsed = urlsplit(value)
        if parsed.scheme != "https" or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise HarnessError("Use a plain HTTPS issue URL without credentials, query or fragment")
        if not site or parsed.netloc.lower() != site:
            raise HarnessError("Issue URL host must equal tracker.site from the profile")
        match = re.fullmatch(r"/browse/([A-Za-z][A-Za-z0-9_]*-[1-9][0-9]*)/?", parsed.path)
        if not match:
            raise HarnessError("Expected a /browse/PROJECT-123 issue URL")
        value = match.group(1)
    custom = tracker.get("issue_key_pattern")
    if custom:
        if not re.fullmatch(custom, value) or not SAFE_KEY.fullmatch(value):
            raise HarnessError("Issue key does not match tracker.issue_key_pattern")
        return value
    value = value.upper()
    pattern = (re.escape(project) if project else r"[A-Z][A-Z0-9_]*") + r"-[1-9][0-9]*"
    if not re.fullmatch(pattern, value):
        raise HarnessError(f"Expected a {project or 'PROJECT'}-123 issue key")
    return value


def keychain_service(data: dict, service: str) -> str:
    """Keychain entry name in the project namespace (rule 64)."""
    slug = data.get("project_slug") or ""
    if not slug:
        raise HarnessError("project_slug is empty: set it in /qa-init before using credentials")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", service):
        raise HarnessError("Keychain service suffix must be lowercase letters, digits and hyphens")
    return f"qa-harness.{slug}.{service}"
