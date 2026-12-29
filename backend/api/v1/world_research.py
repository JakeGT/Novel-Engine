"""REST API endpoints for Real-World Research & Parallel Worldbuilding (ADR-032, WLD-001)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Header, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from backend.api.auth import (
    get_project_scope,
    require_project_read_csrf,
    require_project_scope,
)
from backend.api.dependencies import get_container
from backend.api.v1.assistant_settings import confirmed_tokens
from backend.api.v1.studio import SendingModel
from backend.container import Container
from backend.domain.identity import AccessScope
from backend.domain.visuals import ThemeId
from backend.domain.world_research import (
    MAX_EXCERPT_CHARS,
    MAX_MANUAL_EXCERPTS,
    AnachronismIssue,
    ParallelismMode,
    ResearchEffort,
    TravelMode,
    WorldDossierContent,
    WorldParallelMapping,
    WorldResearchDossier,
)
from backend.services.world_research_service import WorldResearchService

router = APIRouter(prefix="/projects/{project_id}/world-research", tags=["world-research"])


def _service(container: Container = Depends(get_container)) -> WorldResearchService:
    return container.world_research_service  # type: ignore[no-any-return]


# ------------------------------------------------------------------ DTOs


class ManualExcerptInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    source_label: str = Field(default="author excerpt", max_length=120)
    content: str = Field(min_length=1, max_length=MAX_EXCERPT_CHARS)


class EstimateDossierRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    anchor_query: str = Field(default="", max_length=200)
    parallelism_mode: ParallelismMode = ParallelismMode.FICTIONAL_PARALLEL
    effort: ResearchEffort = ResearchEffort.QUICK
    drill_down_entity_id: str | None = Field(default=None, max_length=120)
    focus: str = Field(default="", max_length=140)
    manual_excerpts: list[ManualExcerptInput] = Field(
        default_factory=list, max_length=MAX_MANUAL_EXCERPTS
    )


class EstimateDossierModel(BaseModel):
    anchor_query: str
    parallelism_mode: str
    effort: str
    open_data_calls: int
    web_search_queries: int
    page_fetches: int
    byok_search_active: bool
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    notices: list[str] = Field(default_factory=list)
    sending: SendingModel | None = None


class StartDossierRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    anchor_query: str = Field(default="", max_length=200)
    era_genre_brief: str = Field(default="", max_length=500)
    parallelism_mode: ParallelismMode = ParallelismMode.FICTIONAL_PARALLEL
    effort: ResearchEffort = ResearchEffort.QUICK
    drill_down_entity_id: str | None = Field(default=None, max_length=120)
    focus: str = Field(default="", max_length=140)
    travel_mode: TravelMode = "walking"
    manual_excerpts: list[ManualExcerptInput] = Field(
        default_factory=list, max_length=MAX_MANUAL_EXCERPTS
    )
    confirmed_tokens: int | None = Field(default=None, ge=0, le=10_000_000)


class UpdateDossierRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    era_genre_brief: str | None = Field(default=None, max_length=500)
    parallelism_mode: ParallelismMode | None = None
    content: WorldDossierContent | None = None
    add_manual_excerpts: list[ManualExcerptInput] = Field(
        default_factory=list, max_length=MAX_MANUAL_EXCERPTS
    )


class WorldDossierModel(BaseModel):
    id: str
    branch_id: str | None = None
    anchor_query: str
    era_genre_brief: str
    parallelism_mode: str
    effort: str
    status: str
    drill_down_entity_id: str | None = None
    job_id: str | None = None
    proposal_id: str | None = None
    content: WorldDossierContent
    created_by: str | None = None
    created_at: datetime
    updated_at: datetime


class StartDossierResponse(BaseModel):
    dossier: WorldDossierModel
    job_id: str


class WorldDossierListModel(BaseModel):
    items: list[WorldDossierModel]


class ParallelMappingModel(BaseModel):
    id: str
    dossier_id: str
    canon_entity_id: str
    fictional_name: str
    real_world_name: str
    real_world_kind: str
    osm_id: str | None = None
    wikidata_id: str | None = None
    lat: float | None = None
    lon: float | None = None
    norm_x: float | None = None
    norm_y: float | None = None
    adaptation_notes: str = ""
    created_at: datetime
    updated_at: datetime


class ParallelMapListModel(BaseModel):
    items: list[ParallelMappingModel]


class SeedReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    include_events: bool = True
    include_distances: bool = True


class SeedReviewResponse(BaseModel):
    dossier_id: str
    proposal_id: str
    via: str
    status: str
    operations_count: int
    notes_saved: int
    mappings_saved: int
    travel_times_applied: int
    suggested_travel_times: list[dict[str, Any]] = Field(default_factory=list)


class SeedVisualsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    theme_id: ThemeId | None = None


class SeedVisualsResponse(BaseModel):
    dossier_id: str
    theme_id: str
    base_checkpoint: str
    negative_guidance: str
    prompt_seeds: list[str] = Field(default_factory=list)


class CheckAnachronismsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_id: str | None = Field(default=None, max_length=120)
    text: str | None = Field(default=None, max_length=25_000)


class AnachronismReportModel(BaseModel):
    summary: str = ""
    issues: list[AnachronismIssue] = Field(default_factory=list)


def _dossier_model(d: WorldResearchDossier) -> WorldDossierModel:
    return WorldDossierModel(
        id=d.id,
        branch_id=d.branch_id,
        anchor_query=d.anchor_query,
        era_genre_brief=d.era_genre_brief,
        parallelism_mode=d.parallelism_mode.value,
        effort=d.effort.value,
        status=d.status.value,
        drill_down_entity_id=d.drill_down_entity_id,
        job_id=d.job_id,
        proposal_id=d.proposal_id,
        content=d.content,
        created_by=d.created_by,
        created_at=d.created_at,
        updated_at=d.updated_at,
    )


def _mapping_model(m: WorldParallelMapping) -> ParallelMappingModel:
    return ParallelMappingModel(
        id=m.id,
        dossier_id=m.dossier_id,
        canon_entity_id=m.canon_entity_id,
        fictional_name=m.fictional_name,
        real_world_name=m.real_world_name,
        real_world_kind=m.real_world_kind,
        osm_id=m.osm_id,
        wikidata_id=m.wikidata_id,
        lat=m.lat,
        lon=m.lon,
        norm_x=m.norm_x,
        norm_y=m.norm_y,
        adaptation_notes=m.adaptation_notes,
        created_at=m.created_at,
        updated_at=m.updated_at,
    )


# ------------------------------------------------------------------ routes


@router.post("/estimate")
async def estimate_world_research(
    project_id: str,
    body: EstimateDossierRequest,
    scope: AccessScope = Depends(require_project_read_csrf),
    service: WorldResearchService = Depends(_service),
) -> EstimateDossierModel:
    est = await service.estimate(
        scope,
        scope.workspace_id or "",
        project_id,
        anchor_query=body.anchor_query,
        parallelism_mode=body.parallelism_mode,
        effort=body.effort,
        drill_down_entity_id=body.drill_down_entity_id,
        focus=body.focus,
        manual_excerpts=[e.model_dump() for e in body.manual_excerpts],
    )
    return EstimateDossierModel(
        anchor_query=est.anchor_query,
        parallelism_mode=est.parallelism_mode.value,
        effort=est.effort.value,
        open_data_calls=est.open_data_calls,
        web_search_queries=est.web_search_queries,
        page_fetches=est.page_fetches,
        byok_search_active=est.byok_search_active,
        prompt_tokens=est.prompt_tokens,
        completion_tokens=est.completion_tokens,
        total_tokens=est.total,
        notices=list(est.notices),
        sending=SendingModel(**est.sending.as_dict()) if est.sending is not None else None,
    )


@router.post("/dossiers", status_code=202)
async def start_world_dossier(
    project_id: str,
    body: StartDossierRequest,
    idempotency_key: str = Header(default="", alias="Idempotency-Key", max_length=200),
    confirmed_header: int | None = Depends(confirmed_tokens),
    scope: AccessScope = Depends(require_project_scope),
    service: WorldResearchService = Depends(_service),
) -> StartDossierResponse:
    confirmed = confirmed_header if confirmed_header is not None else body.confirmed_tokens
    dossier, job = await service.start_dossier(
        scope,
        scope.workspace_id or "",
        project_id,
        anchor_query=body.anchor_query,
        era_genre_brief=body.era_genre_brief,
        parallelism_mode=body.parallelism_mode,
        effort=body.effort,
        drill_down_entity_id=body.drill_down_entity_id,
        focus=body.focus,
        travel_mode=body.travel_mode,
        manual_excerpts=[e.model_dump() for e in body.manual_excerpts],
        confirmed_tokens=confirmed,
        idempotency_key=idempotency_key,
    )
    return StartDossierResponse(dossier=_dossier_model(dossier), job_id=job.id)


@router.get("/dossiers")
async def list_world_dossiers(
    project_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    scope: AccessScope = Depends(get_project_scope),
    service: WorldResearchService = Depends(_service),
) -> WorldDossierListModel:
    items = await service.list_dossiers(scope, scope.workspace_id or "", project_id, limit=limit)
    return WorldDossierListModel(items=[_dossier_model(d) for d in items])


@router.get("/dossiers/{dossier_id}")
async def get_world_dossier(
    project_id: str,
    dossier_id: str,
    scope: AccessScope = Depends(get_project_scope),
    service: WorldResearchService = Depends(_service),
) -> WorldDossierModel:
    dossier = await service.get_dossier(scope, scope.workspace_id or "", project_id, dossier_id)
    return _dossier_model(dossier)


@router.patch("/dossiers/{dossier_id}")
async def update_world_dossier(
    project_id: str,
    dossier_id: str,
    body: UpdateDossierRequest,
    scope: AccessScope = Depends(require_project_scope),
    service: WorldResearchService = Depends(_service),
) -> WorldDossierModel:
    updated = await service.update_dossier(
        scope,
        scope.workspace_id or "",
        project_id,
        dossier_id,
        era_genre_brief=body.era_genre_brief,
        parallelism_mode=body.parallelism_mode,
        content=body.content,
        add_manual_excerpts=[e.model_dump() for e in body.add_manual_excerpts],
    )
    return _dossier_model(updated)


@router.delete("/dossiers/{dossier_id}", status_code=204)
async def delete_world_dossier(
    project_id: str,
    dossier_id: str,
    scope: AccessScope = Depends(require_project_scope),
    service: WorldResearchService = Depends(_service),
) -> Response:
    await service.delete_dossier(scope, scope.workspace_id or "", project_id, dossier_id)
    return Response(status_code=204)


@router.post("/dossiers/{dossier_id}/seed-review")
async def seed_world_dossier_to_review(
    project_id: str,
    dossier_id: str,
    body: SeedReviewRequest,
    scope: AccessScope = Depends(require_project_scope),
    service: WorldResearchService = Depends(_service),
) -> SeedReviewResponse:
    result = await service.seed_to_review(
        scope,
        scope.workspace_id or "",
        project_id,
        dossier_id,
        include_events=body.include_events,
        include_distances=body.include_distances,
    )
    return SeedReviewResponse(
        dossier_id=result.dossier_id,
        proposal_id=result.proposal_id,
        via=result.via,
        status=result.status,
        operations_count=result.operations_count,
        notes_saved=result.notes_saved,
        mappings_saved=result.mappings_saved,
        travel_times_applied=result.travel_times_applied,
        suggested_travel_times=list(result.suggested_travel_times),
    )


@router.post("/dossiers/{dossier_id}/seed-visuals")
async def seed_world_dossier_visuals(
    project_id: str,
    dossier_id: str,
    body: SeedVisualsRequest,
    scope: AccessScope = Depends(require_project_scope),
    service: WorldResearchService = Depends(_service),
) -> SeedVisualsResponse:
    result = await service.seed_visuals(
        scope,
        scope.workspace_id or "",
        project_id,
        dossier_id,
        theme_id=body.theme_id,
    )
    return SeedVisualsResponse(
        dossier_id=result.dossier_id,
        theme_id=result.style.theme_id.value,
        base_checkpoint=result.style.base_checkpoint,
        negative_guidance=result.style.negative_guidance,
        prompt_seeds=list(result.prompt_seeds),
    )


@router.post("/dossiers/{dossier_id}/check-anachronisms")
async def check_world_anachronisms(
    project_id: str,
    dossier_id: str,
    body: CheckAnachronismsRequest,
    confirmed: int | None = Depends(confirmed_tokens),
    scope: AccessScope = Depends(require_project_scope),
    service: WorldResearchService = Depends(_service),
) -> AnachronismReportModel:
    report = await service.check_anachronisms(
        scope,
        scope.workspace_id or "",
        project_id,
        dossier_id,
        plan_id=body.plan_id,
        text=body.text,
        confirmed_tokens=confirmed,
    )
    return AnachronismReportModel(summary=report.summary, issues=list(report.issues))


@router.get("/parallel-map")
async def list_parallel_map(
    project_id: str,
    dossier_id: str | None = Query(default=None),
    scope: AccessScope = Depends(get_project_scope),
    service: WorldResearchService = Depends(_service),
) -> ParallelMapListModel:
    items = await service.list_parallel_map(
        scope, scope.workspace_id or "", project_id, dossier_id=dossier_id
    )
    return ParallelMapListModel(items=[_mapping_model(m) for m in items])
