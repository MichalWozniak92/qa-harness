"""figma_export.py: automated Figma frame export through a Chromium window (brief sections 8 and 10, build step 7).

Figma's acceptable use policy forbids programmatic access without explicit permission, so this path runs only when the
profile says `figma_export: automated` and names the Figma organization owner's written consent in
`figma_export_consent` (who, when, where it is recorded); otherwise the tester exports frames by hand, one by one or all
frames of a page at once into the frame library (scripts/figma_import.py). Decision 2026-12-05: both paths are built;
the automated one is checked on a project only after that consent.

- `login`: a Chromium window with the persistent profile `.local/chromium/figma/`; the tester signs in (rule 9) and closes
  it. The harness never sees the password; roles never read the profile.
- `export <run>`: every requested frame with a frame link (`python3 qa.py figma request`) is opened in that profile and
  exported as PNG through Figma's own Export dialog into the design inbox, then imported like a manual export; when the
  dialog cannot be driven (Figma's interface changed: the selectors live in one place, `scripts/figma_export.mjs`), the
  frame zoomed to its selection is captured instead and marked less accurate (`__screenshot`).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

from scripts import figma_import, profile as profile_mod
from scripts.common import ROOT, HarnessError

PROFILE_DIR = ".local/chromium/figma"


def check_allowed(data: dict) -> dict:
    if data.get("figma_export") != "automated":
        raise HarnessError("figma_export is not 'automated' in the profile: the tester exports the frames (python3 qa.py "
                           "figma request, or all frames of a page into the library: python3 qa.py figma library import)")
    consent = data.get("figma_export_consent") or {}
    if not all(str(consent.get(k) or "").strip() for k in ("by", "date", "reference")):
        raise HarnessError("figma_export_consent needs by, date and reference: the Figma organization owner's written "
                           "consent to programmatic access (Figma's acceptable use policy, brief section 10)")
    return consent


def _helper(root: Path, config: dict, runner=subprocess.run, timeout: int = 900) -> dict:
    cache = Path(root) / ".cache/web"
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, dir=str(cache)) as handle:
        json.dump(config, handle)
        path = handle.name
    try:
        os.chmod(path, 0o600)
        proc = runner(["node", str(Path(root) / "scripts/figma_export.mjs"), path], capture_output=True, text=True,
                      timeout=timeout, cwd=str(root))
    except subprocess.TimeoutExpired:
        raise HarnessError(f"the Figma window ({config['command']}) did not finish in {timeout} s") from None
    finally:
        Path(path).unlink(missing_ok=True)
    lines = [line for line in (proc.stdout or "").splitlines() if line.strip().startswith("{")]
    if not lines:
        raise HarnessError(f"the Figma helper printed no result: {(proc.stderr or '').strip()[-300:]}")
    result = json.loads(lines[-1])
    if result.get("error"):
        raise HarnessError(f"Figma {config['command']}: {result['error']}")
    return result


def login(root: Path = ROOT, runner=subprocess.run) -> dict:
    check_allowed(profile_mod.load(root))
    profile = Path(root) / PROFILE_DIR
    profile.mkdir(parents=True, exist_ok=True, mode=0o700)
    _helper(root, {"command": "login", "profile_dir": str(profile)}, runner, timeout=1800)
    return {"figma": "signed in by the tester; the session stays in .local/ (rule 9)"}


def export(run_dir: Path, root: Path = ROOT, runner=subprocess.run) -> dict:
    data = profile_mod.load(root)
    consent = check_allowed(data)
    profile = Path(root) / PROFILE_DIR
    if not profile.is_dir():
        raise HarnessError("No Figma session: the tester signs in first (python3 qa.py figma login)")
    frames = [{"name": f["name"], "url": f["link"]} for f in figma_import.load_requests(run_dir)["frames"]
              if f.get("status") == "requested" and f.get("link")]
    if not frames:
        raise HarnessError("No requested frame with a link: python3 qa.py figma request <run> --frame <name>=<frame link>")
    inbox = Path(root) / figma_import.INBOX
    inbox.mkdir(parents=True, exist_ok=True, mode=0o700)
    result = _helper(root, {"command": "export", "profile_dir": str(profile), "inbox": str(inbox), "frames": frames,
                            "timeout_ms": 60000, "settle_ms": 3000}, runner)
    imported = figma_import.import_inbox(run_dir, root)
    return {"consent": f"{consent['by']} ({consent['date']})", "exported": result.get("frames", []),
            "imported": [r["name"] for r in imported["imported"]], "waiting": imported["waiting"]}


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    from scripts import run_folder
    parser = argparse.ArgumentParser(prog="qa.py figma", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="op", required=True)
    sub.add_parser("login")
    o = sub.add_parser("export"); o.add_argument("run")
    args = parser.parse_args(argv)
    out = login(root) if args.op == "login" else export(run_folder.resolve_run(root, args.run), root)
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0
