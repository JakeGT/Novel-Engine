"""Domain records for canon-grounded image generation, LoRAs, and two-tier GPU routing (ADR-028)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from backend.domain.identity import utcnow


class ThemeId(StrEnum):
    ANIME_MANGA = "anime-manga"
    WESTERN_ANIMATION = "western-animation"
    REALISM = "realism"
    PAINTERLY = "painterly"


THEME_LABELS: dict[ThemeId, str] = {
    ThemeId.ANIME_MANGA: "Anime / Manga",
    ThemeId.WESTERN_ANIMATION: "Western Animation",
    ThemeId.REALISM: "Realism",
    ThemeId.PAINTERLY: "Painterly",
}

DEFAULT_CHECKPOINTS: dict[ThemeId, str] = {
    ThemeId.ANIME_MANGA: "illustrious-xl-v1",
    ThemeId.WESTERN_ANIMATION: "sdxl-stylized-v1",
    ThemeId.REALISM: "flux-dev-v1",
    ThemeId.PAINTERLY: "flux-dev-v1",
}


class VisualTask(StrEnum):
    PORTRAIT = "portrait"
    PROP_SHEET = "prop_sheet"
    LOCATION_CARD = "location_card"
    SCENE_ILLUSTRATION = "scene_illustration"
    SCENE_COMPOSE = "scene_compose"
    INPAINT = "inpaint"


class LoraScopeKind(StrEnum):
    CHARACTER = "character"
    ITEM = "item"
    LOCATION = "location"
    STYLE = "style"


class LoraStatus(StrEnum):
    DRAFT = "draft"
    READY_TO_TRAIN = "ready_to_train"
    TRAINING = "training"
    AWAITING_REVIEW = "awaiting_review"
    ACTIVE = "active"
    RETIRED = "retired"
    FAILED = "failed"
    NEEDS_RETRAIN = "needs_retrain"


class VisualDraftStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    READY = "ready"
    KEPT = "kept"
    DISCARDED = "discarded"
    FAILED = "failed"


@dataclass(frozen=True)
class GpuEndpointConfig:
    tier: str  # "site" | "workspace"
    base_url: str
    bearer_token: str = ""
    webhook_secret: str = ""
    allow_custom_workflows: bool = False
    daily_image_quota: int | None = None
    daily_lora_quota: int | None = None


@dataclass(frozen=True)
class GpuCapabilities:
    themes: tuple[str, ...]
    tasks: tuple[str, ...]
    checkpoints: tuple[str, ...]
    allow_custom_workflows: bool = False
    trainer_backends: tuple[str, ...] = ("ai-toolkit",)
    worker_label: str = "gpu-service"


@dataclass(frozen=True)
class VisualStyle:
    workspace_id: str
    project_id: str
    theme_id: ThemeId = ThemeId.REALISM
    base_checkpoint: str = "flux-dev-v1"
    seed_policy: str = "random"
    negative_guidance: str = ""
    style_lora_id: str | None = None
    updated_at: datetime = field(default_factory=utcnow)


@dataclass(frozen=True)
class LoraDatasetItem:
    asset_id: str
    version_id: str
    caption: str
    region_box: tuple[float, float, float, float] | None = None


@dataclass(frozen=True)
class LoraDataset:
    workspace_id: str
    project_id: str
    id: str
    entity_id: str | None
    scope_kind: LoraScopeKind
    trigger_word: str
    items: tuple[dict[str, Any], ...] = ()
    bundle_object_key: str | None = None
    bundle_sha256: str | None = None
    locked_at: datetime | None = None
    created_by: str | None = None
    created_at: datetime = field(default_factory=utcnow)


@dataclass(frozen=True)
class LoraAdapter:
    workspace_id: str
    project_id: str
    id: str
    dataset_id: str | None
    entity_id: str | None
    scope_kind: LoraScopeKind
    name: str
    trigger_word: str
    theme_id: ThemeId
    base_checkpoint: str
    status: LoraStatus = LoraStatus.DRAFT
    branch_id: str | None = None
    applies_from: int | None = None
    applies_until: int | None = None
    weights_object_key: str | None = None
    weights_sha256: str | None = None
    weights_bytes: int = 0
    validation_grid_key: str | None = None
    recipe: dict[str, Any] = field(default_factory=dict)
    default_strength: float = 0.85
    created_by: str | None = None
    created_at: datetime = field(default_factory=utcnow)
    activated_at: datetime | None = None


@dataclass(frozen=True)
class VisualContextManifest:
    target_kind: str
    target_id: str
    branch_id: str | None
    story_time: int | None
    theme_id: str
    base_checkpoint: str
    prompt: str
    negative_prompt: str
    facts_used: tuple[str, ...] = ()
    secrets_excluded: int = 0
    secrets_included: bool = False
    reference_asset_ids: tuple[str, ...] = ()
    loras_used: tuple[dict[str, Any], ...] = ()
    composition_slots: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class VisualDraft:
    workspace_id: str
    project_id: str
    id: str
    target_kind: str
    target_id: str
    task: VisualTask
    theme_id: ThemeId
    status: VisualDraftStatus = VisualDraftStatus.QUEUED
    branch_id: str | None = None
    story_time: int | None = None
    prompt_text: str = ""
    negative_prompt: str = ""
    manifest: dict[str, Any] = field(default_factory=dict)
    object_key: str | None = None
    preview_key: str | None = None
    thumb_key: str | None = None
    sha256: str | None = None
    width: int = 0
    height: int = 0
    seed: int | None = None
    kept_asset_id: str | None = None
    kept_version_id: str | None = None
    job_id: str | None = None
    created_by: str | None = None
    created_at: datetime = field(default_factory=utcnow)


@dataclass(frozen=True)
class GpuJobStatus:
    job_id: str
    status: str  # "queued" | "running" | "succeeded" | "failed" | "cancelled"
    stage: str = ""
    progress: int = 0
    outputs: tuple[dict[str, Any], ...] = ()
    error: str | None = None


__all__ = [
    "DEFAULT_CHECKPOINTS",
    "THEME_LABELS",
    "GpuCapabilities",
    "GpuEndpointConfig",
    "GpuJobStatus",
    "LoraAdapter",
    "LoraDataset",
    "LoraDatasetItem",
    "LoraScopeKind",
    "LoraStatus",
    "ThemeId",
    "VisualContextManifest",
    "VisualDraft",
    "VisualDraftStatus",
    "VisualStyle",
    "VisualTask",
]
