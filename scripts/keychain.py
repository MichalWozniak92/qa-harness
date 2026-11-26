"""The only module that reads the login keychain (rule 64, gate 25).

Entries are named qa-harness.<project_slug>.<service> with the service login in the account field
(decision 2026-11-26). Service names are always built from the profile, so a wrapper can never read
another project's entry. Values are returned to the calling process only, never printed.
"""
from __future__ import annotations

import re
import subprocess

from scripts import profile as profile_mod
from scripts.common import HarnessError

ADD_HINT = ('security add-generic-password -U -s {service} -a "<login>" -w "$(pbpaste)"   '
            '# copy the token first; never use the interactive -w prompt (it truncated a 192-character token)')


def service_name(data: dict, suffix: str) -> str:
    return profile_mod.keychain_service(data, suffix)


def assert_namespace(data: dict, service: str) -> None:
    prefix = f"qa-harness.{data.get('project_slug') or '?'}."
    if not service.startswith(prefix) or service.count(".") != 2:
        raise HarnessError(f"Keychain access outside the project namespace {prefix}* is refused (rule 64)")


def _security(args: list[str], runner) -> subprocess.CompletedProcess:
    try:
        return runner(["/usr/bin/security", *args], capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired:
        raise HarnessError("The keychain did not answer in 20 s: macOS is probably showing an access dialog for this entry; "
                           "click 'Always Allow' (entries saved in Keychain Access need it once) and try again") from None


def entry_exists(data: dict, suffix: str, runner=subprocess.run) -> bool:
    """Check presence without reading the secret (attributes are discarded)."""
    service = service_name(data, suffix)
    assert_namespace(data, service)
    return _security(["find-generic-password", "-s", service], runner).returncode == 0


def read_account(data: dict, suffix: str, runner=subprocess.run) -> str:
    """The login stored in the entry's account field (Atlassian e-mail, testomat.io project ID). Not a secret."""
    service = service_name(data, suffix)
    assert_namespace(data, service)
    proc = _security(["find-generic-password", "-s", service], runner)
    if proc.returncode != 0:
        raise HarnessError(f"Keychain entry {service} is missing. Add it yourself with:\n  " + ADD_HINT.format(service=service))
    match = re.search(r'"acct"<blob>=(?:0x([0-9A-Fa-f]+)\s+)?"(.*)"', proc.stdout)
    if not match:
        raise HarnessError(f"Keychain entry {service} has no account; save the service login in the account field")
    return bytes.fromhex(match.group(1)).decode("utf-8") if match.group(1) else match.group(2)


def read_secret(data: dict, suffix: str, runner=subprocess.run) -> str:
    service = service_name(data, suffix)
    assert_namespace(data, service)
    proc = _security(["find-generic-password", "-s", service, "-w"], runner)
    if proc.returncode != 0:
        raise HarnessError(f"Keychain entry {service} is missing. Add it yourself with:\n  " + ADD_HINT.format(service=service))
    value = proc.stdout.rstrip("\n")
    if not value:
        raise HarnessError(f"Keychain entry {service} is empty")
    return value
