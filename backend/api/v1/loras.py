"""HTTP API for guided two-gate LoRA datasets and adapter lifecycle (ADR-028)."""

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
from backend.domain.visuals import LoraAdapter, LoraDataset, LoraScopeKind

router = APIRouter(prefix="/projects/{project_id}", tags=["loras"])


class BootstrapLoraRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity_id: str
    count: int = Field(default=2, ge=1, le=4)
    extra_prompt: str = Field(default="", max_length=2_000)


class CreateLoraDatasetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity_id: str | None = None
    scope_kind: LoraScopeKind = LoraScopeKind.CHARACTER
    name: str = Field(min_length=1, max_length=120)
    items: list[dict[str, Any]] = Field(default_factory=list)


class UpdateLoraDatasetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[dict[str, Any]]


class CaptionDatasetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject_name: str = Field(min_length=1, max_length=120)
    notes: str = Field(default="", max_length=2_000)


class LoraDatasetModel(BaseModel):
    id: str
    entity_id: str | None = None
    scope_kind: str
    trigger_word: str
    items: list[dict[str, Any]]
    bundle_sha256: str | None = None
    locked_at: datetime | None = None
    created_at: datetime


class LoraDatasetListModel(BaseModel):
    items: list[LoraDatasetModel]


class TrainLoraRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: str
    name: str = Field(min_length=1, max_length=120)
    base_checkpoint: str | None = None
    steps: int = Field(default=800, ge=10, le=10_000)
    default_strength: float = Field(default=0.85, ge=0.0, le=1.5, allow_inf_nan=False)
    idempotency_key: str = Field(default="", max_length=200)


class LoraAdapterModel(BaseModel):
    id: str
    dataset_id: str | None = None
    entity_id: str | None = None
    scope_kind: str
    name: str
    trigger_word: str
    theme_id: str
    base_checkpoint: str
    status: str
    branch_id: str | None = None
    applies_from: int | None = None
    applies_until: int | None = None
    weights_sha256: str | None = None
    weights_bytes: int
    has_validation_grid: bool
    recipe: dict[str, Any]
    default_strength: float
    created_at: datetime
    activated_at: datetime | None = None


class LoraAdapterListModel(BaseModel):
    items: list[LoraAdapterModel]


class TrainLoraResponse(BaseModel):
    job_id: str
    adapter: LoraAdapterModel


class ActivateLoraRequest(BaseModel):
    applies_from: int | None = None
    applies_until: int | None = None
    branch_id: str | None = None
    default_strength: float | None = Field(default=None, ge=0.0, le=1.5)


def _ds_model(ds: LoraDataset) -> LoraDatasetModel:
    return LoraDatasetModel(
        id=ds.id,
        entity_id=ds.entity_id,
        scope_kind=ds.scope_kind.value,
        trigger_word=ds.trigger_word,
        items=list(ds.items),
        bundle_sha256=ds.bundle_sha256,
        locked_at=ds.locked_at,
        created_at=ds.created_at,
    )


def _adapter_model(a: LoraAdapter) -> LoraAdapterModel:
    return LoraAdapterModel(
        id=a.id,
        dataset_id=a.dataset_id,
        entity_id=a.entity_id,
        scope_kind=a.scope_kind.value,
        name=a.name,
        trigger_word=a.trigger_word,
        theme_id=a.theme_id.value,
        base_checkpoint=a.base_checkpoint,
        status=a.status.value,
        branch_id=a.branch_id,
        applies_from=a.applies_from,
        applies_until=a.applies_until,
        weights_sha256=a.weights_sha256,
        weights_bytes=a.weights_bytes,
        has_validation_grid=bool(a.validation_grid_key),
        recipe=a.recipe,
        default_strength=a.default_strength,
        created_at=a.created_at,
        activated_at=a.activated_at,
    )


@router.post("/loras/bootstrap", status_code=202)
async def bootstrap_lora_frames(
    project_id: str,
    body: BootstrapLoraRequest,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    job, _manifest = await container.lora_service.bootstrap(
        scope,
        scope.workspace_id or "",
        project_id,
        entity_id=body.entity_id,
        count=body.count,
        extra_prompt=body.extra_prompt,
    )
    return {"job_id": job.id}


@router.get("/lora-datasets", response_model=LoraDatasetListModel)
async def list_lora_datasets(
    project_id: str,
    scope: AccessScope = Depends(get_project_scope),
    container: Container = Depends(get_container),
) -> LoraDatasetListModel:
    items = await container.lora_service.list_datasets(scope, scope.workspace_id or "", project_id)
    return LoraDatasetListModel(items=[_ds_model(d) for d in items])


@router.post("/lora-datasets", status_code=201, response_model=LoraDatasetModel)
async def create_lora_dataset(
    project_id: str,
    body: CreateLoraDatasetRequest,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> LoraDatasetModel:
    ds = await container.lora_service.create_dataset(
        scope,
        scope.workspace_id or "",
        project_id,
        entity_id=body.entity_id,
        scope_kind=body.scope_kind,
        name=body.name,
        items=body.items,
    )
    return _ds_model(ds)


@router.put("/lora-datasets/{dataset_id}", response_model=LoraDatasetModel)
async def update_lora_dataset(
    project_id: str,
    dataset_id: str,
    body: UpdateLoraDatasetRequest,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> LoraDatasetModel:
    ds = await container.lora_service.update_dataset(
        scope, scope.workspace_id or "", project_id, dataset_id, items=body.items
    )
    return _ds_model(ds)


@router.post("/lora-datasets/{dataset_id}/caption", response_model=LoraDatasetModel)
async def caption_lora_dataset(
    project_id: str,
    dataset_id: str,
    body: CaptionDatasetRequest,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> LoraDatasetModel:
    ds = await container.lora_service.draft_captions(
        scope,
        scope.workspace_id or "",
        project_id,
        dataset_id,
        subject_name=body.subject_name,
        notes=body.notes,
    )
    return _ds_model(ds)


@router.post("/lora-datasets/{dataset_id}/lock", response_model=LoraDatasetModel)
async def lock_lora_dataset(
    project_id: str,
    dataset_id: str,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> LoraDatasetModel:
    ds = await container.lora_service.lock_dataset(
        scope, scope.workspace_id or "", project_id, dataset_id
    )
    return _ds_model(ds)


@router.get("/loras", response_model=LoraAdapterListModel)
async def list_loras(
    project_id: str,
    entity_id: str | None = Query(default=None),
    scope: AccessScope = Depends(get_project_scope),
    container: Container = Depends(get_container),
) -> LoraAdapterListModel:
    items = await container.lora_service.list_adapters(
        scope, scope.workspace_id or "", project_id, entity_id=entity_id
    )
    return LoraAdapterListModel(items=[_adapter_model(a) for a in items])


@router.post("/loras/train", status_code=202, response_model=TrainLoraResponse)
async def train_lora(
    project_id: str,
    body: TrainLoraRequest,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> TrainLoraResponse:
    job, adapter = await container.lora_service.start_train(
        scope,
        scope.workspace_id or "",
        project_id,
        dataset_id=body.dataset_id,
        name=body.name,
        base_checkpoint=body.base_checkpoint,
        steps=body.steps,
        default_strength=body.default_strength,
        idempotency_key=body.idempotency_key,
    )
    return TrainLoraResponse(job_id=job.id, adapter=_adapter_model(adapter))


@router.get("/loras/{adapter_id}/validation-grid")
async def get_lora_validation_grid(
    project_id: str,
    adapter_id: str,
    scope: AccessScope = Depends(get_project_scope),
    container: Container = Depends(get_container),
) -> Response:
    data = await container.lora_service.get_validation_grid(
        scope, scope.workspace_id or "", project_id, adapter_id
    )
    return Response(content=data, media_type="image/png")


@router.post("/loras/{adapter_id}/activate", response_model=LoraAdapterModel)
async def activate_lora(
    project_id: str,
    adapter_id: str,
    body: ActivateLoraRequest,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> LoraAdapterModel:
    adapter = await container.lora_service.activate_adapter(
        scope,
        scope.workspace_id or "",
        project_id,
        adapter_id,
        applies_from=body.applies_from,
        applies_until=body.applies_until,
        branch_id=body.branch_id,
        default_strength=body.default_strength,
    )
    return _adapter_model(adapter)


@router.post("/loras/{adapter_id}/retire", response_model=LoraAdapterModel)
async def retire_lora(
    project_id: str,
    adapter_id: str,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> LoraAdapterModel:
    adapter = await container.lora_service.retire_adapter(
        scope, scope.workspace_id or "", project_id, adapter_id
    )
    return _adapter_model(adapter)


__all__ = ["router"]
