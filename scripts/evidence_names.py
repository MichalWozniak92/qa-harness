"""Evidence names in a run folder (brief section 7, Naming; decision 2026-12-02).

A file of evidence starts with the local case ID, carries the run ID and the platform, then a label:
`screenshots/<case>-<run_id>-<platform>-<label>.png`, `a11y/<case>-<run_id>-<platform>-<label>.json`,
`recordings/<case>-<run_id>-<platform>-<label>.mp4`, `junit/<case>-<run_id>-<platform>-<label>.xml`. The collector keeps
one folder per case and platform: `artifacts/<case>/<platform>/`. In the step 4 run of the first project two platforms
ran the same case at the same time and, without the platform in the name, one overwrote the other's tree and screenshot;
runs made before 0.5.0 keep their old names, which `platform_of` reports as unknown.
"""
from __future__ import annotations

import re
from pathlib import Path

from scripts.common import HarnessError

PLATFORMS = ("ios", "android", "web", "api")
CASE = re.compile(r"L-[0-9a-f]{6,12}")
RUN = r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{4}"


def stem(case_id: str, run_id: str, platform: str, label: str) -> str:
    if not CASE.fullmatch(case_id or ""):
        raise HarnessError("Evidence names start with the local case ID L-<hex> (brief section 7)")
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
    if not CASE.fullmatch(case_id or "") or platform not in PLATFORMS:
        raise HarnessError("artifacts/<case>/<platform>/ needs a local case ID and a known platform")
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
