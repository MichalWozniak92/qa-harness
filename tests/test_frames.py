"""qa.py image frames: a recording of a case or of an exploration finding (exploration P1)."""
import argparse

import pytest

from scripts import exec_cli, frames
from scripts.common import HarnessError


def _args(run_dir, **overrides):
    values = {"op": "frames", "run": str(run_dir), "file": None, "crop": None, "max": 1280, "case": None,
              "finding": "F-2", "platform": "ios", "recording": "recordings/a.mp4", "fps": 4.0}
    return argparse.Namespace(**{**values, **overrides})


def test_image_frames_takes_exactly_one_of_case_and_finding(monkeypatch, run_dir):
    seen = {}
    monkeypatch.setattr(frames, "extract", lambda run, item, platform, recording, fps: seen.setdefault("item", item) and {})
    assert exec_cli.cmd_image(_args(run_dir)) == 0
    assert seen["item"] == "F-2"
    for case, finding in ((None, None), ("L-1a2b3c", "F-2")):
        with pytest.raises(HarnessError, match="--case or --finding"):
            exec_cli.cmd_image(_args(run_dir, case=case, finding=finding))
