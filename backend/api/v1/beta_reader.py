"""HTTP endpoints for the Spoiler-Free Simulated Beta Reader (ADR-031, WRT-005)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, Query, status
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
from backend.domain.beta_reader import (
    MAX_CUSTOM_LENS_LEN,
    BetaLens,
    BetaReaderNote,
    BetaReaderRun,
)
from backend.domain.identity import AccessScope
from backend.services.beta_reader_service import BetaReaderService

router = APIRouter(prefix="/projects/{project_id}/beta-reader", tags=["beta-reader"])


def get_beta_reader_service(
    container: Container = Depends(get_container),
) -> BetaReaderService:
    return container.beta_reader_service  # type: ignore[no-any-return]


class BetaReaderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope_kind: Literal["whole", "arc", "beat", "range"] = "whole"
    scope_id: str | None = Field(default=None, max_length=200)
    start_scene: int | None = Field(default=None, ge=1)
    end_scene: int | None = Field(default=None, ge=1)
    lens: BetaLens = BetaLens.GENERAL
    custom_lens: str = Field(default="", max_length=MAX_CUSTOM_LENS_LEN)


class BetaReaderEstimateResponse(BaseModel):
    scope_kind: str
    scope_id: str | None = None
    scenes_total: int
    written_scenes: int
    words: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    sending: SendingModel | None = None


class BetaReaderRunModel(BaseModel):
    id: str
    branch_id: str | None = None
    job_id: str | None = None
    lens: BetaLens
    custom_lens: str = ""
    scope_kind: str
    scope_id: str | None = None
    status: str
    model: str = ""
    scene_count: int
    scenes_completed: int
    mental_model: dict[str, Any] = Field(default_factory=dict)
    takeaway_report: dict[str, Any] | None = None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None


class BetaReaderNoteModel(BaseModel):
    id: str
    run_id: str
    plan_id: str
    scene_number: int
    scene_title: str
    source_id: str | None = None
    version_id: str | None = None
    summary_reaction: str
    emotional_arc: str = ""
    questions_raised: list[str] = Field(default_factory=list)
    predictions: list[str] = Field(default_factory=list)
    confusion_points: list[str] = Field(default_factory=list)
    highlights: list[str] = Field(default_factory=list)
    engagement_score: int = 3
    mental_model_snapshot: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class BetaReaderStartResponse(BaseModel):
    run: BetaReaderRunModel
    job_id: str


class BetaReaderRunListResponse(BaseModel):
    items: list[BetaReaderRunModel] = Field(default_factory=list)


class BetaReaderDetailResponse(BaseModel):
    run: BetaReaderRunModel
    notes: list[BetaReaderNoteModel] = Field(default_factory=list)


def _run_model(run: BetaReaderRun) -> BetaReaderRunModel:
    return BetaReaderRunModel(
        id=run.id,
        branch_id=run.branch_id,
        job_id=run.job_id,
        lens=run.lens,
        custom_lens=run.custom_lens,
        scope_kind=run.scope_kind,
        scope_id=run.scope_id,
        status=run.status,
        model=run.model,
        scene_count=run.scene_count,
        scenes_completed=run.scenes_completed,
        mental_model=dict(run.mental_model),
        takeaway_report=dict(run.takeaway_report) if run.takeaway_report is not None else None,
        created_at=run.created_at,
        updated_at=run.updated_at,
        completed_at=run.completed_at,
    )


def _note_model(note: BetaReaderNote) -> BetaReaderNoteModel:
    return BetaReaderNoteModel(
        id=note.id,
        run_id=note.run_id,
        plan_id=note.plan_id,
        scene_number=note.scene_number,
        scene_title=note.scene_title,
        source_id=note.source_id,
        version_id=note.version_id,
        summary_reaction=note.summary_reaction,
        emotional_arc=note.emotional_arc,
        questions_raised=list(note.questions_raised),
        predictions=list(note.predictions),
        confusion_points=list(note.confusion_points),
        highlights=list(note.highlights),
        engagement_score=note.engagement_score,
        mental_model_snapshot=dict(note.mental_model_snapshot),
        created_at=note.created_at,
    )


@router.post("/estimate", response_model=BetaReaderEstimateResponse)
async def estimate_beta_reader(
    project_id: str,
    body: BetaReaderRequest,
    scope: AccessScope = Depends(require_project_read_csrf),
    service: BetaReaderService = Depends(get_beta_reader_service),
) -> BetaReaderEstimateResponse:
    est = await service.estimate(
        scope,
        scope.workspace_id or "",
        project_id,
        scope_kind=body.scope_kind,
        scope_id=body.scope_id,
        start_scene=body.start_scene,
        end_scene=body.end_scene,
        lens=body.lens,
        custom_lens=body.custom_lens,
    )
    return BetaReaderEstimateResponse(
        scope_kind=est.scope_kind,
        scope_id=est.scope_id,
        scenes_total=est.scenes_total,
        written_scenes=est.written_scenes,
        words=est.words,
        prompt_tokens=est.prompt_tokens,
        completion_tokens=est.completion_tokens,
        total_tokens=est.total,
        sending=SendingModel(**est.sending.as_dict()) if est.sending is not None else None,
    )


@router.post("/runs", response_model=BetaReaderStartResponse, status_code=status.HTTP_202_ACCEPTED)
async def start_beta_reader_run(
    project_id: str,
    body: BetaReaderRequest,
    scope: AccessScope = Depends(require_project_scope),
    service: BetaReaderService = Depends(get_beta_reader_service),
    confirmed: int | None = Depends(confirmed_tokens),
    idempotency_key: str = Header(default="", alias="Idempotency-Key", max_length=200),
) -> BetaReaderStartResponse:
    run, job = await service.start_run(
        scope,
        scope.workspace_id or "",
        project_id,
        scope_kind=body.scope_kind,
        scope_id=body.scope_id,
        start_scene=body.start_scene,
        end_scene=body.end_scene,
        lens=body.lens,
        custom_lens=body.custom_lens,
        confirmed_tokens=confirmed,
        idempotency_key=idempotency_key,
    )
    return BetaReaderStartResponse(run=_run_model(run), job_id=job.id)


@router.get("/runs", response_model=BetaReaderRunListResponse)
async def list_beta_reader_runs(
    project_id: str,
    limit: int = Query(default=30, ge=1, le=100),
    scope: AccessScope = Depends(get_project_scope),
    service: BetaReaderService = Depends(get_beta_reader_service),
) -> BetaReaderRunListResponse:
    runs = await service.list_runs(scope, scope.workspace_id or "", project_id, limit=limit)
    return BetaReaderRunListResponse(items=[_run_model(r) for r in runs])


@router.get("/runs/{run_id}", response_model=BetaReaderDetailResponse)
async def get_beta_reader_run(
    project_id: str,
    run_id: str,
    scope: AccessScope = Depends(get_project_scope),
    service: BetaReaderService = Depends(get_beta_reader_service),
) -> BetaReaderDetailResponse:
    run, notes = await service.get_run(scope, scope.workspace_id or "", project_id, run_id)
    return BetaReaderDetailResponse(
        run=_run_model(run),
        notes=[_note_model(n) for n in notes],
    )
