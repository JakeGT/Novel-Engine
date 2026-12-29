"""HTTP endpoints for zero-token Book Pacing & Reverse Outline + opt-in Plan Drift check (ADR-031, WRT-004)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends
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
from backend.services.pacing_service import MAX_DRIFT_SCENES, PacingService

router = APIRouter(prefix="/projects/{project_id}", tags=["pacing"])


def get_pacing_service(container: Container = Depends(get_container)) -> PacingService:
    return container.pacing_service  # type: ignore[no-any-return]


class ScenePacingModel(BaseModel):
    plan_id: str
    scene_number: int
    title: str
    arc_id: str | None = None
    arc_title: str | None = None
    beat_id: str | None = None
    beat_title: str | None = None
    pov_entity_id: str | None = None
    pov_name: str | None = None
    written: bool
    words: int
    dialogue_share: float
    sentence_mean: float
    pace_tag: str
    outcome: str | None = None
    planned_goal: str = ""
    planned_obstacle: str = ""
    planned_summary: str = ""
    written_summary: str = ""
    tk_count: int = 0
    open_comments: int = 0
    open_checks: int = 0


class PovBalanceModel(BaseModel):
    entity_id: str | None = None
    name: str
    scene_count: int
    written_scene_count: int
    word_count: int
    word_share: float
    max_gap_scenes: int
    longest_gap_after_scene: int | None = None
    gap_warning: bool = False


class PartPacingModel(BaseModel):
    plan_id: str
    kind: Literal["arc", "beat"]
    title: str
    scene_count: int
    written_scenes: int
    words: int
    word_share: float


class PacingAlertModel(BaseModel):
    kind: str
    severity: str
    message: str
    scene_numbers: list[int] = Field(default_factory=list)


class BookPacingResponse(BaseModel):
    total_scenes: int
    written_scenes: int
    total_words: int
    avg_scene_words: int
    overall_dialogue_share: float
    total_tk_markers: int
    pov_balance: list[PovBalanceModel] = Field(default_factory=list)
    arcs: list[PartPacingModel] = Field(default_factory=list)
    beats: list[PartPacingModel] = Field(default_factory=list)
    alerts: list[PacingAlertModel] = Field(default_factory=list)
    scenes: list[ScenePacingModel] = Field(default_factory=list)


class PlanDriftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan_ids: list[str] | None = Field(default=None, max_length=MAX_DRIFT_SCENES)


class PlanDriftEstimateResponse(BaseModel):
    scenes_included: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    context_words: int
    sending: SendingModel | None = None


class PlanDriftFindingModel(BaseModel):
    scene_number: int
    scene_title: str
    plan_id: str
    kind: str
    severity: str
    message: str
    suggestion: str = ""


class PlanDriftResponse(BaseModel):
    model: str
    prompt_version: str
    scenes_checked: int
    summary: str
    findings: list[PlanDriftFindingModel] = Field(default_factory=list)


@router.get("/pacing", response_model=BookPacingResponse)
async def get_book_pacing(
    project_id: str,
    scope: AccessScope = Depends(get_project_scope),
    service: PacingService = Depends(get_pacing_service),
) -> BookPacingResponse:
    report = await service.book_pacing(scope, scope.workspace_id or "", project_id)
    return BookPacingResponse(
        total_scenes=report.total_scenes,
        written_scenes=report.written_scenes,
        total_words=report.total_words,
        avg_scene_words=report.avg_scene_words,
        overall_dialogue_share=report.overall_dialogue_share,
        total_tk_markers=report.total_tk_markers,
        pov_balance=[
            PovBalanceModel(
                entity_id=p.entity_id,
                name=p.name,
                scene_count=p.scene_count,
                written_scene_count=p.written_scene_count,
                word_count=p.word_count,
                word_share=p.word_share,
                max_gap_scenes=p.max_gap_scenes,
                longest_gap_after_scene=p.longest_gap_after_scene,
                gap_warning=p.gap_warning,
            )
            for p in report.pov_balance
        ],
        arcs=[
            PartPacingModel(
                plan_id=a.plan_id,
                kind=a.kind,
                title=a.title,
                scene_count=a.scene_count,
                written_scenes=a.written_scenes,
                words=a.words,
                word_share=a.word_share,
            )
            for a in report.arcs
        ],
        beats=[
            PartPacingModel(
                plan_id=b.plan_id,
                kind=b.kind,
                title=b.title,
                scene_count=b.scene_count,
                written_scenes=b.written_scenes,
                words=b.words,
                word_share=b.word_share,
            )
            for b in report.beats
        ],
        alerts=[
            PacingAlertModel(
                kind=al.kind,
                severity=al.severity,
                message=al.message,
                scene_numbers=list(al.scene_numbers),
            )
            for al in report.alerts
        ],
        scenes=[
            ScenePacingModel(
                plan_id=s.plan_id,
                scene_number=s.scene_number,
                title=s.title,
                arc_id=s.arc_id,
                arc_title=s.arc_title,
                beat_id=s.beat_id,
                beat_title=s.beat_title,
                pov_entity_id=s.pov_entity_id,
                pov_name=s.pov_name,
                written=s.written,
                words=s.words,
                dialogue_share=s.dialogue_share,
                sentence_mean=s.sentence_mean,
                pace_tag=s.pace_tag,
                outcome=s.outcome,
                planned_goal=s.planned_goal,
                planned_obstacle=s.planned_obstacle,
                planned_summary=s.planned_summary,
                written_summary=s.written_summary,
                tk_count=s.tk_count,
                open_comments=s.open_comments,
                open_checks=s.open_checks,
            )
            for s in report.scenes
        ],
    )


@router.post("/pacing/plan-drift/estimate", response_model=PlanDriftEstimateResponse)
async def estimate_plan_drift(
    project_id: str,
    body: PlanDriftRequest | None = None,
    scope: AccessScope = Depends(require_project_read_csrf),
    service: PacingService = Depends(get_pacing_service),
) -> PlanDriftEstimateResponse:
    est = await service.estimate_plan_drift(
        scope,
        scope.workspace_id or "",
        project_id,
        plan_ids=body.plan_ids if body else None,
    )
    return PlanDriftEstimateResponse(
        scenes_included=est.scenes_included,
        prompt_tokens=est.prompt_tokens,
        completion_tokens=est.completion_tokens,
        total_tokens=est.total,
        context_words=est.context_words,
        sending=SendingModel(**est.sending.as_dict()) if est.sending is not None else None,
    )


@router.post("/pacing/plan-drift", response_model=PlanDriftResponse)
async def run_plan_drift(
    project_id: str,
    body: PlanDriftRequest | None = None,
    scope: AccessScope = Depends(require_project_scope),
    service: PacingService = Depends(get_pacing_service),
    confirmed: int | None = Depends(confirmed_tokens),
) -> PlanDriftResponse:
    outcome = await service.check_plan_drift(
        scope,
        scope.workspace_id or "",
        project_id,
        plan_ids=body.plan_ids if body else None,
        confirmed_tokens=confirmed,
    )
    return PlanDriftResponse(
        model=outcome.model,
        prompt_version=outcome.prompt_version,
        scenes_checked=outcome.scenes_checked,
        summary=outcome.report.summary,
        findings=[
            PlanDriftFindingModel(
                scene_number=f.scene_number,
                scene_title=f.scene_title,
                plan_id=f.plan_id,
                kind=f.kind,
                severity=f.severity,
                message=f.message,
                suggestion=f.suggestion,
            )
            for f in outcome.report.findings
        ],
    )
