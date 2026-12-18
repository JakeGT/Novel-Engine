"""Deterministic in-memory test double for ResearchPort (ADR-027)."""

from __future__ import annotations

from backend.domain.prompting import fence
from backend.domain.research import FetchedPage, ResearchHit, validate_research_query


class FakeResearchAdapter:
    """Scripted search and fetch adapter for hermetic tests."""

    def __init__(
        self,
        hits: list[ResearchHit] | None = None,
        pages: dict[str, str] | None = None,
    ) -> None:
        self.hits = list(
            hits
            or [
                ResearchHit(
                    title="Historic harbour lanterns",
                    url="https://example.org/lanterns",
                    snippet="Oil-burning brass lamps lined stone quays in 18th-century ports.",
                    provider="brave",
                )
            ]
        )
        self.pages = dict(pages or {})
        self.search_calls: list[tuple[str, str]] = []
        self.fetch_calls: list[str] = []

    async def search(
        self, *, provider: str, query: str, api_key: str, limit: int = 5
    ) -> list[ResearchHit]:
        clean = validate_research_query(query)
        self.search_calls.append((provider, clean))
        return [
            ResearchHit(title=h.title, url=h.url, snippet=h.snippet, provider=provider)
            for h in self.hits[:limit]
        ]

    async def fetch_page(self, url: str, *, max_bytes: int = 512 * 1024) -> FetchedPage:
        del max_bytes
        self.fetch_calls.append(url)
        body = self.pages.get(url, "Oil-burning brass lamps stayed lit through fog.")
        _, fenced = fence("WEB_EXCERPT", body)
        return FetchedPage(url=url, title="Fetched note", excerpt=body, fenced_excerpt=fenced)
