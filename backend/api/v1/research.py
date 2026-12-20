"""HTTP API for opt-in world-building web research settings, search, and cited notes (ADR-027)."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, ConfigDict, Field

from backend.api.auth import (
    get_project_scope,
    get_workspace_scope,
    require_project_scope,
    require_workspace_scope,
)
from backend.api.dependencies import get_container
from backend.container import Container
from backend.domain.identity import AccessScope
from backend.domain.research import ResearchNote, ResearchProvider

router = APIRouter(tags=["research"])


class WorkspaceResearchSettingsModel(BaseModel):
    provider: ResearchProvider
    allow_native_search: bool
    has_key: bool
    key_hint: str = ""
    updated_at: datetime


class UpdateWorkspaceResearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: ResearchProvider
    allow_native_search: bool = False
    api_key: str | None = Field(default=None, max_length=500)


class ProjectResearchToggleModel(BaseModel):
    enabled: bool


class ResearchSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=200)
    limit: int = Field(default=5, ge=1, le=8)


class ResearchHitModel(BaseModel):
    title: str
    url: str
    snippet: str
    provider: str = ""


class ResearchSearchResponse(BaseModel):
    query: str
    hits: list[ResearchHitModel]


class SaveResearchNoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=200)
    url: str = Field(min_length=1, max_length=2000)
    title: str = Field(default="", max_length=300)
    excerpt: str = Field(min_length=1, max_length=4000)
    provider: str = Field(default="", max_length=40)
    target_kind: str | None = Field(default=None, max_length=40)
    target_id: str | None = Field(default=None, max_length=200)


class ResearchNoteModel(BaseModel):
    id: str
    query: str
    url: str
    title: str
    excerpt: str
    provider: str = ""
    target_kind: str | None = None
    target_id: str | None = None
    created_at: datetime


class ResearchNoteListModel(BaseModel):
    items: list[ResearchNoteModel]


class SuggestFromNoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entity_name: str = Field(min_length=1, max_length=200)
    entity_type: str = Field(default="Object", max_length=60)


class SuggestFromNoteResponse(BaseModel):
    proposal_id: str
    via: str
    status: str


def _note_model(n: ResearchNote) -> ResearchNoteModel:
    return ResearchNoteModel(
        id=n.id,
        query=n.query,
        url=n.url,
        title=n.title,
        excerpt=n.excerpt,
        provider=n.provider,
        target_kind=n.target_kind,
        target_id=n.target_id,
        created_at=n.created_at,
    )


@router.get("/workspaces/{workspace_id}/research", response_model=WorkspaceResearchSettingsModel)
async def get_workspace_research(
    workspace_id: str,
    scope: AccessScope = Depends(get_workspace_scope),
    container: Container = Depends(get_container),
) -> WorkspaceResearchSettingsModel:
    ws = await container.research_service.workspace_settings(scope, workspace_id)
    return WorkspaceResearchSettingsModel(
        provider=ws.provider,
        allow_native_search=ws.allow_native_search,
        has_key=ws.has_key,
        key_hint=ws.key_hint,
        updated_at=ws.updated_at,
    )


@router.put("/workspaces/{workspace_id}/research", response_model=WorkspaceResearchSettingsModel)
async def set_workspace_research(
    workspace_id: str,
    body: UpdateWorkspaceResearchRequest,
    scope: AccessScope = Depends(require_workspace_scope),
    container: Container = Depends(get_container),
) -> WorkspaceResearchSettingsModel:
    ws = await container.research_service.update_workspace_settings(
        scope,
        workspace_id,
        provider=body.provider,
        allow_native_search=body.allow_native_search,
        api_key=body.api_key,
    )
    return WorkspaceResearchSettingsModel(
        provider=ws.provider,
        allow_native_search=ws.allow_native_search,
        has_key=ws.has_key,
        key_hint=ws.key_hint,
        updated_at=ws.updated_at,
    )


@router.get("/projects/{project_id}/research/settings", response_model=ProjectResearchToggleModel)
async def get_project_research_settings(
    project_id: str,
    scope: AccessScope = Depends(get_project_scope),
    container: Container = Depends(get_container),
) -> ProjectResearchToggleModel:
    enabled = await container.research_service.project_enabled(
        scope, scope.workspace_id or "", project_id
    )
    return ProjectResearchToggleModel(enabled=enabled)


@router.put("/projects/{project_id}/research/settings", response_model=ProjectResearchToggleModel)
async def set_project_research_settings(
    project_id: str,
    body: ProjectResearchToggleModel,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> ProjectResearchToggleModel:
    enabled = await container.research_service.set_project_enabled(
        scope, scope.workspace_id or "", project_id, body.enabled
    )
    return ProjectResearchToggleModel(enabled=enabled)


@router.post("/projects/{project_id}/research/search", response_model=ResearchSearchResponse)
async def search_research(
    project_id: str,
    body: ResearchSearchRequest,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> ResearchSearchResponse:
    hits = await container.research_service.search(
        scope, scope.workspace_id or "", project_id, body.query, limit=body.limit
    )
    return ResearchSearchResponse(
        query=body.query,
        hits=[
            ResearchHitModel(title=h.title, url=h.url, snippet=h.snippet, provider=h.provider)
            for h in hits
        ],
    )


@router.get("/projects/{project_id}/research/notes", response_model=ResearchNoteListModel)
async def list_research_notes(
    project_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    scope: AccessScope = Depends(get_project_scope),
    container: Container = Depends(get_container),
) -> ResearchNoteListModel:
    notes = await container.research_service.list_notes(
        scope, scope.workspace_id or "", project_id, limit=limit
    )
    return ResearchNoteListModel(items=[_note_model(n) for n in notes])


@router.post(
    "/projects/{project_id}/research/notes",
    response_model=ResearchNoteModel,
    status_code=status.HTTP_201_CREATED,
)
async def save_research_note(
    project_id: str,
    body: SaveResearchNoteRequest,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> ResearchNoteModel:
    note = await container.research_service.save_note(
        scope,
        scope.workspace_id or "",
        project_id,
        query=body.query,
        url=body.url,
        title=body.title,
        excerpt=body.excerpt,
        provider=body.provider,
        target_kind=body.target_kind,
        target_id=body.target_id,
    )
    return _note_model(note)


@router.delete(
    "/projects/{project_id}/research/notes/{note_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def delete_research_note(
    project_id: str,
    note_id: str,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> None:
    await container.research_service.delete_note(
        scope, scope.workspace_id or "", project_id, note_id
    )


@router.post(
    "/projects/{project_id}/research/notes/{note_id}/suggest",
    response_model=SuggestFromNoteResponse,
    status_code=status.HTTP_201_CREATED,
)
async def suggest_from_research_note(
    project_id: str,
    note_id: str,
    body: SuggestFromNoteRequest,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> SuggestFromNoteResponse:
    res = await container.research_service.suggest_from_note(
        scope,
        scope.workspace_id or "",
        project_id,
        note_id,
        entity_name=body.entity_name,
        entity_type=body.entity_type,
    )
    return SuggestFromNoteResponse(**res)
