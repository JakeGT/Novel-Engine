"""HTTP API for project visual style, explainable context preview, and visual drafts (ADR-028)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from backend.api.auth import get_project_scope, require_project_scope
from backend.api.dependencies import get_container
from backend.container import Container
from backend.domain.identity import AccessScope
from backend.domain.visuals import ThemeId, VisualDraft, VisualTask

router = APIRouter(prefix="/projects/{project_id}", tags=["visuals"])


class VisualStyleModel(BaseModel):
    theme_id: ThemeId
    base_checkpoint: str
    seed_policy: str = "random"
    negative_guidance: str = ""
    style_lora_id: str | None = None
    updated_at: datetime | None = None


class UpdateVisualStyleRequest(BaseModel):
    theme_id: ThemeId
    base_checkpoint: str | None = None
    seed_policy: str = "random"
    negative_guidance: str = ""
    style_lora_id: str | None = None


class VisualContextPreviewRequest(BaseModel):
    target_kind: str = Field(pattern="^(entity|scene|plan_item)$")
    target_id: str
    task: VisualTask = VisualTask.PORTRAIT
    story_time: int | None = None
    include_secrets: bool = False
    extra_prompt: str = ""


class VisualContextManifestModel(BaseModel):
    target_kind: str
    target_id: str
    branch_id: str | None = None
    story_time: int | None = None
    theme_id: str
    base_checkpoint: str
    prompt: str
    negative_prompt: str
    facts_used: list[str]
    secrets_excluded: int
    secrets_included: bool
    reference_asset_ids: list[str]
    loras_used: list[dict[str, Any]]
    composition_slots: list[dict[str, Any]]


class CreateVisualDraftRequest(VisualContextPreviewRequest):
    count: int = Field(default=1, ge=1, le=4)
    seed: int | None = None
    idempotency_key: str = ""


class CreateVisualDraftResponse(BaseModel):
    job_id: str
    manifest: VisualContextManifestModel


class VisualDraftModel(BaseModel):
    id: str
    target_kind: str
    target_id: str
    task: str
    theme_id: str
    status: str
    story_time: int | None = None
    prompt_text: str
    negative_prompt: str
    manifest: dict[str, Any]
    sha256: str | None = None
    width: int
    height: int
    seed: int | None = None
    kept_asset_id: str | None = None
    kept_version_id: str | None = None
    job_id: str | None = None
    created_at: datetime


class VisualDraftListModel(BaseModel):
    items: list[VisualDraftModel]


class KeepVisualDraftRequest(BaseModel):
    name: str | None = None
    expected_revision: int | None = None


class VisualCheckFindingModel(BaseModel):
    claim: str
    severity: str = "warn"
    evidence: str = ""
    region: list[float] | None = None


class VisualCheckResponse(BaseModel):
    findings: list[VisualCheckFindingModel]


class InpaintVisualDraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    region: tuple[float, float, float, float]
    extra_prompt: str = Field(default="", max_length=1000)
    seed: int | None = None


class InpaintVisualDraftResponse(BaseModel):
    job_id: str
    manifest: VisualContextManifestModel


def _draft_model(d: VisualDraft) -> VisualDraftModel:
    return VisualDraftModel(
        id=d.id,
        target_kind=d.target_kind,
        target_id=d.target_id,
        task=d.task.value,
        theme_id=d.theme_id.value,
        status=d.status.value,
        story_time=d.story_time,
        prompt_text=d.prompt_text,
        negative_prompt=d.negative_prompt,
        manifest=d.manifest,
        sha256=d.sha256,
        width=d.width,
        height=d.height,
        seed=d.seed,
        kept_asset_id=d.kept_asset_id,
        kept_version_id=d.kept_version_id,
        job_id=d.job_id,
        created_at=d.created_at,
    )


def _manifest_model(m: Any) -> VisualContextManifestModel:
    return VisualContextManifestModel(
        target_kind=m.target_kind,
        target_id=m.target_id,
        branch_id=m.branch_id,
        story_time=m.story_time,
        theme_id=m.theme_id,
        base_checkpoint=m.base_checkpoint,
        prompt=m.prompt,
        negative_prompt=m.negative_prompt,
        facts_used=list(m.facts_used),
        secrets_excluded=m.secrets_excluded,
        secrets_included=m.secrets_included,
        reference_asset_ids=list(m.reference_asset_ids),
        loras_used=list(m.loras_used),
        composition_slots=list(m.composition_slots),
    )


@router.get("/visual-style", response_model=VisualStyleModel)
async def get_visual_style(
    project_id: str,
    scope: AccessScope = Depends(get_project_scope),
    container: Container = Depends(get_container),
) -> VisualStyleModel:
    style = await container.visual_service.get_style(scope, scope.workspace_id or "", project_id)
    return VisualStyleModel(
        theme_id=style.theme_id,
        base_checkpoint=style.base_checkpoint,
        seed_policy=style.seed_policy,
        negative_guidance=style.negative_guidance,
        style_lora_id=style.style_lora_id,
        updated_at=style.updated_at,
    )


@router.put("/visual-style", response_model=VisualStyleModel)
async def put_visual_style(
    project_id: str,
    body: UpdateVisualStyleRequest,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> VisualStyleModel:
    style = await container.visual_service.set_style(
        scope,
        scope.workspace_id or "",
        project_id,
        theme_id=body.theme_id,
        base_checkpoint=body.base_checkpoint,
        seed_policy=body.seed_policy,
        negative_guidance=body.negative_guidance,
        style_lora_id=body.style_lora_id,
    )
    return VisualStyleModel(
        theme_id=style.theme_id,
        base_checkpoint=style.base_checkpoint,
        seed_policy=style.seed_policy,
        negative_guidance=style.negative_guidance,
        style_lora_id=style.style_lora_id,
        updated_at=style.updated_at,
    )


@router.post("/visual-context/preview", response_model=VisualContextManifestModel)
async def preview_visual_context(
    project_id: str,
    body: VisualContextPreviewRequest,
    scope: AccessScope = Depends(get_project_scope),
    container: Container = Depends(get_container),
) -> VisualContextManifestModel:
    manifest = await container.visual_service.preview_context(
        scope,
        scope.workspace_id or "",
        project_id,
        target_kind=body.target_kind,
        target_id=body.target_id,
        task=body.task,
        story_time=body.story_time,
        include_secrets=body.include_secrets,
        extra_prompt=body.extra_prompt,
    )
    return _manifest_model(manifest)


@router.post("/visual-drafts", status_code=202, response_model=CreateVisualDraftResponse)
async def create_visual_drafts(
    project_id: str,
    body: CreateVisualDraftRequest,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> CreateVisualDraftResponse:
    job, manifest = await container.visual_service.start_generate(
        scope,
        scope.workspace_id or "",
        project_id,
        target_kind=body.target_kind,
        target_id=body.target_id,
        task=body.task,
        count=body.count,
        story_time=body.story_time,
        include_secrets=body.include_secrets,
        extra_prompt=body.extra_prompt,
        seed=body.seed,
        idempotency_key=body.idempotency_key,
    )
    return CreateVisualDraftResponse(job_id=job.id, manifest=_manifest_model(manifest))


@router.get("/visual-drafts", response_model=VisualDraftListModel)
async def list_visual_drafts(
    project_id: str,
    target_kind: str | None = Query(default=None),
    target_id: str | None = Query(default=None),
    scope: AccessScope = Depends(get_project_scope),
    container: Container = Depends(get_container),
) -> VisualDraftListModel:
    items = await container.visual_service.list_drafts(
        scope,
        scope.workspace_id or "",
        project_id,
        target_kind=target_kind,
        target_id=target_id,
    )
    return VisualDraftListModel(items=[_draft_model(d) for d in items])


@router.get("/visual-drafts/{draft_id}/image")
async def get_visual_draft_image(
    project_id: str,
    draft_id: str,
    scope: AccessScope = Depends(get_project_scope),
    container: Container = Depends(get_container),
) -> Response:
    data = await container.visual_service.get_draft_image(
        scope, scope.workspace_id or "", project_id, draft_id
    )
    return Response(content=data, media_type="image/png")


@router.post("/visual-drafts/{draft_id}/keep", response_model=VisualDraftModel)
async def keep_visual_draft(
    project_id: str,
    draft_id: str,
    body: KeepVisualDraftRequest,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> VisualDraftModel:
    draft = await container.visual_service.keep_draft(
        scope,
        scope.workspace_id or "",
        project_id,
        draft_id,
        name=body.name,
        expected_revision=body.expected_revision,
    )
    return _draft_model(draft)


@router.post("/visual-drafts/{draft_id}/discard", response_model=VisualDraftModel)
async def discard_visual_draft(
    project_id: str,
    draft_id: str,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> VisualDraftModel:
    draft = await container.visual_service.discard_draft(
        scope, scope.workspace_id or "", project_id, draft_id
    )
    return _draft_model(draft)


@router.post("/visual-drafts/{draft_id}/check", response_model=VisualCheckResponse)
async def check_visual_draft(
    project_id: str,
    draft_id: str,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> VisualCheckResponse:
    findings = await container.visual_service.check_draft(
        scope, scope.workspace_id or "", project_id, draft_id
    )
    return VisualCheckResponse(findings=[VisualCheckFindingModel(**f) for f in findings])


@router.post(
    "/visual-drafts/{draft_id}/inpaint",
    status_code=202,
    response_model=InpaintVisualDraftResponse,
)
async def inpaint_visual_draft(
    project_id: str,
    draft_id: str,
    body: InpaintVisualDraftRequest,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> InpaintVisualDraftResponse:
    job, manifest = await container.visual_service.inpaint_draft(
        scope,
        scope.workspace_id or "",
        project_id,
        draft_id,
        region=body.region,
        extra_prompt=body.extra_prompt,
        seed=body.seed,
    )
    return InpaintVisualDraftResponse(job_id=job.id, manifest=_manifest_model(manifest))


__all__ = ["router"]
