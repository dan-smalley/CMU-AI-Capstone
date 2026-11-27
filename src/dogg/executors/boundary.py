"""Boundary checks on a run's diff (spec §8.3, §8.4).

`check_diff` reads a unified diff and returns findings. The network, shell, obfuscation and
secret checks look at added lines only, so removing a `requests.` call is no finding. Each
finding carries the added line's number in the new file.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from dogg.models import BoundaryFinding, TaskSpec
from dogg.secrets import find_secrets

# What each check guards against, one sentence, shown under a finding on the gate.
CHECK_PURPOSES: dict[str, str] = {
    "dependency": "New packages bring outside code into the project.",
    "ci_file": "CI files run on every push, often with the repository's secrets.",
    "secret": "A key or token in the diff would be published with the branch.",
    "network_call": "Code that talks to the network can send data out or fetch code in.",
    "shell_call": "Code that starts processes can run anything on the machine.",
    "obfuscation": "Encoded or minified code hides what it does from review.",
    "doc_scope": "A doc run should change only its doc.",
}

GITLEAKS_TIMEOUT = 30
OBFUSCATION_LITERAL = 200  # base64 or hex literals longer than this
MINIFIED_LINE = 500  # source lines longer than this

_MANIFESTS = {
    "package.json",
    "pyproject.toml",
    "composer.json",
    "go.mod",
    "Cargo.toml",
    "Gemfile",
}
_CI_PREFIXES = (".github/workflows/", ".circleci/", ".husky/", ".git/hooks/")
_CI_FILES = (".gitlab-ci.yml",)
_SOURCE_SUFFIXES = {
    ".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".php", ".rb", ".go", ".rs", ".java",
    ".kt", ".swift", ".c", ".cc", ".cpp", ".h", ".cs", ".sh", ".css",
}  # fmt: skip

_NETWORK = re.compile(
    r"\brequests\.|\bhttpx\.|\bfetch\(|axios|Http::|\bcurl\b|\bwget\b|socket"
    r"|urllib\.request|\burlopen\(|http\.client"
)
_SHELL = re.compile(r"\bsubprocess\b|\bos\.system\b|\bexec\(|child_process|shell_exec")
_PHP_BACKTICKS = re.compile(r"`[^`\n]+`")
_LITERAL_RUN = re.compile(rf"[A-Za-z0-9+/]{{{OBFUSCATION_LITERAL + 1},}}={{0,2}}")
# `eval(` on anything but a plain string literal is a built string.
_EVAL = re.compile(r"\beval\(\s*(?![\"'][^\"'+%{]*[\"']\s*\))")


@dataclass
class _File:
    path: str
    old_path: str = ""
    deleted: bool = False
    added: list[tuple[int, str]] = field(default_factory=list)


_QUOTED = r'"(?:[^"\\]|\\.)*"'
_GIT_HEADER = re.compile(rf"diff --git ({_QUOTED}|a/\S.*?) ({_QUOTED}|b/\S.*)$")
_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}


def unquote_path(text: str) -> str:
    """A path as git printed it: C-quoted (with octal bytes) when it has unusual characters."""
    if not (len(text) >= 2 and text.startswith('"') and text.endswith('"')):
        return text
    out = bytearray()
    body, i = text[1:-1], 0
    while i < len(body):
        char = body[i]
        if char == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            if nxt in "01234567" and i + 3 < len(body) + 1 and body[i + 1 : i + 4].isdigit():
                out.append(int(body[i + 1 : i + 4], 8) & 0xFF)
                i += 4
                continue
            out.append(_ESCAPES.get(nxt, ord(nxt)))
            i += 2
            continue
        out += char.encode("utf-8")
        i += 1
    return out.decode("utf-8", errors="replace")


def _side(text: str, prefix: str) -> str:
    """One side of a header or ---/+++ line, unquoted, without its a/ or b/ prefix."""
    return unquote_path(text).removeprefix(prefix)


def _parse(diff: str) -> list[_File]:
    """The files a unified diff touches, with each added line and its number in the new file."""
    files: list[_File] = []
    current: _File | None = None
    old_left = new_left = 0
    new_line = 0
    for line in diff.splitlines():
        if old_left > 0 or new_left > 0:
            if line.startswith("+"):
                if current is not None:
                    current.added.append((new_line, line[1:]))
                new_line += 1
                new_left -= 1
            elif line.startswith("-"):
                old_left -= 1
            elif line.startswith("\\"):
                pass
            else:
                new_line += 1
                old_left -= 1
                new_left -= 1
            continue
        if line.startswith("diff --git "):
            match = _GIT_HEADER.match(line)
            if match:
                current = _File(_side(match.group(2), "b/"), old_path=_side(match.group(1), "a/"))
            else:
                current = _File(line[len("diff --git ") :])
            files.append(current)
        elif current is not None and line.startswith(("rename from ", "copy from ")):
            current.old_path = unquote_path(line.split(" from ", 1)[1])
        elif current is not None and line.startswith(("rename to ", "copy to ")):
            current.path = unquote_path(line.split(" to ", 1)[1])
        elif current is not None and line.startswith("--- "):
            source = line[4:].split("\t")[0]
            if source != "/dev/null":
                current.old_path = _side(source, "a/")
        elif current is not None and line.startswith("+++ "):
            target = line[4:].split("\t")[0]
            current.deleted = target == "/dev/null"
            current.path = current.old_path if current.deleted else _side(target, "b/")
        elif match := re.match(r"@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line):
            old_left = int(match.group(1) or 1)
            new_line = int(match.group(2))
            new_left = int(match.group(3) or 1)
    return files


def _is_manifest(path: str) -> bool:
    name = PurePosixPath(path).name
    return (
        name in _MANIFESTS
        or "lock" in name.lower()
        or (name.startswith("requirements") and name.endswith(".txt"))
    )


def _is_ci(path: str) -> bool:
    return path.startswith(_CI_PREFIXES) or PurePosixPath(path).name in _CI_FILES


# --- dependencies -----------------------------------------------------------------------------

_PEP508 = re.compile(
    r"""["']([A-Za-z][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(?:[<>=!~;@ (].*)?["']"""
)
_NPM_VERSION = re.compile(r"^(?:[\^~<>=*]|\d|latest$|(?:git|https?|file|npm|workspace|link):)")
_NPM_SKIP = {"name", "version", "description", "main", "license", "type", "author", "homepage"}
_REQUIREMENT = re.compile(r"^([A-Za-z][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(?:[<>=!~;@ (]|$)")
_CARGO = re.compile(r'^([A-Za-z][A-Za-z0-9_-]*)\s*=\s*(?:"\d|\{)')
_CARGO_SKIP = {"version", "edition", "name", "authors", "description", "license", "rust-version"}


def _added_packages(path: str, added: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """The packages a manifest's added lines name, as (line, name). A heuristic: it reads lines,
    not the parsed file, so a dependency table the diff only partly shows is read as far as it
    goes."""
    name = PurePosixPath(path).name
    found: list[tuple[int, str]] = []
    for number, text in added:
        stripped = text.strip()
        if not stripped or stripped.startswith(("#", "//")):
            continue
        if name == "pyproject.toml":
            # A list item (`"pkg>=1",`) or an inline `dependencies = [...]` list.
            if stripped.startswith(('"', "'")) or re.match(
                r"[\w-]*dependencies\s*=\s*\[", stripped
            ):
                found += [(number, m.group(1)) for m in _PEP508.finditer(stripped)]
        elif name.startswith("requirements") and name.endswith(".txt"):
            if not stripped.startswith("-") and (m := _REQUIREMENT.match(stripped)):
                found.append((number, m.group(1)))
        elif name in {"package.json", "composer.json"}:
            # Every "name": "version" pair on the line, so a compact object counts too.
            for m in re.finditer(r'"([^"]+)"\s*:\s*"([^"]*)"', stripped):
                if m.group(1) not in _NPM_SKIP and _NPM_VERSION.match(m.group(2)):
                    found.append((number, m.group(1)))
        elif name == "Cargo.toml":
            if (m := _CARGO.match(stripped)) and m.group(1) not in _CARGO_SKIP:
                found.append((number, m.group(1)))
        elif name == "Gemfile":
            if m := re.match(r"gem\s+[\"']([^\"']+)[\"']", stripped):
                found.append((number, m.group(1)))
        elif name == "go.mod" and (m := re.match(r"(?:require\s+)?([\w.\-/~]+)\s+v\d", stripped)):
            found.append((number, m.group(1)))
    return found


def _normalize(name: str) -> str:
    """Case, `-`/`_`/`.` and trailing punctuation do not tell packages apart."""
    return re.sub(r"[-_.]+", "-", name.lower().strip(".-/"))


def _in_plan(package: str, plan_text: str | None) -> bool:
    if plan_text is None:
        return False
    words = re.findall(r"[A-Za-z0-9._@/-]+", plan_text)
    return _normalize(package) in {_normalize(word) for word in words}


def _dependency_finding(file: _File, plan_text: str | None) -> BoundaryFinding:
    unplanned = [
        (number, name)
        for number, name in _added_packages(file.path, file.added)
        if not _in_plan(name, plan_text)
    ]
    if unplanned:
        names = ", ".join(sorted({name for _, name in unplanned}))
        return BoundaryFinding(
            check="dependency",
            severity="block",
            path=file.path,
            line=unplanned[0][0],
            detail=f"Adds a package the stage plan does not name: {names}.",
        )
    return BoundaryFinding(
        check="dependency",
        severity="warn",
        path=file.path,
        line=None,
        detail="Changes a dependency manifest or lockfile.",
    )


# --- secrets ----------------------------------------------------------------------------------


def _gitleaks(lines: list[tuple[str, int, str]]) -> list[tuple[str, int, str]] | None:
    """Run gitleaks on the added lines. Returns (path, line, rule), or None when it is not on
    PATH or its report cannot be read, so the caller falls back to the built-in rules."""
    binary = shutil.which("gitleaks")
    if binary is None:
        return None
    text = "".join(f"{content}\n" for _, _, content in lines)
    command = [binary, "stdin", "--report-format", "json", "--report-path", "-", "--exit-code", "0"]
    command += ["--no-banner", "--no-color"]
    try:
        done = subprocess.run(
            command, input=text, capture_output=True, text=True, timeout=GITLEAKS_TIMEOUT
        )
        if done.returncode != 0:
            return None
        report = json.loads(done.stdout) if done.stdout.strip() else []
        found = []
        for item in report:
            path, number, _ = lines[int(item["StartLine"]) - 1]
            found.append((path, number, str(item.get("RuleID", "gitleaks"))))
        return found
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError, TypeError):
        return None


def _builtin_secrets(lines: list[tuple[str, int, str]]) -> list[tuple[str, int, str]]:
    return [
        (path, number, match.rule)
        for path, number, content in lines
        for match in find_secrets(content)
    ]


# --- the checks -------------------------------------------------------------------------------


def _line_findings(file: _File) -> list[BoundaryFinding]:
    findings: list[BoundaryFinding] = []
    suffix = PurePosixPath(file.path).suffix.lower()
    for number, text in file.added:
        if _NETWORK.search(text):
            findings.append(
                BoundaryFinding(
                    check="network_call",
                    severity="warn",
                    path=file.path,
                    line=number,
                    detail="Added line calls an HTTP client or socket.",
                )
            )
        if _SHELL.search(text) or (suffix == ".php" and _PHP_BACKTICKS.search(text)):
            findings.append(
                BoundaryFinding(
                    check="shell_call",
                    severity="warn",
                    path=file.path,
                    line=number,
                    detail="Added line spawns a process.",
                )
            )
        reason = None
        if _LITERAL_RUN.search(text):
            reason = f"a base64 or hex literal over {OBFUSCATION_LITERAL} characters"
        elif _EVAL.search(text):
            reason = "eval( on a built string"
        elif len(text) > MINIFIED_LINE and suffix in _SOURCE_SUFFIXES:
            reason = f"a source line over {MINIFIED_LINE} characters (minified?)"
        if reason:
            findings.append(
                BoundaryFinding(
                    check="obfuscation",
                    severity="block",
                    path=file.path,
                    line=number,
                    detail=f"Added line holds {reason}.",
                )
            )
    return findings


def _doc_scope_ok(path: str, doc_path: str | None) -> bool:
    if doc_path is None:
        return False
    if path == doc_path:
        return True
    doc = PurePosixPath(doc_path)
    return path.endswith(".mmd") and str(PurePosixPath(path).parent) == str(doc.parent)


def check_diff(diff: str, *, task: TaskSpec, plan_text: str | None) -> list[BoundaryFinding]:
    """The §8.3 findings for `diff`, in file order, then by line and check.

    `plan_text` is the stage plan's text; a package added to a manifest that it does not name is
    a `block`. With `task.kind == "doc"`, any path but the doc and `*.mmd` files beside it is a
    `block` (§8.4).
    """
    files = _parse(diff)
    findings: list[BoundaryFinding] = []
    for file in files:
        mine: list[BoundaryFinding] = []
        # A rename or copy touches both paths: moving a workflow away changes CI too.
        paths = [p for p in dict.fromkeys((file.old_path, file.path)) if p]
        ci = next((p for p in paths if _is_ci(p)), None)
        outside = [p for p in paths if not _doc_scope_ok(p, task.doc_path)]
        if ci is not None:
            mine.append(
                BoundaryFinding(
                    check="ci_file",
                    severity="block",
                    path=ci,
                    detail="Changes CI configuration or a git hook.",
                )
            )
        elif task.kind == "doc" and outside:
            mine.append(
                BoundaryFinding(
                    check="doc_scope",
                    severity="block",
                    path=outside[0],
                    detail=f"A doc run may write only {task.doc_path} and *.mmd files beside it.",
                )
            )
        if _is_manifest(file.path):
            mine.append(_dependency_finding(file, plan_text))
        mine += _line_findings(file)
        mine.sort(key=lambda f: (f.line is not None, f.line or 0, f.check))
        findings += mine

    added = [(file.path, number, text) for file in files for number, text in file.added]
    hits = _gitleaks(added) if added else []
    if hits is None:
        hits = _builtin_secrets(added)
    secrets = [
        BoundaryFinding(
            check="secret",
            severity="block",
            path=path,
            line=number,
            detail=f"Added line looks like a secret ({rule}).",
        )
        for path, number, rule in hits
    ]
    order = {file.path: i for i, file in enumerate(files)}
    findings += secrets
    # Stable: file order first; within a file the checks above, secrets by line after them.
    findings.sort(key=lambda f: order.get(f.path, len(order)))
    return findings
