"""Evidence names in a run folder (brief section 7, Naming; decision 2026-12-02).

A file of evidence starts with the local case ID, carries the run ID and the platform, then a label:
`screenshots/<case>-<run_id>-<platform>-<label>.png`, `a11y/<case>-<run_id>-<platform>-<label>.json`,
`recordings/<case>-<run_id>-<platform>-<label>.mp4`, `junit/<case>-<run_id>-<platform>-<label>.xml`. The collector keeps
one folder per case and platform: `artifacts/<case>/<platform>/`. In the step 4 run of the first project two platforms
ran the same case at the same time and, without the platform in the name, one overwrote the other's tree and screenshot;
runs made before 0.5.0 keep their old names, which `platform_of` reports as unknown.

Text a script writes into evidence never names a local absolute path (`relative_paths`): the run folder is `<run>/...`
(a path field is a plain run-relative path), the harness root `<root>/...`, the home folder `<home>/...` and any other
local root its kind (`<tmp>`, `<user>`, `<volume>`, `<private>`). The handoff check refuses a delivered file with a
local path (scripts/handoff_gallery.py, `LOCAL` and `local_strings`, which also refuses `~/`); in a real run three
collector summaries named the run folder in an ffprobe error and the report was refused.
"""
from __future__ import annotations

import re
from pathlib import Path

from scripts.common import ROOT, HarnessError

PLATFORMS = ("ios", "android", "web", "api")
CASE = re.compile(r"L-[0-9a-f]{6,12}")
FINDING = re.compile(r"F-[1-9][0-9]*")  # an exploration finding of an explore run (exploration P1)
CHARTER = re.compile(r"CH-[1-9][0-9]*")  # an exploratory session of a plan charter on a phone (exploration P2)
ITEM = re.compile(rf"{CASE.pattern}|{FINDING.pattern}|{CHARTER.pattern}")  # what evidence names and artifacts/<item>/ may start with
RUN = r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{4}"
PATH_FIELDS = {"path", "file"}
PART = r"[^/\s'\"()<>\[\]{},;:|]+"
# start of the text or after a delimiter: the start of an absolute path, not a component of a relative one
ABSOLUTE = r"(?<![^\s'\"(\[{=,;:|])"
LOCAL_ROOTS = ((re.compile(rf"(?:/private)?/var/folders(?:/{PART}){{0,3}}"), "<tmp>"),
               (re.compile(rf"{ABSOLUTE}(?:/private)?/tmp(?=/)"), "<tmp>"),
               (re.compile(rf"{ABSOLUTE}/private(?=/)"), "<private>"),
               (re.compile(rf"{ABSOLUTE}/(?:Users|home)/{PART}"), "<user>"),
               (re.compile(rf"{ABSOLUTE}/Volumes/{PART}"), "<volume>"))
# a component named like a local root inside a relative path (`package:app/home/home_page.dart`) or right after a label
# (`<run>/private/`): the handoff check reads it as a local path, so its slash is written %2F
LOCAL_COMPONENT = re.compile(r"/(?=(?:Users|home|Volumes|var/folders)/)|(?<![\w-])/(?=(?:private|tmp)/)")
# JSON writes `x:"` as `x:\"` and a control character as `\n`, which the check reads as a drive (`C:\`)
DRIVE_LIKE = re.compile(r"(?<![A-Za-z])([A-Za-z]):(?=[\"\x00-\x1f])")


def stem(case_id: str, run_id: str, platform: str, label: str) -> str:
    if not ITEM.fullmatch(case_id or ""):
        raise HarnessError("Evidence names start with the local case ID L-<hex>, a finding ID F-<n> or a charter ID CH-<n> "
                           "(brief section 7)")
    if platform not in PLATFORMS:
        raise HarnessError(f"Unknown platform {platform!r} for an evidence name")
    label = re.sub(r"[^A-Za-z0-9._-]+", "-", label or "").strip("-") or "evidence"
    return f"{case_id}-{run_id}-{platform}-{label}"


def platform_of(name: str) -> str | None:
    """Platform written in an evidence file name, None for names without one (runs before 0.5.0). API test reports of
    `api_run.py` end with the platform (`<case>-<run_id>-api-<kind>-<platform>.xml`)."""
    base = Path(name).name
    api = re.match(rf"^L-[0-9a-f]{{6,12}}-{RUN}-api-.*-({'|'.join(PLATFORMS)})\.xml$", base)
    if api:
        return api.group(1)
    match = re.match(rf"^L-[0-9a-f]{{6,12}}-{RUN}-({'|'.join(PLATFORMS)})-", base)
    return match.group(1) if match else None


def case_of(name: str) -> str | None:
    match = re.match(r"^(L-[0-9a-f]{6,12})-", Path(name).name)
    return match.group(1) if match else None


def belongs(name: str, case_id: str, platform: str) -> bool:
    """True when the file is evidence of the case on the platform; a name without a platform belongs to every platform
    of the case (old runs), so callers that must tell platforms apart check `platform_of` too."""
    if case_of(name) != case_id:
        return False
    found = platform_of(name)
    return found is None or found == platform


def artifacts_dir(run_dir: Path, case_id: str, platform: str) -> Path:
    if not ITEM.fullmatch(case_id or "") or platform not in PLATFORMS:
        raise HarnessError("artifacts/<case>/<platform>/ needs a local case ID or a finding ID and a known platform")
    return Path(run_dir) / "artifacts" / case_id / platform


def summary_path(run_dir: Path, case_id: str, platform: str) -> Path:
    """collector-summary.json of the case on the platform; for an old run the case folder's summary when it names that
    platform (it may belong to the other platform, which then has none)."""
    current = artifacts_dir(run_dir, case_id, platform) / "collector-summary.json"
    if current.is_file():
        return current
    legacy = Path(run_dir) / "artifacts" / case_id / "collector-summary.json"
    if legacy.is_file():
        try:
            import json
            if json.loads(legacy.read_text(encoding="utf-8")).get("platform") == platform:
                return legacy
        except (OSError, ValueError):
            pass
    return current


def _variants(path: Path) -> set[str]:
    """The folder as given and resolved, with and without macOS's /private (tmp, var and etc are links into it)."""
    found = {str(Path(path)), str(Path(path).resolve())}
    for value in list(found):
        if value.startswith("/private/"):
            found.add(value.removeprefix("/private"))
        elif value.startswith(("/var/", "/tmp/", "/etc/")):
            found.add("/private" + value)
    return {v.rstrip("/") for v in found if len(v.rstrip("/")) > 4}


def relativiser(run_dir: Path, root: Path = ROOT, home: Path | None = None):
    """A function that makes every local absolute path in a text relative (module docstring); backslashes become
    slashes, so the text never matches the handoff check's local path patterns."""
    known = sorted(((value, label) for folder, label in ((run_dir, "<run>"), (root, "<root>"), (home or Path.home(), "<home>"))
                    for value in _variants(folder)), key=lambda pair: -len(pair[0]))
    prefixes = [(re.compile(re.escape(value) + r"(?![^/\s'\"()<>\[\]{},;:|])"), label) for value, label in known]

    def relative(text: str) -> str:
        text = text.replace("\\", "/").replace("file://", "")
        for pattern, label in prefixes:
            text = pattern.sub(label, text)
        text = text.replace("~/", "<home>/")
        for pattern, label in LOCAL_ROOTS:
            text = pattern.sub(label, text)
        return DRIVE_LIKE.sub(r"\1: ", LOCAL_COMPONENT.sub("%2F", text))
    return relative


def relative_paths(value, run_dir: Path, root: Path = ROOT, home: Path | None = None):
    """A copy of JSON data whose strings name no local absolute path; a path field (`path`, `file`) inside the run
    folder becomes a plain run-relative path."""
    relative = relativiser(run_dir, root, home)

    def walk(item, key=None):
        if isinstance(item, dict):
            return {k: walk(v, k) for k, v in item.items()}
        if isinstance(item, list):
            return [walk(v, key) for v in item]
        if isinstance(item, str):
            text = relative(item)
            return text.removeprefix("<run>/") if key in PATH_FIELDS else text
        return item
    return walk(value)
