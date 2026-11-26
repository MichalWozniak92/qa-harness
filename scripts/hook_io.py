"""Hook payload I/O shared by the entry points in .claude/hooks/ (run with python3 -I)."""
from __future__ import annotations

import json
import sys

from scripts.common import ROOT  # noqa: F401  (re-exported for the entry points)


def payload(stream=None) -> dict:
    try:
        return json.loads((stream or sys.stdin).read() or "{}")
    except json.JSONDecodeError:
        return {}


def emit(data, stream=None) -> None:
    if data:
        (stream or sys.stdout).write(json.dumps(data))
