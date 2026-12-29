"""Guided two-gate LoRA dataset curation, training jobs, and time-scoped registry (ADR-028)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from dataclasses import replace
from typing import Any

from pydantic import BaseModel, Field

from backend.adapters.system import uuid7
from backend.core.logging import log_event
from backend.domain.errors import (
    CapabilityUnavailableError,
    ConflictError,
    NotFoundError,
    ValidationError,
)
from backend.domain.identity import AccessScope, utcnow
from backend.domain.image_metadata import strip_metadata
from backend.domain.jobs import Job
from backend.domain.prompts import prompt_version
from backend.domain.tenancy import Permission
from backend.domain.visuals import (
    LoraAdapter,
    LoraDataset,
    LoraScopeKind,
    LoraStatus,
    VisualTask,
)
from backend.services.job_runner import JobContext, JobSubmission
from backend.services.object_io import decode_bytes as _decode_bytes
from backend.services.object_io import object_open, object_put
from backend.services.provider_route import resolve_provider

logger = logging.getLogger(__name__)
LORA_TRAIN_JOB = "lora_train"
CAPTION_PROMPT_VERSION = prompt_version("lora-training-caption")


class LoraCaptionSheet(BaseModel):
    captions: list[str] = Field(default_factory=list)


def lora_training_caption_messages(
    trigger_word: str, subject_name: str, count: int, notes: str = ""
) -> list[dict[str, str]]:
    return [
        {
            "role": "system",
            "content": (
                "You write concise image-training captions for a LoRA dataset. "
                f"Start every caption with the exact trigger token '{trigger_word}'. "
                "Omit fixed identity traits so the model binds them to the trigger; "
                "describe variable clothing, pose, angle, background, and lighting instead."
            ),
        },
        {
            "role": "user",
            "content": (
                f"Subject: {subject_name}\n"
                f"Frames to caption: {count}\n"
                f"Extra notes: {notes or 'none'}\n"
                f"Return exactly {count} short captions."
            ),
        },
    ]


def make_trigger_word(name: str, existing: set[str]) -> str:
    """Generate a collision-free project trigger token (e.g. ``ne_aria_01``)."""
    slug = re.sub(r"[^a-z0-9]+", "_", (name or "subject").lower()).strip("_")[:20] or "subject"
    idx = 1
    while True:
        candidate = f"ne_{slug}_{idx:02d}"
        if candidate not in existing:
            return candidate
        idx += 1


class LoraService:
    def __init__(
        self,
        *,
        store: Any,
        routing: Any,
        adapter: Any,
        objects: Any,
        visual_service: Any = None,
        image_processor: Any = None,
        runner: Any = None,
        ai: Any = None,
        tenancy: Any = None,
        local_mode: bool = False,
        model: str | None = None,
        settings: Any = None,
        credentials: Any = None,
        usage: Any = None,
    ) -> None:
        self._store = store
        self._routing = routing
        self._adapter = adapter
        self._objects = objects
        self._visuals = visual_service
        self._processor = image_processor
        self._runner = runner
        self._ai = ai
        self._tenancy = tenancy
        self._local_mode = local_mode
        self._model = model
        self._settings = settings
        self._credentials = credentials
        self._usage = usage

    def register_jobs(self) -> None:
        if self._runner is not None:
            self._runner.register(LORA_TRAIN_JOB, self.run_train_job)

    async def _authorize(
        self, scope: AccessScope, workspace_id: str, project_id: str, permission: Permission
    ) -> None:
        if self._local_mode or self._tenancy is None:
            return
        await self._tenancy.require_project(scope, workspace_id, project_id, permission)

    async def bootstrap(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        entity_id: str,
        count: int = 2,
        extra_prompt: str = "",
    ) -> tuple[Job, Any]:
        if self._visuals is None:
            raise ValidationError("Visual generator is unavailable.")
        return await self._visuals.start_generate(
            scope,
            workspace_id,
            project_id,
            target_kind="entity",
            target_id=entity_id,
            task=VisualTask.PROP_SHEET,
            count=max(1, min(4, count)),
            extra_prompt=extra_prompt or "character turnaround sheet, neutral backdrop",
        )

    async def create_dataset(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        entity_id: str | None,
        scope_kind: LoraScopeKind,
        name: str,
        items: list[dict[str, Any]] | None = None,
    ) -> LoraDataset:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        existing_ds = await self._store.list_datasets(workspace_id, project_id)
        existing_ad = await self._store.list_adapters(workspace_id, project_id)
        used_triggers = {d.trigger_word for d in existing_ds} | {
            a.trigger_word for a in existing_ad
        }
        trigger = make_trigger_word(name, used_triggers)
        ds = LoraDataset(
            workspace_id=workspace_id,
            project_id=project_id,
            id=f"lds_{uuid7()}",
            entity_id=entity_id,
            scope_kind=scope_kind,
            trigger_word=trigger,
            items=tuple(items or ()),
            created_by=scope.actor_user_id,
        )
        await self._store.save_dataset(ds)
        return ds

    async def list_datasets(
        self, scope: AccessScope, workspace_id: str, project_id: str
    ) -> list[LoraDataset]:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        return await self._store.list_datasets(workspace_id, project_id)

    async def update_dataset(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        dataset_id: str,
        *,
        items: list[dict[str, Any]],
    ) -> LoraDataset:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        ds = await self._store.get_dataset(workspace_id, project_id, dataset_id)
        if ds is None:
            raise NotFoundError("Dataset not found.")
        if ds.locked_at is not None:
            raise ConflictError("That dataset is already locked for training.")
        updated = replace(ds, items=tuple(items))
        await self._store.save_dataset(updated)
        return updated

    async def draft_captions(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        dataset_id: str,
        *,
        subject_name: str,
        notes: str = "",
    ) -> LoraDataset:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        ds = await self._store.get_dataset(workspace_id, project_id, dataset_id)
        if ds is None:
            raise NotFoundError("Dataset not found.")
        if ds.locked_at is not None:
            raise ConflictError("That dataset is already locked.")
        if not ds.items:
            raise ValidationError("Add at least one picture to the dataset first.")
        if self._ai is None:
            raise ValidationError("Assistant is unavailable for caption drafting.")
        msgs = lora_training_caption_messages(ds.trigger_word, subject_name, len(ds.items), notes)
        api_key: str | None = None
        base_url: str | None = None
        sink: Any = None
        if self._settings is not None and (
            self._credentials is not None or self._usage is not None
        ):
            _, api_key, base_url, sink = await resolve_provider(
                settings=self._settings,
                credentials=self._credentials,
                usage=self._usage,
                scope=scope,
                estimated_tokens=max(400, len(ds.items) * 80),
                idempotency_key=f"lora-caption:{ds.id}:{len(ds.items)}",
                role="extract",
            )
        resp = await self._ai.generate_structured(
            messages=msgs,
            response_format=LoraCaptionSheet,
            model=self._model,
            api_key=api_key,
            base_url=base_url,
        )
        if sink is not None and getattr(resp, "usage", None) is not None:
            await sink(
                resp.usage, resp.model, idempotency_key=f"lora-caption:{ds.id}:{len(ds.items)}"
            )
        raw_caps = list(getattr(resp.parsed, "captions", ()) or ())
        new_items: list[dict[str, Any]] = []
        for idx, item in enumerate(ds.items):
            cap = (
                str(raw_caps[idx]).strip()
                if idx < len(raw_caps) and raw_caps[idx].strip()
                else f"{ds.trigger_word}, portrait frame {idx + 1}"
            )
            if ds.trigger_word not in cap:
                cap = f"{ds.trigger_word}, {cap}"
            new_items.append({**item, "caption": cap})
        updated = replace(ds, items=tuple(new_items))
        await self._store.save_dataset(updated)
        return updated

    async def lock_dataset(
        self, scope: AccessScope, workspace_id: str, project_id: str, dataset_id: str
    ) -> LoraDataset:
        """Author Gate 1: validate and lock immutable dataset manifest bundle before training."""
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        ds = await self._store.get_dataset(workspace_id, project_id, dataset_id)
        if ds is None:
            raise NotFoundError("Dataset not found.")
        if ds.locked_at is not None:
            return ds
        if not ds.items:
            raise ValidationError("Add at least one curated picture before locking.")
        for item in ds.items:
            if not str(item.get("caption") or "").strip():
                raise ValidationError("Every curated picture needs a caption before locking.")
        manifest_bytes = json.dumps(
            {
                "dataset_id": ds.id,
                "trigger_word": ds.trigger_word,
                "scope_kind": ds.scope_kind.value,
                "entity_id": ds.entity_id,
                "items": list(ds.items),
                "caption_prompt_version": CAPTION_PROMPT_VERSION,
            },
            sort_keys=True,
        ).encode("utf-8")
        stat = await object_put(
            self._objects,
            manifest_bytes,
            workspace_id=workspace_id,
            project_id=project_id,
            content_type="application/json",
        )
        updated = replace(
            ds,
            bundle_object_key=stat.key,
            bundle_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
            locked_at=utcnow(),
        )
        await self._store.save_dataset(updated)
        return updated

    async def start_train(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        dataset_id: str,
        name: str,
        base_checkpoint: str | None = None,
        steps: int = 800,
        default_strength: float = 0.85,
        idempotency_key: str = "",
    ) -> tuple[Job, LoraAdapter]:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        if idempotency_key and hasattr(self._runner, "find_by_key"):
            existing_job = await self._runner.find_by_key(
                scope, workspace_id, project_id, idempotency_key
            )
            if existing_job is not None:
                existing_adapter_id = str(existing_job.payload.get("adapter_id") or "")
                existing_adapter = await self._store.get_adapter(
                    workspace_id, project_id, existing_adapter_id
                )
                if existing_adapter is not None:
                    return existing_job, existing_adapter
        ds = await self._store.get_dataset(workspace_id, project_id, dataset_id)
        if ds is None:
            raise NotFoundError("Dataset not found.")
        if ds.locked_at is None or not ds.items:
            raise ConflictError(
                "Lock the curated dataset and captions (Gate 1) before starting training."
            )
        style = await self._store.get_visual_style(workspace_id, project_id)
        checkpoint = (base_checkpoint or "").strip() or style.base_checkpoint
        if checkpoint != style.base_checkpoint:
            raise ValidationError(
                f"Base checkpoint '{checkpoint}' does not match project style checkpoint '{style.base_checkpoint}'."
            )
        # Validate GPU route and reserve training quota upfront.
        await self._routing.resolve(workspace_id, reserve_loras=1)
        adapter_id = f"lra_{uuid7()}"
        lora = LoraAdapter(
            workspace_id=workspace_id,
            project_id=project_id,
            id=adapter_id,
            dataset_id=ds.id,
            entity_id=ds.entity_id,
            scope_kind=ds.scope_kind,
            name=name.strip() or f"{ds.trigger_word} model",
            trigger_word=ds.trigger_word,
            theme_id=style.theme_id,
            base_checkpoint=checkpoint,
            status=LoraStatus.TRAINING,
            recipe={"steps": steps, "dataset_id": ds.id, "trigger_word": ds.trigger_word},
            default_strength=default_strength,
            created_by=scope.actor_user_id,
        )
        await self._store.save_adapter(lora)
        job: Job = await self._runner.submit(
            scope,
            workspace_id,
            project_id,
            JobSubmission(
                kind=LORA_TRAIN_JOB,
                payload={
                    "adapter_id": adapter_id,
                    "dataset_id": ds.id,
                    "trigger_word": ds.trigger_word,
                    "base_checkpoint": checkpoint,
                    "steps": steps,
                },
                idempotency_key=idempotency_key,
            ),
        )
        return job, lora

    async def run_train_job(self, ctx: JobContext) -> dict[str, Any]:
        scope = ctx.scope
        ws = scope.workspace_id or ""
        prj = scope.project_id or ""
        p = ctx.job.payload
        adapter_id = str(p["adapter_id"])
        adapter = await self._store.get_adapter(ws, prj, adapter_id)
        if adapter is None:
            raise NotFoundError("LoRA adapter not found.")

        try:
            endpoint = await self._routing.resolve(ws)
            await ctx.step("Submitting LoRA training job", 15)
            res = await self._adapter.submit_train(
                endpoint,
                {
                    "workspace_id": ws,
                    "trigger_word": adapter.trigger_word,
                    "base_checkpoint": adapter.base_checkpoint,
                    "steps": int(p.get("steps") or 800),
                },
            )
            outputs = list(res.get("outputs") or [])
            gpu_job_id = str(res.get("job_id") or "")
            if (
                not outputs
                and gpu_job_id
                and str(res.get("status") or "") in ("queued", "running")
                and hasattr(self._adapter, "job_status")
            ):
                for _ in range(3600):
                    if hasattr(ctx, "is_cancelled") and await ctx.is_cancelled():
                        if hasattr(self._adapter, "cancel"):
                            await self._adapter.cancel(endpoint, gpu_job_id)
                        raise CapabilityUnavailableError("LoRA training was cancelled.")
                    status = await self._adapter.job_status(endpoint, gpu_job_id)
                    if status.status == "succeeded":
                        outputs = list(status.outputs)
                        break
                    if status.status in ("failed", "cancelled"):
                        raise CapabilityUnavailableError(
                            status.error or "LoRA training did not complete."
                        )
                    await asyncio.sleep(0.25)
            if not outputs:
                raise ValidationError("Training returned no model weights.")
            out = outputs[0]
            weights_bytes = _decode_bytes(
                out.get("weights_b64") if "weights_b64" in out else out.get("weights_bytes")
            )
            if not weights_bytes:
                raise ValidationError("Training returned empty or invalid model weights.")
            w_stat = await object_put(
                self._objects,
                weights_bytes,
                workspace_id=ws,
                project_id=prj,
                content_type="application/octet-stream",
            )

            grid_key: str | None = None
            grid_bytes = _decode_bytes(
                out.get("validation_grid_b64")
                if "validation_grid_b64" in out
                else out.get("validation_grid_bytes")
            )
            if grid_bytes:
                clean_grid = await asyncio.to_thread(strip_metadata, grid_bytes, "image/png")
                if self._processor is not None:
                    await self._processor.process(clean_grid)
                g_stat = await object_put(
                    self._objects,
                    clean_grid,
                    workspace_id=ws,
                    project_id=prj,
                    content_type="image/png",
                )
                grid_key = g_stat.key
        except BaseException as error:
            if not isinstance(error, (KeyboardInterrupt, SystemExit)):
                try:
                    await asyncio.shield(
                        self._store.save_adapter(replace(adapter, status=LoraStatus.FAILED))
                    )
                except Exception as cleanup_error:  # noqa: BLE001 - preserve original error
                    log_event(
                        logger,
                        "lora.status_save_failed",
                        level=logging.WARNING,
                        exc_info=True,
                        error_type=type(cleanup_error).__name__,
                    )
            raise

        updated = replace(
            adapter,
            status=LoraStatus.AWAITING_REVIEW,
            weights_object_key=w_stat.key,
            weights_sha256=hashlib.sha256(weights_bytes).hexdigest(),
            weights_bytes=len(weights_bytes),
            validation_grid_key=grid_key,
        )
        await self._store.save_adapter(updated)
        await ctx.step("Validation grid ready for review", 100)
        return {"adapter_id": adapter_id, "status": LoraStatus.AWAITING_REVIEW.value}

    async def list_adapters(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        entity_id: str | None = None,
    ) -> list[LoraAdapter]:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        return await self._store.list_adapters(workspace_id, project_id, entity_id=entity_id)

    async def get_validation_grid(
        self, scope: AccessScope, workspace_id: str, project_id: str, adapter_id: str
    ) -> bytes:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        adapter = await self._store.get_adapter(workspace_id, project_id, adapter_id)
        if adapter is None or not adapter.validation_grid_key:
            raise NotFoundError("Validation grid not found.")
        return bytes(
            await object_open(
                self._objects,
                adapter.validation_grid_key,
                workspace_id=workspace_id,
                project_id=project_id,
            )
        )

    async def activate_adapter(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        adapter_id: str,
        *,
        applies_from: int | None = None,
        applies_until: int | None = None,
        branch_id: str | None = None,
        default_strength: float | None = None,
    ) -> LoraAdapter:
        """Author Gate 2: activate a reviewed LoRA for an optional story-time/branch window."""
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        adapter = await self._store.get_adapter(workspace_id, project_id, adapter_id)
        if adapter is None:
            raise NotFoundError("LoRA adapter not found.")
        if adapter.status not in (LoraStatus.AWAITING_REVIEW, LoraStatus.ACTIVE):
            raise ConflictError("Only a trained model waiting for review can be activated.")
        style = await self._store.get_visual_style(workspace_id, project_id)
        if adapter.base_checkpoint != style.base_checkpoint:
            raise ValidationError(
                "This model's base checkpoint does not match the project visual style."
            )
        if applies_from is not None and applies_until is not None and applies_until <= applies_from:
            raise ValidationError("End story time must be after start story time.")
        updated = replace(
            adapter,
            status=LoraStatus.ACTIVE,
            applies_from=applies_from,
            applies_until=applies_until,
            branch_id=branch_id,
            default_strength=default_strength
            if default_strength is not None
            else adapter.default_strength,
            activated_at=utcnow(),
        )
        await self._store.save_adapter(updated)
        return updated

    async def retire_adapter(
        self, scope: AccessScope, workspace_id: str, project_id: str, adapter_id: str
    ) -> LoraAdapter:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        adapter = await self._store.get_adapter(workspace_id, project_id, adapter_id)
        if adapter is None:
            raise NotFoundError("LoRA adapter not found.")
        updated = replace(adapter, status=LoraStatus.RETIRED)
        await self._store.save_adapter(updated)
        return updated


__all__ = [
    "LORA_TRAIN_JOB",
    "LoraCaptionSheet",
    "LoraService",
    "lora_training_caption_messages",
    "make_trigger_word",
]
