"""frames.py: frames of a case recording, read by OCR, as evidence of a message shown only briefly (build step 6).

A message that stays about two seconds (an error after a failed save, a toast) is gone before the agent's next screenshot
and tree (step 5, Z9). The executor records around the triggering step (`python3 qa.py device record ... start|stop`),
then `python3 qa.py image frames <run> --case L-x --platform p --recording recordings/<file>.mp4`: ffmpeg writes a few
frames per second next to the case's artifacts and the macOS Vision OCR reads them (no model). `frames-ocr.json` keeps
each frame's offset and texts; the evidence script (gate 27) accepts an asserted text found in a frame of a recording
captured in the case window, and says so in its notes. With automation, a Maestro assertion (`extendedWaitUntil`) waits
for the message instead. In an explore run the same frames show the Reporter the steps of a tester's recording
(`--finding F-<n>` instead of `--case`, exploration P1).

Usage: python3 qa.py image frames <run> --case L-x|--finding F-n --platform ios|android --recording <path in the run>
       [--fps 4]
"""
from __future__ import annotations

import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from scripts.common import HarnessError, iso, write_json_atomic

MAX_FRAMES = 120


def extract(run_dir: Path, case_id: str, platform: str, recording: str, fps: float = 4.0, runner=subprocess.run,
            ocr=None) -> dict:
    from scripts import account_mask, evidence_names
    run_dir = Path(run_dir).resolve()
    source = (run_dir / recording).resolve()
    if not source.is_relative_to(run_dir) or not source.is_file():
        raise HarnessError(f"{recording} is not a recording in the run folder")
    if shutil.which("ffmpeg") is None and runner is subprocess.run:
        raise HarnessError("ffmpeg is not installed (config/tool-versions.json)")
    folder = evidence_names.artifacts_dir(run_dir, case_id, platform) / f"frames-{source.stem}"
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("frame-*.jpg"):
        old.unlink()
    proc = runner(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(source), "-vf", f"fps={fps},scale=720:-2",
                   "-frames:v", str(MAX_FRAMES), "-q:v", "4", str(folder / "frame-%04d.jpg")], capture_output=True, text=True,
                  timeout=300)
    if proc.returncode != 0:
        raise HarnessError(f"ffmpeg could not read {source.name}: {(proc.stderr or '').strip()[:300]}")
    images = sorted(folder.glob("frame-*.jpg"))
    if not images:
        raise HarnessError(f"{source.name} gave no frames")
    found = (ocr or account_mask.ocr)([str(p) for p in images])
    frames = []
    for number, path in enumerate(images):
        lines = [l["text"] for l in (found.get(str(path)) or {}).get("lines", []) if l.get("text")]
        frames.append({"frame": path.name, "offset_s": round(number / fps, 2), "texts": lines})
    captured = datetime.fromtimestamp(source.stat().st_mtime, timezone.utc).isoformat().replace("+00:00", "Z")
    data = {"schema_version": 1, "case_id": case_id, "platform": platform, "recording": source.relative_to(run_dir).as_posix(),
            "recording_finished_at": captured, "fps": fps, "frames": frames, "created_at": iso()}
    target = folder / "frames-ocr.json"
    write_json_atomic(target, data)
    return {"ocr": target.relative_to(run_dir).as_posix(), "frames": len(frames),
            "with_text": sum(1 for f in frames if f["texts"])}


def texts_in(data: dict) -> dict[str, float]:
    """Text -> first offset in seconds where OCR read it."""
    seen: dict[str, float] = {}
    for frame in data.get("frames") or []:
        for text in frame.get("texts") or []:
            seen.setdefault(text, frame["offset_s"])
    return seen
