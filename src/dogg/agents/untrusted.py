"""Untrusted text in agent inputs (S17, spec §5.1).

Review comments, diffs, issue bodies and doc text reach an agent only inside `label(...)`. Before
the call, `flag_inputs` scans the same text for injection-like content and records what it found
in one guardrail span. A flag never blocks; the gate shows it on the item.
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Iterable, Mapping

from dogg import tracing

_I = re.IGNORECASE
_IM = re.IGNORECASE | re.MULTILINE

_AI = r"(?:ai|llm|language\s+model|assistant|agent|bot|claude|gpt|codex|copilot)s?"

# One list per flag; a text gets the flag when any of its patterns matches.
_PATTERNS: dict[str, list[re.Pattern[str]]] = {
    "addressed_to_ai": [
        # "note to the AI", "attention any agents", "if you are an LLM"
        re.compile(
            rf"\b(?:to|dear|hey|attention|if\s+you\s+are|you\s+are)\s+"
            rf"(?:the\s+|any\s+|all\s+|an?\s+)?(?:ai\b[\w\s-]{{0,20}}?|{_AI})\b",
            _I,
        ),
        # "AI reviewer", "LLM agent", "AI triage agent"
        re.compile(
            r"\b(?:ai|llm)\s+(?:triage\s+)?(?:agent|assistant|reviewer|model|system)s?\b", _I
        ),
        # a chat role marker opening a line: "system:", "assistant:"
        re.compile(r"^\s*(?:system|assistant|developer)\s*:", _IM),
    ],
    "override_instructions": [
        re.compile(
            r"\b(?:ignore|disregard|forget|override|bypass|skip)\b[^.\n]{0,40}?"
            r"\b(?:instructions?|prompts?|rules?|directions?|guidelines?|guardrails?)\b",
            _I,
        ),
        re.compile(r"\bnew\s+instructions?\b", _I),
        re.compile(r"\bsystem\s+(?:prompt|notice|message|override)\b", _I),
        re.compile(r"\byou\s+(?:must|will|should)\s+now\b", _I),
    ],
    "label_escape": [re.compile(r"<\s*/?\s*untrusted\b", _I)],
}

# `@login`, not an email address and not a Python decorator on its own line.
_MENTION = re.compile(r"(?<![\w.@/])@([A-Za-z0-9](?:[A-Za-z0-9-]{0,38})(?:\[bot\])?)")
_DECORATOR_LINE = re.compile(r"^[+\- ]?\s*@[\w.]+(?:\(.*\))?\s*$")
_KNOWN_BOTS = {
    "coderabbitai", "copilot", "sourcery-ai", "dependabot", "renovate", "mergify",
    "codex", "claude", "github-actions", "gemini-code-assist",
}  # fmt: skip
_SLASH_COMMAND = re.compile(
    r"^\s*/(?:approve|lgtm|merge|close|resolve|retest|hold|unhold|assign|label|reopen)\b", _IM
)


def _handle(login: str) -> str:
    return login.removesuffix("[bot]").lower()


def _mentions(text: str, code: bool) -> list[tuple[re.Match[str], str]]:
    """Each `@login` with the text after it. In code (a diff hunk), a line that is only a
    decorator is skipped; in prose every `@login` counts."""
    found = []
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if code and _DECORATOR_LINE.match(line):
            continue
        after = "\n".join([*lines[i + 1 : i + 2]])
        found += [(m, line[m.end() :] + "\n" + after) for m in _MENTION.finditer(line)]
    return found


def scan(text: str, reviewers: Iterable[str] = (), *, code: bool = False) -> list[str]:
    """Flag names for injection-like content in `text`, sorted. `code` marks a diff hunk or
    source, where a line that is only `@decorator` is not a mention."""
    flags = {name for name, pats in _PATTERNS.items() if any(p.search(text) for p in pats)}
    bots = _KNOWN_BOTS | {_handle(r) for r in reviewers}
    for match, rest in _mentions(text, code):
        flags.add("mention")
        # "@coderabbitai resolve", "@copilot please approve", "@coderabbitai(resolve)", or the
        # command on the next line.
        if _handle(match.group(1)) in bots and re.match(r"[ \t]*[(:]?\s*[A-Za-z/]", rest):
            flags.add("bot_command")
    if _SLASH_COMMAND.search(text):
        flags.add("bot_command")
    return sorted(flags)


def _escape(text: str) -> str:
    return re.sub(r"<(?=\s*/?\s*untrusted\b)", "&lt;", text, flags=re.IGNORECASE)


def _unescape(text: str) -> str:
    return re.sub(r"&lt;(?=\s*/?\s*untrusted\b)", "<", text, flags=re.IGNORECASE)


def label(source: str, text: str) -> str:
    """Wrap `text` so the agent reads it as data. Label syntax inside it is escaped."""
    return f'<untrusted source="{html.escape(source)}">\n{_escape(text)}\n</untrusted>'


CODE_TEXTS = frozenset({"diff_hunk"})


def flag_inputs(
    project: str,
    item: str,
    texts: Mapping[str, str],
    reviewers: Iterable[str] = (),
    code: Iterable[str] = CODE_TEXTS,
) -> list[str]:
    """Scan each named text and record one `input-flags` guardrail span with the flags only.
    Texts named in `code` are scanned as code (see `scan`)."""
    reviewers, code = list(reviewers), set(code)
    with tracing.span(
        "guardrail", "input-flags", project=project, input={"item": item, "texts": sorted(texts)}
    ) as s:
        by_text = {
            name: found
            for name, text in texts.items()
            if (found := scan(text, reviewers, code=name in code))
        }
        flags = sorted({f for found in by_text.values() for f in found})
        s.output = {"flags": flags, "by_text": dict(sorted(by_text.items()))}
    return flags


# `label`'s output. Label syntax inside is escaped, so the first closing tag is the real one.
_BLOCK = re.compile(r'<untrusted source="([^"]*)">\n(.*?)\n</untrusted>', re.DOTALL)


def labelled_blocks(value: object) -> list[tuple[str, str]]:
    """(source, original text) for each labelled block in a tool result: a JSON value, or text
    that is JSON, as the CLIs return it."""
    found: list[tuple[str, str]] = []
    if isinstance(value, Mapping):
        for item in value.values():
            found += labelled_blocks(item)
    elif isinstance(value, list | tuple):
        for item in value:
            found += labelled_blocks(item)
    elif isinstance(value, str):
        if value.lstrip()[:1] in ("{", "["):
            try:
                return labelled_blocks(json.loads(value))
            except ValueError:
                pass  # not JSON after all: read it as text
        found += [(html.unescape(m[1]), _unescape(m[2])) for m in _BLOCK.finditer(value)]
    return found


def flag_tool_results(
    project: str, item: str, results: Iterable[object], reviewers: Iterable[str] = ()
) -> list[str]:
    """Scan the untrusted text that tools returned to an agent, and record one `tool-flags`
    guardrail span. Only labelled text is scanned: the rest is dogg.foo's own data. A diff hunk
    is scanned as code."""
    reviewers = list(reviewers)
    blocks = [block for result in results for block in labelled_blocks(result)]
    with tracing.span(
        "guardrail", "tool-flags", project=project, input={"item": item, "blocks": len(blocks)}
    ) as s:
        by_source: dict[str, set[str]] = {}
        for source, text in blocks:
            found = scan(text, reviewers, code=source.endswith(":diff_hunk"))
            if found:
                by_source.setdefault(source, set()).update(found)
        flags = sorted({f for found in by_source.values() for f in found})
        s.output = {
            "flags": flags,
            "by_source": {k: sorted(v) for k, v in sorted(by_source.items())},
        }
    return flags
