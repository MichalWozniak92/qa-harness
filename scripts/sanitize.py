"""Sanitization of text before it is stored for roles or sent to a model (rule 25, docs/data-rules.md).

Secrets are always redacted: bearer tokens, JWTs, API-key-like strings, passwords in key=value pairs,
credentials in URLs and sensitive query parameters, card numbers (Luhn) and IBANs. E-mail addresses and
phone numbers are redacted unless the project's `data_rules` keep them. Project-specific patterns come
from `data_rules.extra_patterns`. Redactions are labelled so a reader knows something was removed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

SENSITIVE_KEYS = r"(?:password|passwd|pwd|secret|token|api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|auth|authorization|session|cookie|client[_-]?secret|private[_-]?key|otp|pin)"

PATTERNS = [
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S)),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")),
    ("bearer", re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{16,}")),
    ("url_credentials", re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^\s/:@]+:[^\s/@]+@")),
    ("query_secret", re.compile(rf"(?i)([?&;]{SENSITIVE_KEYS}=)[^&\s#\"']+")),
    ("key_value_secret", re.compile(rf"(?i)(\"?\b{SENSITIVE_KEYS}\b\"?\s*[:=]\s*)(\"[^\"\n]{{3,}}\"|'[^'\n]{{3,}}'|[^\s,;\"'}}]{{3,}})")),
    ("known_token", re.compile(r"\b(?:tstmt_[A-Za-z0-9]{10,}|PMAK-[A-Za-z0-9-]{20,}|ATATT[A-Za-z0-9_=-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[abpr]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9_-]{20,}|AIza[0-9A-Za-z_-]{30,})")),
    ("long_hex", re.compile(r"\b[0-9a-fA-F]{40,}\b")),
    ("iban", re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,3})?\b")),
]
EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
PHONE = re.compile(r"(?<![\w/.-])(?:\+\d{1,3}[\s.-]?)?(?:\(\d{1,4}\)[\s.-]?)?\d{2,4}(?:[\s.-]\d{2,4}){2,4}(?![\w/.-])")
CARD = re.compile(r"\b(?:\d[ -]?){13,19}\b")


@dataclass
class Report:
    counts: dict[str, int] = field(default_factory=dict)

    def add(self, kind: str, n: int = 1) -> None:
        if n:
            self.counts[kind] = self.counts.get(kind, 0) + n

    @property
    def total(self) -> int:
        return sum(self.counts.values())


def _luhn(digits: str) -> bool:
    total, parity = 0, len(digits) % 2
    for index, char in enumerate(digits):
        value = int(char)
        if index % 2 == parity:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def sanitize(text: str | None, rules: dict | None = None, report: Report | None = None) -> str:
    """Return text with secrets (always) and personal data (per rules) replaced by labels."""
    if not text:
        return text or ""
    rules = rules or {}
    report = report if report is not None else Report()
    for name, pattern in PATTERNS:
        if name == "url_credentials":
            text, n = pattern.subn(lambda m: m.group(1) + "[REDACTED:credentials]@", text)
        elif name in {"query_secret", "key_value_secret"}:
            text, n = pattern.subn(lambda m: m.group(1) + f"[REDACTED:{name}]", text)
        elif name == "bearer":
            text, n = pattern.subn(lambda m: m.group(1) + " [REDACTED:token]", text)
        else:
            text, n = pattern.subn(f"[REDACTED:{name}]", text)
        report.add(name, n)

    def card(match: re.Match) -> str:
        digits = re.sub(r"\D", "", match.group(0))
        if 13 <= len(digits) <= 19 and _luhn(digits):
            report.add("card")
            return "[REDACTED:card]"
        return match.group(0)
    text = CARD.sub(card, text)

    if rules.get("redact_emails", True):
        keep = {d.lower() for d in rules.get("keep_email_domains", [])}

        def email(match: re.Match) -> str:
            if match.group(1).lower() in keep:
                return match.group(0)
            report.add("email")
            return "[REDACTED:email]"
        text = EMAIL.sub(email, text)
    if rules.get("redact_phones", True):
        def phone(match: re.Match) -> str:
            digits = re.sub(r"\D", "", match.group(0))
            if len(digits) < 9 or len(digits) > 15 or re.fullmatch(r"(19|20)\d{2}[01]\d[0-3]\d.*", digits):
                return match.group(0)
            report.add("phone")
            return "[REDACTED:phone]"
        text = PHONE.sub(phone, text)
    for extra in rules.get("extra_patterns", []):
        try:
            pattern = re.compile(extra["pattern"])
        except (KeyError, re.error):
            continue
        text, n = pattern.subn(f"[REDACTED:{extra.get('name', 'project')}]", text)
        report.add(extra.get("name", "project"), n)
    return text


def rules_from_profile(data: dict) -> dict:
    return dict(data.get("data_rules") or {})
