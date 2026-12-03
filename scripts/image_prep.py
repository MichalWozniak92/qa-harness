"""image_prep.py: shrink and crop an image before it reaches a model (brief section 8, rule 51).

Every image a role views goes through this script: scaled so the longer side is at most `max_side` pixels and,
when the assertion concerns one region, cropped to it. Output goes to `<run>/prepped/`; the guard lets roles read
images in a run folder only from there. Uses macOS `sips` (no install).
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from scripts.common import HarnessError

MAX_SIDE = 1280


def prep(run_dir: Path, source: Path, max_side: int = MAX_SIDE, crop: str | None = None, runner=subprocess.run) -> Path:
    run_dir, source = Path(run_dir).resolve(), Path(source).resolve()
    if not source.is_file():
        raise HarnessError(f"{source} does not exist")
    if not source.is_relative_to(run_dir):
        raise HarnessError("Only images inside the run folder are prepared")
    if source.suffix.lower() not in {".png", ".jpg", ".jpeg"}:
        raise HarnessError("Only PNG and JPEG images are prepared")
    target_dir = run_dir / "prepped"
    target_dir.mkdir(mode=0o700, exist_ok=True)
    suffix = ""
    if crop:
        match = re.fullmatch(r"(\d+),(\d+),(\d+),(\d+)", crop)
        if not match:
            raise HarnessError("--crop is x,y,width,height in pixels of the original image")
        suffix = "-crop-" + "-".join(match.groups())
    target = target_dir / f"{source.stem}{suffix}{source.suffix.lower()}"
    if crop:
        x, y, w, h = (int(v) for v in match.groups())
        _sips(runner, [str(source), "--cropOffset", str(y), str(x), "-c", str(h), str(w), "--out", str(target)])
        _sips(runner, [str(target), "-Z", str(max_side), "--out", str(target)])
    else:
        _sips(runner, [str(source), "-Z", str(max_side), "--out", str(target)])
    return target


def _sips(runner, args: list[str]) -> None:
    proc = runner(["sips"] + args, capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        from scripts.common import sandboxed
        hint = (" (the command runs inside the sandbox, where sips cannot write its temp file: run python3 qa.py image "
                "prep alone)") if sandboxed() else ""
        raise HarnessError(f"sips failed: {(proc.stderr or proc.stdout).strip()[:200]}{hint}")
