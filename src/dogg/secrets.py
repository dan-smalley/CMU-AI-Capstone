"""Secret patterns shared by trace redaction (spec §13) and the boundary check (spec §8.3)."""

from __future__ import annotations

import math
import os
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

REDACTED = "[redacted]"

# Literal values shorter than this are not redacted: they would match ordinary text.
MIN_LITERAL_LENGTH = 6


@dataclass(frozen=True)
class SecretRule:
    name: str
    pattern: re.Pattern[str]
    group: int = 0  # the group holding the secret itself; -1 for the first group that matched


# A key that names a secret, and a value that could be one, for assignments in text and for
# dict entries in structured trace records.
SECRET_KEY = r"[\w.-]*(?:secret|token|passw(?:or)?d|api[_-]?key|access[_-]?key|auth)[\w.-]*"
SECRET_VALUE = r"[A-Za-z0-9+/=_\-.]{20,}"
_SECRET_KEY_RE = re.compile(SECRET_KEY, re.IGNORECASE)
_SECRET_VALUE_RE = re.compile(SECRET_VALUE)
# A field named as a password is redacted whatever its value looks like: passwords are often
# short or low-entropy, and the key alone says what the value is.
_PASSWORD_KEY_RE = re.compile(r"[\w.-]*passw(?:or)?d", re.IGNORECASE)

RULES: tuple[SecretRule, ...] = (
    SecretRule(
        "private_key",
        re.compile(
            r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----.*?"
            r"(?:-----END (?:[A-Z0-9]+ )*PRIVATE KEY-----|\Z)",
            re.DOTALL,
        ),
    ),
    # A password-named assignment, whatever the value's length or entropy (`password=hunter2`).
    SecretRule(
        "password_assignment",
        re.compile(
            r"(?i)\b[\w.-]*passw(?:or)?d[\"']?\s*[:=]\s*"
            # A quoted value is taken whole, escaped quotes included (`"a\"b"`); an unclosed
            # quote runs to the end of the line.
            r"(?:\"((?:[^\"\\\n]|\\.)+)\"?|'((?:[^'\\\n]|\\.)+)'?|([^\s\"',;&]+))"
        ),
        group=-1,
    ),
    SecretRule("bearer_token", re.compile(r"(?i)\bbearer\s+([A-Za-z0-9._~+/\-]{16,}=*)"), group=1),
    SecretRule("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    SecretRule("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_\w{40,})")),
    SecretRule("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}")),
    SecretRule("openai_key", re.compile(r"\bsk-(?!ant-)(?:proj-|svcacct-)?[A-Za-z0-9_\-]{20,}")),
    SecretRule(
        "assigned_secret",
        re.compile(rf"(?i)\b{SECRET_KEY}[\"']?\s*[:=]\s*[\"']?({SECRET_VALUE})[\"']?"),
        group=1,
    ),
)

# High-entropy check for assigned values; ordinary words and paths score lower.
MIN_ENTROPY = 3.5


def shannon_entropy(text: str) -> float:
    if not text:
        return 0.0
    counts = Counter(text)
    total = len(text)
    return -sum(n / total * math.log2(n / total) for n in counts.values())


def is_assigned_secret(key: str, value: object) -> bool:
    """A dict entry to redact: a password field with any scalar value (a string or a number),
    or a string the assigned-secret rule would redact if it were written as text."""
    if _PASSWORD_KEY_RE.fullmatch(key) and _is_scalar_value(value):
        return True
    if not isinstance(value, str):
        return False
    return bool(
        _SECRET_KEY_RE.fullmatch(key)
        and _SECRET_VALUE_RE.fullmatch(value)
        and shannon_entropy(value) >= MIN_ENTROPY
    )


def _is_scalar_value(value: object) -> bool:
    """A value that could itself be a password: a non-empty string or a number (not a bool)."""
    if isinstance(value, bool):
        return False
    return isinstance(value, int | float) or (isinstance(value, str) and bool(value))


@dataclass(frozen=True)
class SecretMatch:
    rule: str
    start: int
    end: int


def find_secrets(text: str) -> list[SecretMatch]:
    """Every span of `text` that matches a secret rule, in order, without overlaps."""
    found: list[SecretMatch] = []
    for rule in RULES:
        for match in rule.pattern.finditer(text):
            group = rule.group
            if group < 0:
                group = next(i for i in range(1, (match.lastindex or 0) + 1) if match.group(i))
            value = match.group(group)
            if rule.name == "assigned_secret" and shannon_entropy(value) < MIN_ENTROPY:
                continue
            found.append(SecretMatch(rule.name, match.start(group), match.end(group)))
    found.sort(key=lambda m: (m.start, -m.end))
    merged: list[SecretMatch] = []
    for item in found:
        if merged and item.start < merged[-1].end:
            continue
        merged.append(item)
    return merged


class Redactor:
    """Replaces known secret values and anything matching the rules with `[redacted]`."""

    def __init__(self, literals: Iterable[str] = ()) -> None:
        values = {v for v in literals if v and len(v) >= MIN_LITERAL_LENGTH}
        # Longest first, so a value containing another is replaced whole.
        self._literals = sorted(values, key=len, reverse=True)

    @classmethod
    def from_env(cls, names: Iterable[str]) -> Redactor:
        return cls(os.environ.get(name, "") for name in names)

    def text(self, value: str) -> str:
        for literal in self._literals:
            value = value.replace(literal, REDACTED)
        matches = find_secrets(value)
        for match in reversed(matches):
            value = value[: match.start] + REDACTED + value[match.end :]
        return value

    def __call__(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {
                self(k) if isinstance(k, str) else k: (
                    REDACTED if isinstance(k, str) and is_assigned_secret(k, v) else self(v)
                )
                for k, v in value.items()
            }
        if isinstance(value, list | tuple):
            return [self(v) for v in value]
        return value
