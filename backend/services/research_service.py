"""Application workflow for opt-in world-building web research (ADR-027)."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from backend.adapters.system import uuid7
from backend.domain.delegation import VIA_WEB
from backend.domain.errors import CapabilityUnavailableError, NotFoundError, ValidationError
from backend.domain.identity import AccessScope
from backend.domain.operations import CreateEntityOp
from backend.domain.research import (
    FetchedPage,
    ResearchHit,
    ResearchNote,
    ResearchProvider,
    WorkspaceResearchSettings,
    validate_research_query,
)
from backend.domain.tenancy import Permission
from backend.services.agent_tools import AgentTool, AgentToolContext, AgentToolRegistry


class ResearchService:
    def __init__(
        self,
        *,
        store: Any,
        adapter: Any,
        mutations: Any = None,
        reader: Any = None,
        journal: Any = None,
        tenancy: Any = None,
        local_mode: bool = False,
    ) -> None:
        self._store = store
        self._adapter = adapter
        self._mutations = mutations
        self._reader = reader
        self._journal = journal
        self._tenancy = tenancy
        self._local_mode = local_mode

    async def _auth_workspace(
        self, scope: AccessScope, workspace_id: str, permission: Permission
    ) -> None:
        if self._local_mode or self._tenancy is None:
            return
        await self._tenancy.require_permission(scope, workspace_id, permission)

    async def _auth_project(
        self, scope: AccessScope, workspace_id: str, project_id: str, permission: Permission
    ) -> None:
        if self._local_mode or self._tenancy is None:
            return
        await self._tenancy.require_project(scope, workspace_id, project_id, permission)

    async def workspace_settings(
        self, scope: AccessScope, workspace_id: str
    ) -> WorkspaceResearchSettings:
        await self._auth_workspace(scope, workspace_id, Permission.PROJECT_READ)
        return await self._store.get_workspace_settings(workspace_id)  # type: ignore[no-any-return]

    async def update_workspace_settings(
        self,
        scope: AccessScope,
        workspace_id: str,
        *,
        provider: ResearchProvider,
        allow_native_search: bool,
        api_key: str | None = None,
    ) -> WorkspaceResearchSettings:
        await self._auth_workspace(scope, workspace_id, Permission.PROJECT_ADMIN)
        return await self._store.set_workspace_settings(  # type: ignore[no-any-return]
            workspace_id,
            provider=provider,
            allow_native_search=allow_native_search,
            api_key=api_key,
        )

    async def project_enabled(self, scope: AccessScope, workspace_id: str, project_id: str) -> bool:
        await self._auth_project(scope, workspace_id, project_id, Permission.PROJECT_READ)
        return bool(await self._store.is_project_enabled(workspace_id, project_id))

    async def set_project_enabled(
        self, scope: AccessScope, workspace_id: str, project_id: str, enabled: bool
    ) -> bool:
        await self._auth_project(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        return bool(await self._store.set_project_enabled(workspace_id, project_id, enabled))

    async def is_active_for(self, workspace_id: str, project_id: str) -> bool:
        if not await self._store.is_project_enabled(workspace_id, project_id):
            return False
        ws = await self._store.get_workspace_settings(workspace_id)
        if ws.allow_native_search and ws.provider is ResearchProvider.NATIVE:
            return True
        return ws.provider not in (ResearchProvider.NONE, ResearchProvider.NATIVE) and ws.has_key

    async def search(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        query: str,
        *,
        limit: int = 5,
    ) -> list[ResearchHit]:
        await self._auth_project(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        clean_query = validate_research_query(query)
        if not await self._store.is_project_enabled(workspace_id, project_id):
            raise CapabilityUnavailableError("Web research is turned off for this story.")
        ws = await self._store.get_workspace_settings(workspace_id)
        if ws.provider is ResearchProvider.NONE:
            raise CapabilityUnavailableError("No web search provider is configured yet.")
        if ws.provider is ResearchProvider.NATIVE:
            return []
        api_key = await self._store.get_api_key(workspace_id, ws.provider.value)
        if not api_key:
            raise CapabilityUnavailableError("Add a search key in Assistant settings first.")
        return await self._adapter.search(  # type: ignore[no-any-return]
            provider=ws.provider.value, query=clean_query, api_key=api_key, limit=limit
        )

    async def fetch_page(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        url: str,
    ) -> FetchedPage:
        await self._auth_project(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        if not await self._store.is_project_enabled(workspace_id, project_id):
            raise CapabilityUnavailableError("Web research is turned off for this story.")
        return await self._adapter.fetch_page(url)  # type: ignore[no-any-return]

    async def save_note(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        query: str,
        url: str,
        title: str,
        excerpt: str,
        provider: str = "",
        target_kind: str | None = None,
        target_id: str | None = None,
    ) -> ResearchNote:
        await self._auth_project(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        clean_q = validate_research_query(query)
        clean_url = url.strip()
        if not (clean_url.startswith("https://") or clean_url.startswith("http://")):
            raise ValidationError("Research note URL must start with http:// or https://.")
        note = ResearchNote(
            workspace_id=workspace_id,
            project_id=project_id,
            id=f"rsn_{uuid7()}",
            query=clean_q,
            url=clean_url,
            title=title.strip()[:300],
            excerpt=excerpt.strip()[:4000],
            provider=provider,
            target_kind=target_kind,
            target_id=target_id,
            created_by=scope.actor_user_id,
        )
        await self._store.save_note(note)
        return note

    async def list_notes(
        self, scope: AccessScope, workspace_id: str, project_id: str, *, limit: int = 50
    ) -> list[ResearchNote]:
        await self._auth_project(scope, workspace_id, project_id, Permission.PROJECT_READ)
        return await self._store.list_notes(workspace_id, project_id, limit=limit)  # type: ignore[no-any-return]

    async def delete_note(
        self, scope: AccessScope, workspace_id: str, project_id: str, note_id: str
    ) -> None:
        await self._auth_project(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        removed = await self._store.delete_note(workspace_id, project_id, note_id)
        if not removed:
            raise NotFoundError("That research note was not found.")

    async def suggest_from_note(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        note_id: str,
        *,
        entity_name: str,
        entity_type: str = "Concept",
    ) -> dict[str, str]:
        """Turn a saved research note into a review-gated proposal marked VIA_WEB."""
        await self._auth_project(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        note = await self._store.get_note(workspace_id, project_id, note_id)
        if note is None:
            raise NotFoundError("That research note was not found.")
        if self._mutations is None or self._reader is None or self._journal is None:
            raise ValidationError("Suggestions are unavailable.")
        branch = await self._journal.working_branch(
            workspace_id=workspace_id, project_id=project_id
        )
        head = await self._reader.get_head(
            workspace_id=workspace_id, project_id=project_id, branch_id=branch.id
        )
        op = CreateEntityOp(
            id=f"tmp:web_{note.id[-6:]}",
            type=entity_type,
            name=entity_name.strip() or note.title or "Research item",
            attributes={"description": f"{note.excerpt[:500]}\n\nSource: {note.url}"},
        )
        proposal = await self._mutations.suggest(
            scope,
            workspace_id=workspace_id,
            project_id=project_id,
            operations=[op],
            expected_head=head,
        )
        reason = f"from web research ({VIA_WEB}): {note.url}"
        proposal = await self._mutations.submit(scope, proposal.id, reason)
        return {"proposal_id": proposal.id, "via": VIA_WEB, "status": proposal.status.value}


# ----------------------------------------------------------------- agent tool registration


class _WebSearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=200)
    limit: int = Field(default=5, ge=1, le=8)


class _FetchPageArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=8, max_length=2000)


def register_research_tools(registry: AgentToolRegistry, service: ResearchService) -> None:
    from backend.domain.agent_harness import ToolCallResult

    async def _web_search(ctx: AgentToolContext, args: BaseModel) -> ToolCallResult:
        assert isinstance(args, _WebSearchArgs)
        hits = await service.search(
            ctx.scope,
            ctx.scope.workspace_id or "",
            ctx.scope.project_id or "",
            args.query,
            limit=args.limit,
        )
        data = {
            "query": args.query,
            "hits": [
                {"title": h.title, "url": h.url, "snippet": h.snippet, "provider": h.provider}
                for h in hits
            ],
        }
        return ToolCallResult(
            call_id="",
            name="web_search",
            ok=True,
            summary=json.dumps(data, ensure_ascii=False)[:8000],
            data=data,
        )

    async def _fetch_page(ctx: AgentToolContext, args: BaseModel) -> ToolCallResult:
        assert isinstance(args, _FetchPageArgs)
        page = await service.fetch_page(
            ctx.scope,
            ctx.scope.workspace_id or "",
            ctx.scope.project_id or "",
            args.url,
        )
        data = {
            "url": page.url,
            "title": page.title,
            "excerpt": page.fenced_excerpt,
            "truncated": page.truncated,
        }
        return ToolCallResult(
            call_id="",
            name="fetch_page",
            ok=True,
            summary=json.dumps(data, ensure_ascii=False)[:8000],
            data=data,
        )

    registry.register(
        AgentTool(
            name="web_search",
            description="Search the public web with a short question for world-building research.",
            arguments=_WebSearchArgs,
            run=_web_search,
            is_web=True,
        )
    )
    registry.register(
        AgentTool(
            name="fetch_page",
            description="Fetch a public web page and return a fenced excerpt for research.",
            arguments=_FetchPageArgs,
            run=_fetch_page,
            is_web=True,
        )
    )
