"""SessionStart hook: stop forked sessions (rule 54). Other sources pass through."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts import hook_io  # noqa: E402

from scripts import guards

hook_io.emit(guards.session_start(hook_io.payload()))
