#!/usr/bin/env python3
"""Run a project test command with secrets injected from the keychain (brief section 4).

Usage: python3 scripts/secrets_exec.py <test_command_name> [-- extra args]

Only commands named in the profile's test_commands run, so a role cannot use the wrapper to print a
secret with an arbitrary command. Secret values are masked in the command's output. This file is
listed in sandbox.excludedCommands and is write-protected by deny rules and the guard hook, because
an excluded command runs outside the sandbox (step 0, A10).

Test account passwords (0.7.6): a test command's `account_passwords` ({"VARIABLE": "<alias>"}) injects the stored
password of that account, and `account_env` gives the Maestro and API wrappers the identifier and password of the
account a flow or an API setup signs in with, as environment variables only.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import keychain, profile as profile_mod  # noqa: E402
from scripts.common import ROOT, HarnessError, account_password, account_registry  # noqa: E402

MASK = "[REDACTED]"


def find_command(data: dict, name: str) -> dict:
    for command in data.get("test_commands", []):
        if command["name"] == name:
            return command
    names = ", ".join(c["name"] for c in data.get("test_commands", [])) or "none"
    raise HarnessError(f"Unknown test command {name!r}; profile test_commands: {names}")


def build_env(data: dict, command: dict, base_env: dict, runner=subprocess.run, root: Path = ROOT) -> tuple[dict, list[str]]:
    env = dict(base_env)
    env.update(command.get("env", {}))
    secrets = []
    for variable, suffix in command.get("secrets", {}).items():
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", variable):
            raise HarnessError(f"Invalid environment variable name {variable!r}")
        value = keychain.read_secret(data, suffix, runner)
        env[variable] = value
        secrets.append(value)
    for variable, alias in command.get("account_passwords", {}).items():  # a test account's stored password (0.7.6)
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", variable):
            raise HarnessError(f"Invalid environment variable name {variable!r}")
        value = account_password(root, alias)
        if value is None:
            raise HarnessError(f"Test account {alias!r} has no password in config/test-accounts.local.json; the tester adds it")
        env[variable] = value
        secrets.append(value)
    return env, secrets


ACCOUNT_PREFIX = "QA_ACCOUNT_"  # QA_ACCOUNT_IDENTIFIER, QA_ACCOUNT_PASSWORD; Maestro reads MAESTRO_-prefixed variables


def account_env(root: Path, alias: str | None, prefix: str = ACCOUNT_PREFIX) -> tuple[dict, list[str]]:
    """The identifier and the stored password of one test account as environment variables of a test process (a Maestro
    flow, an API setup), and the values to mask in its output (0.7.6, rule 9). They never go into a flow, an order, a
    result or a payload file; the flow or the test reads `${<prefix>PASSWORD}` or os.environ. Nothing for an unknown alias
    or an entry without a password: its sign-in waits for the tester."""
    if not alias:
        return {}, []
    entry = next((a for a in account_registry(root) if a.get("alias") == alias), None)
    password = account_password(root, alias) if entry else None
    if entry is None or password is None:
        return {}, []
    env = {f"{prefix}PASSWORD": password}
    if entry.get("identifier"):
        env[f"{prefix}IDENTIFIER"] = str(entry["identifier"])
    return env, [password]


def mask(text: str, secrets: list[str]) -> str:
    for value in sorted(secrets, key=len, reverse=True):
        if len(value) >= 4:
            text = text.replace(value, MASK)
    return text


def working_dir(root: Path, command: dict) -> Path:
    cwd = (Path(root) / command.get("cwd", ".")).resolve()
    if not cwd.is_relative_to(Path(root).resolve().parent):
        raise HarnessError("A test command must run inside the application repository")
    return cwd


def run(root: Path, name: str, extra: list[str], runner=subprocess.run, out=sys.stdout) -> int:
    data = profile_mod.load(root)
    command = find_command(data, name)
    env, secrets = build_env(data, command, os.environ, runner, root)
    with subprocess.Popen(command["command"] + extra, cwd=working_dir(root, command), env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True) as proc:
        for line in proc.stdout:
            out.write(mask(line, secrets))
    return proc.returncode


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0].startswith("-"):
        print(__doc__.strip().splitlines()[2], file=sys.stderr)
        return 2
    name, extra = argv[0], argv[1:]
    if extra and extra[0] == "--":
        extra = extra[1:]
    try:
        return run(ROOT, name, extra)
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
