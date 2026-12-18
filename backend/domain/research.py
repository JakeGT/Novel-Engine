"""Domain contracts and query-only privacy checks for opt-in web research (ADR-027)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from backend.domain.errors import ValidationError
from backend.domain.identity import utcnow

MAX_QUERY_CHARS = 200
MAX_QUERY_WORDS = 30
MAX_FETCH_BYTES = 512 * 1024

_MENTION_RE = re.compile(r"@\w+|\[\[[^\]]+\]\]")


class ResearchProvider(StrEnum):
    NONE = "none"
    BRAVE = "brave"
    TAVILY = "tavily"
    EXA = "exa"
    NATIVE = "native"


def validate_research_query(query: str) -> str:
    """Enforce short, query-only searches so manuscript prose never leaves the app."""
    cleaned = (query or "").strip()
    if not cleaned:
        raise ValidationError("Enter a short search question.")
    if "\n" in cleaned or "\r" in cleaned:
        raise ValidationError("Keep web searches to one short line (no pasted passages).")
    if len(cleaned) > MAX_QUERY_CHARS:
        raise ValidationError(f"Keep web searches under {MAX_QUERY_CHARS} characters.")
    if len(cleaned.split()) > MAX_QUERY_WORDS:
        raise ValidationError(f"Keep web searches under {MAX_QUERY_WORDS} words.")
    if _MENTION_RE.search(cleaned):
        raise ValidationError("Remove @ tags or [[links]] before searching the web.")
    return cleaned


@dataclass(frozen=True)
class ResearchHit:
    title: str
    url: str
    snippet: str
    provider: str = ""


@dataclass(frozen=True)
class FetchedPage:
    url: str
    title: str
    excerpt: str
    fenced_excerpt: str
    truncated: bool = False


@dataclass(frozen=True)
class WorkspaceResearchSettings:
    workspace_id: str
    provider: ResearchProvider = ResearchProvider.NONE
    allow_native_search: bool = False
    key_hint: str = ""
    has_key: bool = False
    updated_at: datetime = field(default_factory=utcnow)


@dataclass(frozen=True)
class ResearchNote:
    workspace_id: str
    project_id: str
    id: str
    query: str
    url: str
    title: str
    excerpt: str
    provider: str = ""
    target_kind: str | None = None
    target_id: str | None = None
    created_by: str | None = None
    created_at: datetime = field(default_factory=utcnow)
