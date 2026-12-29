"""Web research HTTP adapter (Brave/Tavily/Exa + SSRF-safe fetch) and storage adapters (ADR-027)."""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Any

import httpx
from sqlalchemy import text

from backend.core.crypto import CryptoError, Envelope, envelope_decrypt, envelope_encrypt
from backend.core.database import affected_rows, session_scope
from backend.core.ssrf import UnsafeOutboundURLError, safe_get_bytes
from backend.domain.errors import CapabilityUnavailableError, ValidationError
from backend.domain.identity import utcnow
from backend.domain.prompting import fence
from backend.domain.research import (
    MAX_FETCH_BYTES,
    FetchedPage,
    ResearchHit,
    ResearchNote,
    ResearchProvider,
    WorkspaceResearchSettings,
    validate_research_query,
)

if TYPE_CHECKING:
    from backend.adapters.credentials import KeyVersionCount, RekeyReport, VerifyReport


class _TextExtractor(HTMLParser):
    """Stdlib HTML-to-text extractor stripping script/style blocks."""

    def __init__(self) -> None:
        super().__init__()
        self._skip = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in ("script", "style", "noscript"):
            self._skip += 1
        elif lower == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in ("script", "style", "noscript") and self._skip > 0:
            self._skip -= 1
        elif lower == "title":
            self._in_title = False
        elif lower in ("p", "div", "br", "li", "h1", "h2", "h3", "h4"):
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip > 0:
            return
        if self._in_title:
            self.title_parts.append(data)
        self.parts.append(data)


def html_to_text(raw: str) -> tuple[str, str]:
    parser = _TextExtractor()
    parser.feed(raw)
    title = " ".join("".join(parser.title_parts).split()).strip()
    body = html.unescape("".join(parser.parts))
    body = re.sub(r"[ \t]+", " ", body)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    return title, body


class HttpResearchAdapter:
    """BYOK Brave/Tavily/Exa search plus SSRF-hardened page fetch."""

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        allow_http: bool = False,
        allow_private: bool = False,
        timeout: float = 12.0,
    ) -> None:
        self._transport = transport
        self._allow_http = allow_http
        self._allow_private = allow_private
        self._timeout = timeout

    @staticmethod
    def _parse_hits(
        raw_items: Any, *, snippet_key: str, provider: str, count: int
    ) -> list[ResearchHit]:
        if not isinstance(raw_items, list):
            return []
        hits: list[ResearchHit] = []
        for item in raw_items[:count]:
            if not isinstance(item, dict) or not item.get("url"):
                continue
            hits.append(
                ResearchHit(
                    title=str(item.get("title") or ""),
                    url=str(item.get("url") or ""),
                    snippet=str(item.get(snippet_key) or "")[:400],
                    provider=provider,
                )
            )
        return hits

    async def search(
        self, *, provider: str, query: str, api_key: str, limit: int = 5
    ) -> list[ResearchHit]:
        clean_query = validate_research_query(query)
        prov = provider.lower().strip()
        if prov == ResearchProvider.NATIVE.value:
            return []
        if not api_key:
            raise CapabilityUnavailableError("No web search key is set up for this workspace.")
        count = max(1, min(limit, 8))
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout, transport=self._transport
            ) as client:
                if prov == ResearchProvider.BRAVE.value:
                    resp = await client.get(
                        "https://api.search.brave.com/res/v1/web/search",
                        params={"q": clean_query, "count": count},
                        headers={"X-Subscription-Token": api_key, "Accept": "application/json"},
                    )
                    resp.raise_for_status()
                    payload = resp.json()
                    web = payload.get("web") if isinstance(payload, dict) else None
                    items = web.get("results") if isinstance(web, dict) else []
                    return self._parse_hits(
                        items, snippet_key="description", provider=prov, count=count
                    )
                if prov == ResearchProvider.TAVILY.value:
                    resp = await client.post(
                        "https://api.tavily.com/search",
                        json={"api_key": api_key, "query": clean_query, "max_results": count},
                    )
                    resp.raise_for_status()
                    payload = resp.json()
                    items = payload.get("results") if isinstance(payload, dict) else []
                    return self._parse_hits(
                        items, snippet_key="content", provider=prov, count=count
                    )
                if prov == ResearchProvider.EXA.value:
                    resp = await client.post(
                        "https://api.exa.ai/search",
                        headers={"x-api-key": api_key},
                        json={"query": clean_query, "numResults": count},
                    )
                    resp.raise_for_status()
                    payload = resp.json()
                    items = payload.get("results") if isinstance(payload, dict) else []
                    return self._parse_hits(items, snippet_key="text", provider=prov, count=count)
        except (httpx.HTTPError, ValueError) as error:
            raise CapabilityUnavailableError(
                "The web search provider could not be reached right now."
            ) from error
        raise ValidationError("Choose Brave, Tavily, or Exa for web search.")

    async def fetch_page(self, url: str, *, max_bytes: int = MAX_FETCH_BYTES) -> FetchedPage:
        capped = min(max_bytes, MAX_FETCH_BYTES)
        try:
            final_url, content_type, data = await safe_get_bytes(
                url,
                max_bytes=capped,
                timeout=self._timeout,
                allow_http=self._allow_http,
                allow_private=self._allow_private,
                transport=self._transport,
            )
        except UnsafeOutboundURLError as error:
            raise ValidationError(str(error)) from None
        except httpx.HTTPError as error:
            raise CapabilityUnavailableError("That page could not be fetched right now.") from error
        text_body = data.decode("utf-8", errors="replace")
        if "html" in content_type.lower() or "<html" in text_body[:300].lower():
            title, plain = html_to_text(text_body)
        else:
            title, plain = final_url, text_body.strip()
        excerpt = plain[:4000]
        start, end = fence("WEB_EXCERPT", excerpt)
        fenced = f"{start}\n{excerpt}\n{end}"
        return FetchedPage(
            url=final_url,
            title=title or final_url,
            excerpt=excerpt,
            fenced_excerpt=fenced,
            truncated=len(data) >= capped or len(plain) > 4000,
        )


def _hint(secret: str) -> str:
    return secret[-4:] if len(secret) >= 4 else "****"


class PostgresResearchStore:
    def __init__(
        self,
        session_factory: Any,
        *,
        kek: str = "",
        kek_version: int = 1,
        previous_keks: dict[int, str] | None = None,
    ) -> None:
        self._factory = session_factory
        self._kek = kek
        self._kek_version = kek_version
        self._previous_keks = dict(previous_keks or {})

    def _keys(self) -> dict[int, str]:
        all_k = dict(self._previous_keks)
        if self._kek:
            all_k[self._kek_version] = self._kek
        return all_k

    async def get_workspace_settings(self, workspace_id: str) -> WorkspaceResearchSettings:
        async with session_scope(self._factory) as session:
            row = (
                await session.execute(
                    text(
                        "SELECT provider, allow_native_search, updated_at "
                        "FROM workspace_research_settings WHERE workspace_id = :w"
                    ),
                    {"w": workspace_id},
                )
            ).fetchone()
            provider = ResearchProvider(row[0]) if row else ResearchProvider.NONE
            allow_native = bool(row[1]) if row else False
            updated_at = row[2] if row else utcnow()
            key_row = None
            if provider not in (ResearchProvider.NONE, ResearchProvider.NATIVE):
                key_row = (
                    await session.execute(
                        text(
                            "SELECT hint FROM workspace_research_keys "
                            "WHERE workspace_id = :w AND provider = :p"
                        ),
                        {"w": workspace_id, "p": provider.value},
                    )
                ).fetchone()
        return WorkspaceResearchSettings(
            workspace_id=workspace_id,
            provider=provider,
            allow_native_search=allow_native,
            has_key=key_row is not None,
            key_hint=str(key_row[0] or "") if key_row else "",
            updated_at=updated_at,
        )

    async def set_workspace_settings(
        self,
        workspace_id: str,
        *,
        provider: ResearchProvider,
        allow_native_search: bool,
        api_key: str | None = None,
    ) -> WorkspaceResearchSettings:
        async with session_scope(self._factory) as session:
            await session.execute(
                text(
                    """
                    INSERT INTO workspace_research_settings (workspace_id, provider, allow_native_search, updated_at)
                    VALUES (:w, :p, :n, now())
                    ON CONFLICT (workspace_id) DO UPDATE SET
                        provider = EXCLUDED.provider,
                        allow_native_search = EXCLUDED.allow_native_search,
                        updated_at = now()
                    """
                ),
                {"w": workspace_id, "p": provider.value, "n": allow_native_search},
            )
            if api_key is not None and provider not in (
                ResearchProvider.NONE,
                ResearchProvider.NATIVE,
            ):
                if not self._kek:
                    raise CapabilityUnavailableError("Credential encryption key is not configured.")
                env = envelope_encrypt(api_key, kek=self._kek, key_version=self._kek_version)
                sealed_dek = env.wrapped_dek
                sealed_secret = f"{env.nonce}:{env.ciphertext}"
                await session.execute(
                    text(
                        """
                        INSERT INTO workspace_research_keys (
                            workspace_id, provider, key_version, sealed_dek, sealed_secret, hint, updated_at
                        ) VALUES (:w, :p, :v, :dek, :sec, :h, now())
                        ON CONFLICT (workspace_id, provider) DO UPDATE SET
                            key_version = EXCLUDED.key_version,
                            sealed_dek = EXCLUDED.sealed_dek,
                            sealed_secret = EXCLUDED.sealed_secret,
                            hint = EXCLUDED.hint,
                            updated_at = now()
                        """
                    ),
                    {
                        "w": workspace_id,
                        "p": provider.value,
                        "v": self._kek_version,
                        "dek": sealed_dek,
                        "sec": sealed_secret,
                        "h": _hint(api_key),
                    },
                )
        return await self.get_workspace_settings(workspace_id)

    async def get_api_key(self, workspace_id: str, provider: str) -> str | None:
        async with session_scope(self._factory) as session:
            row = (
                await session.execute(
                    text(
                        "SELECT key_version, sealed_dek, sealed_secret "
                        "FROM workspace_research_keys WHERE workspace_id = :w AND provider = :p"
                    ),
                    {"w": workspace_id, "p": provider},
                )
            ).fetchone()
        if not row:
            return None
        kek = self._keys().get(int(row[0]))
        if not kek:
            return None
        try:
            nonce, ciphertext = str(row[2]).split(":", 1)
            return envelope_decrypt(
                Envelope(
                    key_version=int(row[0]),
                    wrapped_dek=str(row[1]),
                    nonce=nonce,
                    ciphertext=ciphertext,
                ),
                kek=kek,
            )
        except (CryptoError, ValueError):
            return None

    async def is_project_enabled(self, workspace_id: str, project_id: str) -> bool:
        async with session_scope(self._factory) as session:
            row = (
                await session.execute(
                    text(
                        "SELECT enabled FROM project_research_settings "
                        "WHERE workspace_id = :w AND project_id = :p"
                    ),
                    {"w": workspace_id, "p": project_id},
                )
            ).fetchone()
        return bool(row[0]) if row else False

    async def set_project_enabled(self, workspace_id: str, project_id: str, enabled: bool) -> bool:
        async with session_scope(self._factory) as session:
            await session.execute(
                text(
                    """
                    INSERT INTO project_research_settings (workspace_id, project_id, enabled, updated_at)
                    VALUES (:w, :p, :e, now())
                    ON CONFLICT (workspace_id, project_id) DO UPDATE SET
                        enabled = EXCLUDED.enabled,
                        updated_at = now()
                    """
                ),
                {"w": workspace_id, "p": project_id, "e": enabled},
            )
        return enabled

    async def save_note(self, note: ResearchNote) -> None:
        async with session_scope(self._factory) as session:
            await session.execute(
                text(
                    """
                    INSERT INTO research_notes (
                        workspace_id, project_id, id, query, url, title, excerpt,
                        provider, target_kind, target_id, created_by, created_at
                    ) VALUES (
                        :w, :p, :id, :q, :url, :title, :excerpt,
                        :prov, :tk, :tid, :cb, :ca
                    )
                    ON CONFLICT (workspace_id, project_id, id) DO NOTHING
                    """
                ),
                {
                    "w": note.workspace_id,
                    "p": note.project_id,
                    "id": note.id,
                    "q": note.query,
                    "url": note.url,
                    "title": note.title,
                    "excerpt": note.excerpt,
                    "prov": note.provider,
                    "tk": note.target_kind,
                    "tid": note.target_id,
                    "cb": note.created_by,
                    "ca": note.created_at,
                },
            )

    async def list_notes(
        self, workspace_id: str, project_id: str, *, limit: int = 50
    ) -> list[ResearchNote]:
        async with session_scope(self._factory) as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT workspace_id, project_id, id, query, url, title, excerpt, "
                        "provider, target_kind, target_id, created_by, created_at "
                        "FROM research_notes WHERE workspace_id = :w AND project_id = :p "
                        "ORDER BY created_at DESC LIMIT :limit"
                    ),
                    {"w": workspace_id, "p": project_id, "limit": limit},
                )
            ).fetchall()
        return [
            ResearchNote(
                workspace_id=r[0],
                project_id=r[1],
                id=r[2],
                query=r[3],
                url=r[4],
                title=r[5] or "",
                excerpt=r[6],
                provider=r[7] or "",
                target_kind=r[8],
                target_id=r[9],
                created_by=r[10],
                created_at=r[11],
            )
            for r in rows
        ]

    async def get_note(
        self, workspace_id: str, project_id: str, note_id: str
    ) -> ResearchNote | None:
        async with session_scope(self._factory) as session:
            r = (
                await session.execute(
                    text(
                        "SELECT workspace_id, project_id, id, query, url, title, excerpt, "
                        "provider, target_kind, target_id, created_by, created_at "
                        "FROM research_notes WHERE workspace_id = :w AND project_id = :p AND id = :id"
                    ),
                    {"w": workspace_id, "p": project_id, "id": note_id},
                )
            ).fetchone()
        if not r:
            return None
        return ResearchNote(
            workspace_id=r[0],
            project_id=r[1],
            id=r[2],
            query=r[3],
            url=r[4],
            title=r[5] or "",
            excerpt=r[6],
            provider=r[7] or "",
            target_kind=r[8],
            target_id=r[9],
            created_by=r[10],
            created_at=r[11],
        )

    async def delete_note(self, workspace_id: str, project_id: str, note_id: str) -> bool:
        async with session_scope(self._factory) as session:
            res = await session.execute(
                text(
                    "DELETE FROM research_notes WHERE workspace_id = :w AND project_id = :p AND id = :id"
                ),
                {"w": workspace_id, "p": project_id, "id": note_id},
            )
        return bool(affected_rows(res))

    async def delete_workspace(self, workspace_id: str) -> int:
        async with session_scope(self._factory) as session:
            r1 = await session.execute(
                text("DELETE FROM workspace_research_keys WHERE workspace_id = :w"),
                {"w": workspace_id},
            )
            r2 = await session.execute(
                text("DELETE FROM workspace_research_settings WHERE workspace_id = :w"),
                {"w": workspace_id},
            )
        return affected_rows(r1) + affected_rows(r2)

    async def key_versions(self) -> list[KeyVersionCount]:
        from backend.adapters.credentials import KeyVersionCount

        async with session_scope(self._factory) as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT key_version, count(*) FROM workspace_research_keys "
                        "GROUP BY key_version ORDER BY key_version"
                    )
                )
            ).fetchall()
        return [
            KeyVersionCount(key_version=int(r[0]), status="active", count=int(r[1])) for r in rows
        ]

    async def rekey(self, *, dry_run: bool = True, audit_actor: str | None = None) -> RekeyReport:
        del audit_actor
        from backend.adapters.credentials import RekeyedCredential, RekeyReport
        from backend.core.crypto import rewrap_envelope

        report = RekeyReport(current_version=self._kek_version, dry_run=dry_run)
        async with session_scope(self._factory) as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT workspace_id, provider, key_version, sealed_dek, sealed_secret "
                        "FROM workspace_research_keys"
                    )
                )
            ).fetchall()
            for r in rows:
                ws_id, prov, ver_raw, sealed_dek, sealed_secret = r
                cred_id = f"research:{ws_id}:{prov}"
                report.examined += 1
                ver = int(ver_raw)
                if ver == self._kek_version:
                    report.already_current += 1
                    continue
                old_kek = self._keys().get(ver)
                if not old_kek:
                    report.missing_version.setdefault(ver, []).append(cred_id)
                    continue
                try:
                    nonce, ciphertext = str(sealed_secret).split(":", 1)
                    env = Envelope(
                        key_version=ver,
                        wrapped_dek=str(sealed_dek),
                        nonce=nonce,
                        ciphertext=ciphertext,
                    )
                    moved = rewrap_envelope(
                        env,
                        old_kek=old_kek,
                        new_kek=self._kek,
                        new_version=self._kek_version,
                    )
                    envelope_decrypt(moved, kek=self._kek)
                except (CryptoError, ValueError):
                    report.unopenable.append(cred_id)
                    continue
                report.rekeyed.append(
                    RekeyedCredential(
                        workspace_id=str(ws_id), credential_id=cred_id, from_version=ver
                    )
                )
                if not dry_run:
                    await session.execute(
                        text(
                            "UPDATE workspace_research_keys SET key_version = :v, sealed_dek = :dek, "
                            "updated_at = now() WHERE workspace_id = :w AND provider = :p"
                        ),
                        {"v": moved.key_version, "dek": moved.wrapped_dek, "w": ws_id, "p": prov},
                    )
        return report

    async def verify(self, *, include_revoked: bool = False) -> VerifyReport:
        del include_revoked
        from backend.adapters.credentials import VerifyReport

        by_version = await self.key_versions()
        report = VerifyReport(
            current_version=self._kek_version,
            configured_versions=sorted(self._keys()),
            by_version=by_version,
        )
        async with session_scope(self._factory) as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT workspace_id, provider, key_version, sealed_dek, sealed_secret "
                        "FROM workspace_research_keys"
                    )
                )
            ).fetchall()
        for r in rows:
            ws_id, prov, ver_raw, sealed_dek, sealed_secret = r
            cred_id = f"research:{ws_id}:{prov}"
            report.checked += 1
            ver = int(ver_raw)
            kek = self._keys().get(ver)
            if not kek:
                report.missing_version.setdefault(ver, []).append(cred_id)
                continue
            try:
                nonce, ciphertext = str(sealed_secret).split(":", 1)
                envelope_decrypt(
                    Envelope(
                        key_version=ver,
                        wrapped_dek=str(sealed_dek),
                        nonce=nonce,
                        ciphertext=ciphertext,
                    ),
                    kek=kek,
                )
                report.opened += 1
            except (CryptoError, ValueError):
                report.unopenable.append(cred_id)
        return report


class InMemoryResearchStore:
    def __init__(self) -> None:
        self._ws: dict[str, WorkspaceResearchSettings] = {}
        self._keys: dict[tuple[str, str], str] = {}
        self._proj: dict[tuple[str, str], bool] = {}
        self._notes: dict[tuple[str, str, str], ResearchNote] = {}

    async def get_workspace_settings(self, workspace_id: str) -> WorkspaceResearchSettings:
        return self._ws.get(workspace_id) or WorkspaceResearchSettings(workspace_id=workspace_id)

    async def set_workspace_settings(
        self,
        workspace_id: str,
        *,
        provider: ResearchProvider,
        allow_native_search: bool,
        api_key: str | None = None,
    ) -> WorkspaceResearchSettings:
        if api_key is not None and provider not in (ResearchProvider.NONE, ResearchProvider.NATIVE):
            self._keys[(workspace_id, provider.value)] = api_key
        key = self._keys.get((workspace_id, provider.value))
        settings = WorkspaceResearchSettings(
            workspace_id=workspace_id,
            provider=provider,
            allow_native_search=allow_native_search,
            has_key=key is not None,
            key_hint=_hint(key) if key else "",
            updated_at=utcnow(),
        )
        self._ws[workspace_id] = settings
        return settings

    async def get_api_key(self, workspace_id: str, provider: str) -> str | None:
        return self._keys.get((workspace_id, provider))

    async def is_project_enabled(self, workspace_id: str, project_id: str) -> bool:
        return self._proj.get((workspace_id, project_id), False)

    async def set_project_enabled(self, workspace_id: str, project_id: str, enabled: bool) -> bool:
        self._proj[(workspace_id, project_id)] = enabled
        return enabled

    async def save_note(self, note: ResearchNote) -> None:
        self._notes[(note.workspace_id, note.project_id, note.id)] = note

    async def list_notes(
        self, workspace_id: str, project_id: str, *, limit: int = 50
    ) -> list[ResearchNote]:
        items = [
            n for (ws, prj, _), n in self._notes.items() if ws == workspace_id and prj == project_id
        ]
        items.sort(key=lambda n: n.created_at, reverse=True)
        return items[:limit]

    async def get_note(
        self, workspace_id: str, project_id: str, note_id: str
    ) -> ResearchNote | None:
        return self._notes.get((workspace_id, project_id, note_id))

    async def delete_note(self, workspace_id: str, project_id: str, note_id: str) -> bool:
        return self._notes.pop((workspace_id, project_id, note_id), None) is not None

    async def delete_workspace(self, workspace_id: str) -> int:
        removed = 1 if self._ws.pop(workspace_id, None) is not None else 0
        for key in [k for k in self._keys if k[0] == workspace_id]:
            del self._keys[key]
            removed += 1
        return removed
