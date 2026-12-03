"""Shared helpers: repository root, JSON I/O with private permissions, timestamps."""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]


class HarnessError(ValueError):
    """A user-facing error. Messages never contain secret values."""


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(moment: datetime | None = None) -> str:
    return (moment or now_utc()).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def read_json(path: Path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise HarnessError(f"{path}: invalid JSON ({exc.msg} at line {exc.lineno})") from None


ACCOUNT_REGISTRY = "config/test-accounts.local.json"
SANDBOX_REGISTRY = ("the test account registry (config/test-accounts.local.json) cannot be read here: the command runs "
                    "inside the sandbox, which hides it. Run python3 qa.py ... alone (no cd, ;, &&, pipe or redirect "
                    "around it); when the shell is elsewhere, run cd <project root> as a command of its own first.")


def sandboxed() -> bool:
    """True inside a macOS sandbox (Claude Code runs a decorated command there): sandbox_check of libSystem."""
    try:
        import ctypes
        check = ctypes.CDLL("/usr/lib/libSystem.B.dylib").sandbox_check
        check.restype, check.argtypes = ctypes.c_int, [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
        return check(os.getpid(), None, 0) == 1
    except (OSError, AttributeError):
        return False


def account_registry(root: Path = ROOT) -> list[dict]:
    """Entries of the project's test account registry; empty when the project has none. Inside the sandbox the file is
    invisible, so the real project's registry is refused there instead of read as empty (step 5 demo: an API setup
    said an account was missing, and masking would have found no identifier to paint)."""
    path = Path(root) / ACCOUNT_REGISTRY
    if path.is_file():
        data = read_json(path)
        entries = data.get("accounts", []) if isinstance(data, dict) else data
        return [e for e in entries or [] if isinstance(e, dict)]
    if Path(root).resolve() == ROOT and sandboxed():
        raise HarnessError(SANDBOX_REGISTRY)
    return []


def dumps(data) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def write_text_atomic(path: Path, text: str, mode: int = 0o600) -> None:
    """Write through a temporary file in the same directory, then rename over the target."""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def write_json_atomic(path: Path, data, mode: int = 0o600) -> None:
    write_text_atomic(path, dumps(data), mode)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def is_relative_to(path: Path, base: Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(base).resolve())
        return True
    except ValueError:
        return False


def direct_opener() -> urllib.request.OpenerDirector:
    """An opener without proxies: neither the environment nor the macOS system proxy applies. Proxyman overrides the
    macOS proxy while it records, so the harness's own HTTP calls (API tests, Jira, Postman, env check) would otherwise
    pass through it: a Proxyman certificate fails verification and credentials would sit in its session (build step 4)."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))
