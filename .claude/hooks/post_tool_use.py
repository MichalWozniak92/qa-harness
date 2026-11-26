"""PostToolUse hook: validate the written file and return only errors to the agent."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts import hook_io  # noqa: E402

data = hook_io.payload()
try:
    from scripts import validate_written

    hook_io.emit(validate_written.post_tool_use(data, hook_io.ROOT))
except Exception as exc:  # noqa: BLE001
    hook_io.emit({"decision": "block", "reason": f"Harness validator error ({type(exc).__name__}: {exc})."})
