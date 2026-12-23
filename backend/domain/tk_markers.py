"""Deterministic ``[TK]`` placeholder marker scanner and stripper (ADR-031, WRT-003).

Matches standard journalist/novelist "to come" placeholders embedded in prose:
- ``[TK]``
- ``[TK: verify harbor depth]``
- ``[TK - add Mara's reaction]``
- ``[[TK: check timeline]]``
- ``[[TK]]``

Pure, linear-time regex over text with exact character offsets so the studio can
jump directly to each marker and the manuscript compiler can warn, strip, or refuse.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Matches [TK], [TK: note], [TK - note], [[TK]], [[TK: note]] without matching [TKN] or [TKP].
_TK_RE = re.compile(
    r"(?P<double>\[\[\s*TK(?:\s*[:\-–—]\s*(?P<double_note>[^\]\n]{0,300}))?\s*\]\])"
    r"|(?P<single>\[\s*TK(?:\s*[:\-–—]\s*(?P<single_note>[^\]\n]{0,300}))?\s*\])",
    re.IGNORECASE,
)

# Story bible inline reference marks (@"Name", [[Name]], @Name) stripped to plain prose.
_STORY_MARK_RE = re.compile(
    r"@\"(?P<quoted>[^\"\n]{1,120})\""
    r"|\[\[(?P<bracket>(?!\s*TK\b)[^\[\]\n]{1,120})\]\]"
    r"|(?<![\w@])@(?P<word>[^\W\d_][\w'’\-]{0,60})",
    re.UNICODE | re.IGNORECASE,
)


@dataclass(frozen=True)
class TkMarker:
    """One ``[TK]`` placeholder discovered inside a piece of text."""

    start: int
    end: int
    raw: str
    note: str
    snippet: str
    line_number: int


def _make_snippet(text: str, start: int, end: int, radius: int = 70) -> str:
    lo = max(0, start - radius)
    hi = min(len(text), end + radius)
    chunk = " ".join(text[lo:hi].split())
    prefix = "…" if lo > 0 else ""
    suffix = "…" if hi < len(text) else ""
    return f"{prefix}{chunk}{suffix}"


def scan_tk_markers(text: str) -> list[TkMarker]:
    """Return every ``[TK]`` placeholder in ``text`` with exact character offsets."""
    if not text:
        return []
    found: list[TkMarker] = []
    for match in _TK_RE.finditer(text):
        start, end = match.span()
        note_raw = match.group("double_note") or match.group("single_note") or ""
        note = " ".join(note_raw.split()).strip()
        line_number = text.count("\n", 0, start) + 1
        found.append(
            TkMarker(
                start=start,
                end=end,
                raw=match.group(0),
                note=note,
                snippet=_make_snippet(text, start, end),
                line_number=line_number,
            )
        )
    return found


def strip_tk_markers(text: str) -> str:
    """Remove all ``[TK]`` markers cleanly, collapsing leftover spaces on each line."""
    if not text:
        return ""
    removed = _TK_RE.sub("", text)
    # Collapse repeated spaces and stray space before punctuation while preserving paragraph breaks.
    lines = [
        re.sub(r"\s+([.,;:!?])", r"\1", re.sub(r"[ \t]{2,}", " ", line)).strip(" \t")
        for line in removed.splitlines()
    ]
    return "\n".join(lines)


def strip_story_marks(text: str) -> str:
    """Convert Novel Engine reference marks (@"Name", [[Name]], @Name) to plain prose."""
    if not text:
        return ""

    def _plain(match: re.Match[str]) -> str:
        return match.group("quoted") or match.group("bracket") or match.group("word") or ""

    return _STORY_MARK_RE.sub(_plain, text)


__all__ = [
    "TkMarker",
    "scan_tk_markers",
    "strip_story_marks",
    "strip_tk_markers",
]
