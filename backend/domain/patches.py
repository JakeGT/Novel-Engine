"""Quote-anchored targeted patch relocation (ADR-027).

Every inline comment or proposed edit stores a ``TextAnchor`` (version, offsets,
exact quote, and short prefix/suffix context). Relocation never guesses when a
passage moved ambiguously: if the quote cannot be placed uniquely, callers return
``409 stale_anchor`` instead of patching the wrong sentence.
"""

from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher

CONTEXT_CHARS = 60
MIN_CONTEXT_SIMILARITY = 0.65


@dataclass(frozen=True)
class TextAnchor:
    version_id: str
    start: int
    end: int
    quote: str
    prefix: str = ""
    suffix: str = ""


def make_anchor(content: str, version_id: str, start: int, end: int) -> TextAnchor:
    safe_start = max(0, min(start, len(content)))
    safe_end = max(safe_start, min(end, len(content)))
    return TextAnchor(
        version_id=version_id,
        start=safe_start,
        end=safe_end,
        quote=content[safe_start:safe_end],
        prefix=content[max(0, safe_start - CONTEXT_CHARS) : safe_start],
        suffix=content[safe_end : min(len(content), safe_end + CONTEXT_CHARS)],
    )


def _find_all(haystack: str, needle: str) -> list[int]:
    if not needle:
        return []
    hits: list[int] = []
    pos = 0
    while True:
        idx = haystack.find(needle, pos)
        if idx < 0:
            break
        hits.append(idx)
        pos = idx + 1
    return hits


def _similarity(a: str, b: str) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def relocate_anchor(content: str, anchor: TextAnchor) -> tuple[int, int] | None:
    """Locate ``anchor`` inside ``content``. Returns ``(start, end)`` or ``None``."""
    quote = anchor.quote
    if not quote:
        return None
    # 1. Exact offset match.
    if (
        0 <= anchor.start <= anchor.end <= len(content)
        and content[anchor.start : anchor.end] == quote
    ):
        return (anchor.start, anchor.end)

    # 2. Unique exact context match (prefix + quote + suffix).
    if anchor.prefix or anchor.suffix:
        window = f"{anchor.prefix}{quote}{anchor.suffix}"
        window_hits = _find_all(content, window)
        if len(window_hits) == 1:
            start = window_hits[0] + len(anchor.prefix)
            return (start, start + len(quote))

    # 3. Unique quote match, or strict unique best match by prefix/suffix similarity.
    hits = _find_all(content, quote)
    if not hits:
        return None
    if len(hits) == 1:
        start = hits[0]
        return (start, start + len(quote))

    if not anchor.prefix and not anchor.suffix:
        return None

    scored: list[tuple[float, int]] = []
    for start in hits:
        end = start + len(quote)
        before = content[max(0, start - max(CONTEXT_CHARS, len(anchor.prefix))) : start]
        after = content[end : min(len(content), end + max(CONTEXT_CHARS, len(anchor.suffix)))]
        parts: list[float] = []
        if anchor.prefix:
            parts.append(_similarity(before[-len(anchor.prefix) :], anchor.prefix))
        if anchor.suffix:
            parts.append(_similarity(after[: len(anchor.suffix)], anchor.suffix))
        score = sum(parts) / len(parts) if parts else 0.0
        scored.append((score, start))

    scored.sort(key=lambda item: item[0], reverse=True)
    best_score, best_start = scored[0]
    second_score = scored[1][0] if len(scored) > 1 else 0.0
    if best_score >= MIN_CONTEXT_SIMILARITY and best_score - second_score >= 0.08:
        return (best_start, best_start + len(quote))
    return None
