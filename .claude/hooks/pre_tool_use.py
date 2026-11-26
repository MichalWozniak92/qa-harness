"""PreToolUse hook: harness guards (scripts/guards.py). Fails closed for tools that change things."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts import hook_io  # noqa: E402

CHANGING = {"Bash", "Write", "Edit", "MultiEdit", "NotebookEdit", "Agent", "Task"}

data = hook_io.payload()
try:
    from scripts import guards

    decision = guards.pre_tool_use(data, hook_io.ROOT)
    hook_io.emit(decision.output() if decision else None)
except Exception as exc:  # noqa: BLE001 - a broken guard must not silently allow changes
    tool = data.get("tool_name", "")
    if tool in CHANGING or tool.startswith("mcp__"):
        hook_io.emit({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                            "permissionDecisionReason": f"Harness guard error ({type(exc).__name__}: {exc}); "
                                                                        "fix the hook before continuing."}})
