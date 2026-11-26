"""Status line: writes context metrics for the context guard (step 0, A18) and prints one line."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts import hook_io  # noqa: E402

try:
    from scripts import guards

    sys.stdout.write(guards.statusline(hook_io.payload(), hook_io.ROOT))
except Exception:  # noqa: BLE001 - the status line must never break the session
    sys.stdout.write("qa-harness")
