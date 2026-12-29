"""Frontend CSS and TypeScript/TSX checks for scripts.ci.slop_scan."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

FRONTEND_SRC = Path("frontend/src")

# Transport modules permitted to invoke fetch() directly.
FETCH_ALLOWLIST = frozenset(
    {
        "frontend/src/api/client.ts",
        "frontend/src/lib/reauth.ts",
    }
)

_STYLE_OPEN_RE = re.compile(r"\bstyle=\{\{")
_STYLE_PAIR_VALUE_RE = re.compile(
    r"""(?:[a-zA-Z_$][\w$]*|'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")\s*:\s*"""
    r"""(?:'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|-?\d+(?:\.\d+)?|undefined|null|true|false)"""
)

_TS_MULTILINE_EMPTY_CATCH_RE = re.compile(r"\bcatch\s*(?:\([^)]*\))?\s*\{\s*\}", re.S)
_TS_MULTILINE_CLICKABLE_RE = re.compile(r"<(div|span|li|p)\b[^>]*\bonClick=", re.S)
_TS_FETCH_RE = re.compile(r"(?<![.\w])(?:(?:window|globalThis)\.)?fetch\s*\(")
_TS_UNSAFE_EXEC_RE = re.compile(r"\b(?:eval|new\s+Function)\s*\(|\.innerHTML\s*=")
_TS_INDEX_KEY_RE = re.compile(r"\bkey=\{(i|idx|index|pos|position)\}")


class _FindingCtor(Protocol):
    def __call__(
        self, severity: str, rule_id: str, path: str, line: int, message: str
    ) -> object: ...


def _extract_style_body(text: str, start: int) -> str | None:
    """Return content inside `style={{ ... }}` starting right after `{{`, or None if unbalanced."""
    depth = 2
    idx = start
    quote: str | None = None
    while idx < len(text) and depth > 0:
        ch = text[idx]
        if quote:
            if ch == "\\" and idx + 1 < len(text):
                idx += 2
                continue
            if ch == quote:
                quote = None
            idx += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : idx - 1]
        idx += 1
    return None


def _is_static_style_body(body: str) -> bool:
    stripped = body.strip()
    if not stripped:
        return True
    if "${" in stripped or "?" in stripped or "(" in stripped:
        return False
    pos = 0
    while pos < len(stripped):
        match = _STYLE_PAIR_VALUE_RE.match(stripped, pos)
        if not match:
            return False
        pos = match.end()
        while pos < len(stripped) and stripped[pos] in " \t\r\n,":
            pos += 1
    return True


def _line_number(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def scan_css_files(
    iter_files: Callable[[tuple[str, ...], tuple[str, ...]], list[Path]],
    rel_fn: Callable[[Path], str],
    make_finding: _FindingCtor,
) -> tuple[set[str], list]:
    findings: list = []
    defined_vars: set[str] = set()
    css_contents: list[tuple[str, str]] = []
    for css_file in iter_files((FRONTEND_SRC.as_posix(),), (".css",)):
        css_text = css_file.read_text(encoding="utf-8")
        css_contents.append((rel_fn(css_file), css_text))
        defined_vars.update(re.findall(r"(--[a-zA-Z0-9_-]+)\s*:", css_text))
    for css_rel, css_text in css_contents:
        for lineno, line in enumerate(css_text.splitlines(), start=1):
            for match in re.finditer(r"var\((--[a-zA-Z0-9_-]+)(?:\s*,|\))", line):
                var_name = match.group(1)
                if var_name not in defined_vars and "," not in match.group(0):
                    findings.append(
                        make_finding(
                            "hard",
                            "SLOP-063",
                            css_rel,
                            lineno,
                            f"Undefined CSS variable 'var({var_name})'",
                        )
                    )
    return defined_vars, findings


def _scan_ts_multiline(rel: str, text: str, make_finding: _FindingCtor) -> list:
    findings: list = []
    for match in _TS_MULTILINE_EMPTY_CATCH_RE.finditer(text):
        findings.append(
            make_finding(
                "advisory",
                "SLOP-002",
                rel,
                _line_number(text, match.start()),
                "Empty catch {} block silently swallows error",
            )
        )
    for match in _TS_MULTILINE_CLICKABLE_RE.finditer(text):
        findings.append(
            make_finding(
                "advisory",
                "SLOP-064",
                rel,
                _line_number(text, match.start()),
                "Non-semantic clickable element (<div/span/li/p onClick>); prefer <button>",
            )
        )
    for match in _STYLE_OPEN_RE.finditer(text):
        body = _extract_style_body(text, match.end())
        if body is not None and _is_static_style_body(body):
            findings.append(
                make_finding(
                    "hard",
                    "SLOP-062",
                    rel,
                    _line_number(text, match.start()),
                    "Static inline style={{...}}; move to a CSS class or design token",
                )
            )
    return findings


def _scan_ts_prod_line(
    rel: str,
    lineno: int,
    line: str,
    defined_vars: set[str] | None,
    meta_comment_re: re.Pattern[str],
    make_finding: _FindingCtor,
) -> list:
    findings: list = []
    stripped = line.strip()
    if stripped.startswith("//") and meta_comment_re.search(stripped):
        findings.append(
            make_finding(
                "hard", "SLOP-069", rel, lineno, f"Meta/changelog comment: {stripped[:80]}"
            )
        )
    if re.search(r"\bas\s+any\b", line):
        findings.append(
            make_finding("hard", "SLOP-010", rel, lineno, "Unsafe 'as any' type assertion")
        )
    if re.search(r"\bas\s+unknown\s+as\b", line):
        findings.append(
            make_finding(
                "advisory",
                "SLOP-010",
                rel,
                lineno,
                "Double cast 'as unknown as' bypasses type safety",
            )
        )
    if "dangerouslySetInnerHTML" in line or _TS_UNSAFE_EXEC_RE.search(line):
        findings.append(
            make_finding(
                "hard",
                "SLOP-075",
                rel,
                lineno,
                "Unsafe dynamic HTML/script execution surface",
            )
        )
    if re.search(r"\bconsole\.(log|debug)\s*\(", line):
        findings.append(
            make_finding(
                "hard",
                "SLOP-026",
                rel,
                lineno,
                "Leftover console.log/debug in production frontend code",
            )
        )
    if rel not in FETCH_ALLOWLIST and _TS_FETCH_RE.search(line):
        findings.append(
            make_finding(
                "hard",
                "SLOP-060",
                rel,
                lineno,
                "Direct fetch() outside frontend API/reauth transport layer",
            )
        )
    if re.search(r"confirmed_tokens\s*:\s*\d+", line):
        findings.append(
            make_finding(
                "hard",
                "SLOP-078",
                rel,
                lineno,
                "Hardcoded confirmed_tokens bypasses author spend confirmation",
            )
        )
    if _TS_INDEX_KEY_RE.search(line):
        findings.append(
            make_finding("advisory", "SLOP-059", rel, lineno, "Array index used as React key")
        )
    if "exhaustive-deps" in line:
        findings.append(
            make_finding(
                "advisory", "SLOP-055", rel, lineno, "Suppressed react-hooks/exhaustive-deps"
            )
        )
    if defined_vars:
        for match in re.finditer(r"var\((--[a-zA-Z0-9_-]+)(?:\s*,|\))", line):
            var_name = match.group(1)
            if var_name not in defined_vars and "," not in match.group(0):
                findings.append(
                    make_finding(
                        "hard",
                        "SLOP-063",
                        rel,
                        lineno,
                        f"Undefined CSS variable 'var({var_name})'",
                    )
                )
    return findings


def scan_ts_source(
    rel: str,
    text: str,
    *,
    meta_comment_re: re.Pattern[str],
    make_finding: _FindingCtor,
    defined_vars: set[str] | None = None,
    is_test: bool = False,
) -> list:
    findings: list = []
    lines = text.splitlines()
    if not is_test and len(lines) > 650:
        findings.append(
            make_finding(
                "advisory", "SLOP-034", rel, 1, f"Large TS/TSX file ({len(lines)} lines > 650)"
            )
        )
    if not is_test:
        findings.extend(_scan_ts_multiline(rel, text, make_finding))
    for lineno, line in enumerate(lines, start=1):
        if re.search(r"@ts-ignore\b|@ts-nocheck\b", line):
            findings.append(
                make_finding(
                    "hard", "SLOP-011", rel, lineno, "Unexplained @ts-ignore / @ts-nocheck"
                )
            )
        if not is_test:
            findings.extend(
                _scan_ts_prod_line(rel, lineno, line, defined_vars, meta_comment_re, make_finding)
            )
        elif re.search(r"\b(it|test|describe)\.skip\s*\(", line):
            findings.append(
                make_finding("advisory", "SLOP-084", rel, lineno, "Skipped frontend test")
            )
    return findings
