"""The only module that reads the login keychain (rule 64, gate 25).

Entries are named qa-harness.<project_slug>.<service> with the service login in the account field
(decision 2026-11-26). Service names are always built from the profile, so a wrapper can never read
another project's entry. Values are returned to the calling process only, never printed.
"""
from __future__ import annotations

import re
import subprocess
import sys

from scripts import profile as profile_mod
from scripts.common import HarnessError

ADD_HINT = ('security add-generic-password -U -s {service} -a "<login>" -w "$(pbpaste | LC_ALL=C tr -d \'[:cntrl:]\')"   '
            '# copy the token first; tr drops control characters; never use the interactive -w prompt (it truncated a '
            '192-character token)')
# `security -w` prints a value that holds a non-printable byte as hex (0.7.5: a 192-character token plus one control
# byte came out as 386 hex characters; curl still worked because argv ends at NUL, the harness sent the byte along).
HEX_OUTPUT = re.compile(r"^(?:[0-9A-Fa-f]{2})+$")
EDGE = "".join(chr(c) for c in range(0x21)) + "\x7f"  # whitespace and control characters
EDGE_BYTES = EDGE.encode("ascii")
_warned: set[str] = set()


def clean_secret(printed: str) -> tuple[str, bool]:
    """The secret in `security -w` output and whether it had to be cleaned (whitespace or control characters around it).
    Hex output is decoded only when it holds a non-printable byte and is printable text once its edges are trimmed: a
    legitimate hex secret decodes to random bytes that are not such text, so it stays as stored."""
    value = printed.removesuffix("\n")  # the newline security adds
    if HEX_OUTPUT.match(value):
        raw = bytes.fromhex(value)
        trimmed = raw.strip(EDGE_BYTES)
        if trimmed and any(b < 0x20 or b >= 0x7f for b in raw):
            try:
                text = trimmed.decode("utf-8")
            except UnicodeDecodeError:
                text = ""
            if text.isprintable() and text:
                return text, len(trimmed) != len(raw)
    clean = value.strip(EDGE)
    return clean, clean != value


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
    value, cleaned = clean_secret(proc.stdout)
    if not value:
        raise HarnessError(f"Keychain entry {service} is empty")
    if cleaned and service not in _warned:  # the service only, never the value
        _warned.add(service)
        print(f"Warning: keychain entry {service} holds whitespace or control characters around the secret; the harness "
              "uses the value without them. Store it cleanly:\n  " + ADD_HINT.format(service=service), file=sys.stderr)
    return value
