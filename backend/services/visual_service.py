"""Canon-grounded image generation, mandatory PNG metadata stripping, and visual drafts (ADR-028)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
from dataclasses import replace
from typing import Any

from pydantic import BaseModel, Field

from backend.adapters.system import uuid7
from backend.core.crypto import decrypt_object_bytes, generate_dek
from backend.domain.errors import (
    CapabilityUnavailableError,
    ConflictError,
    NotFoundError,
    ValidationError,
)
from backend.domain.identity import AccessScope
from backend.domain.image_metadata import strip_metadata
from backend.domain.jobs import Job
from backend.domain.prompts import prompt_version
from backend.domain.tenancy import Permission
from backend.domain.visuals import (
    DEFAULT_CHECKPOINTS,
    ThemeId,
    VisualContextManifest,
    VisualDraft,
    VisualDraftStatus,
    VisualStyle,
    VisualTask,
)
from backend.ports import ImageInput
from backend.services.gpu_jobs import check_gpu_retry, gpu_outputs
from backend.services.job_runner import JobContext, JobSubmission
from backend.services.media_observations import CannotSeePictures
from backend.services.provider_route import resolve_provider
from backend.services.visual_context import compile_visual_context

logger = logging.getLogger(__name__)

VISUAL_GENERATE_JOB = "visual_generate"
VISUAL_CHECK_PROMPT_VERSION = prompt_version("visual-continuity-check")


def _decode_bytes(raw: Any) -> bytes:
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw)
    if isinstance(raw, str) and raw:
        try:
            return base64.b64decode(raw, validate=True)
        except ValueError:
            return b""
    return b""


class VisualCheckFinding(BaseModel):
    claim: str
    severity: str = "warn"
    evidence: str = ""
    region: list[float] | None = None


class VisualCheckSheet(BaseModel):
    findings: list[VisualCheckFinding] = Field(default_factory=list)


def visual_continuity_check_messages(facts_text: str, prompt_text: str) -> list[dict[str, str]]:
    """Prompt inspecting an image draft against story facts for visual contradictions."""
    return [
        {
            "role": "system",
            "content": (
                "You check a draft illustration (picture 1) against the story's established "
                "visual facts. Return only concrete visual contradictions visible in the picture. "
                "For each finding include claim, severity (warn or info), brief evidence from "
                "what you see, and optional normalized region [x, y, width, height] between 0 and 1. "
                "If nothing contradicts the facts, return an empty findings list."
            ),
        },
        {
            "role": "user",
            "content": (
                f"Intended prompt:\n{prompt_text}\n\n"
                f"Story facts to respect:\n{facts_text or 'None listed.'}\n\n"
                "Inspect picture 1 and list any visual contradictions."
            ),
        },
    ]


def _manifest_dict(m: VisualContextManifest) -> dict[str, Any]:
    return {
        "target_kind": m.target_kind,
        "target_id": m.target_id,
        "branch_id": m.branch_id,
        "story_time": m.story_time,
        "theme_id": m.theme_id,
        "base_checkpoint": m.base_checkpoint,
        "prompt": m.prompt,
        "negative_prompt": m.negative_prompt,
        "facts_used": list(m.facts_used),
        "secrets_excluded": m.secrets_excluded,
        "secrets_included": m.secrets_included,
        "reference_asset_ids": list(m.reference_asset_ids),
        "loras_used": list(m.loras_used),
        "composition_slots": list(m.composition_slots),
    }


class VisualService:
    def __init__(
        self,
        *,
        store: Any,
        routing: Any,
        adapter: Any,
        objects: Any,
        image_processor: Any = None,
        media_service: Any = None,
        reader: Any = None,
        journal: Any = None,
        runner: Any = None,
        tenancy: Any = None,
        local_mode: bool = False,
        ai: Any = None,
        settings: Any = None,
        credentials: Any = None,
        usage: Any = None,
    ) -> None:
        self._store = store
        self._routing = routing
        self._adapter = adapter
        self._objects = objects
        self._processor = image_processor
        self._media = media_service
        self._reader = reader
        self._journal = journal
        self._runner = runner
        self._tenancy = tenancy
        self._local_mode = local_mode
        self._ai = ai
        self._settings = settings
        self._credentials = credentials
        self._usage = usage

    def register_jobs(self) -> None:
        if self._runner is not None:
            self._runner.register(VISUAL_GENERATE_JOB, self.run_generate_job)

    async def _authorize(
        self, scope: AccessScope, workspace_id: str, project_id: str, permission: Permission
    ) -> None:
        if self._local_mode or self._tenancy is None:
            return
        await self._tenancy.require_project(scope, workspace_id, project_id, permission)

    async def _branch_id(self, workspace_id: str, project_id: str) -> str | None:
        if self._journal is None:
            return None
        branch = await self._journal.working_branch(
            workspace_id=workspace_id, project_id=project_id
        )
        return None if branch.is_root else str(branch.id)

    async def get_style(
        self, scope: AccessScope, workspace_id: str, project_id: str
    ) -> VisualStyle:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        return await self._store.get_visual_style(workspace_id, project_id)  # type: ignore[no-any-return]

    async def set_style(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        theme_id: ThemeId,
        base_checkpoint: str | None = None,
        seed_policy: str = "random",
        negative_guidance: str = "",
        style_lora_id: str | None = None,
    ) -> VisualStyle:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        checkpoint = (base_checkpoint or "").strip() or DEFAULT_CHECKPOINTS[theme_id]
        style = VisualStyle(
            workspace_id=workspace_id,
            project_id=project_id,
            theme_id=theme_id,
            base_checkpoint=checkpoint,
            seed_policy=seed_policy.strip() or "random",
            negative_guidance=negative_guidance.strip()[:1000],
            style_lora_id=style_lora_id,
        )
        return await self._store.save_visual_style(style)  # type: ignore[no-any-return]

    async def preview_context(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        target_kind: str,
        target_id: str,
        task: VisualTask = VisualTask.PORTRAIT,
        story_time: int | None = None,
        include_secrets: bool = False,
        extra_prompt: str = "",
    ) -> VisualContextManifest:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        style = await self._store.get_visual_style(workspace_id, project_id)
        branch_id = await self._branch_id(workspace_id, project_id)
        adapters = await self._store.list_adapters(workspace_id, project_id)

        entities: list[Any] = []
        facts: list[Any] = []
        scene_title = ""
        scene_summary = ""
        ref_assets: list[str] = []

        if self._reader is not None:
            if target_kind == "entity":
                ent = await self._reader.get_entity(
                    workspace_id=workspace_id, project_id=project_id, entity_id=target_id
                )
                if ent is None:
                    raise NotFoundError("Entry not found.")
                entities.append(ent)
                facts = list(
                    await self._reader.list_facts(
                        workspace_id=workspace_id,
                        project_id=project_id,
                        subject_id=target_id,
                    )
                )
                links = await self._reader.list_links(
                    workspace_id=workspace_id,
                    project_id=project_id,
                    target_record_id=target_id,
                )
                ref_assets = [str(lk.asset_id) for lk in links]
            else:
                item = await self._reader.get_plan_item(
                    workspace_id=workspace_id, project_id=project_id, plan_id=target_id
                )
                if item is None:
                    raise NotFoundError("Scene not found.")
                scene_title = str(item.title)
                scene_summary = str(item.summary or "")
                for ref in item.refs or ():
                    ent = await self._reader.get_entity(
                        workspace_id=workspace_id, project_id=project_id, entity_id=ref.entity_id
                    )
                    if ent is not None:
                        entities.append(ent)
                        ent_facts = await self._reader.list_facts(
                            workspace_id=workspace_id,
                            project_id=project_id,
                            subject_id=ent.id,
                        )
                        facts.extend(ent_facts)
                links = await self._reader.list_links(
                    workspace_id=workspace_id,
                    project_id=project_id,
                    target_record_id=target_id,
                )
                ref_assets = [str(lk.asset_id) for lk in links]

        return compile_visual_context(
            target_kind=target_kind,
            target_id=target_id,
            style=style,
            branch_id=branch_id,
            story_time=story_time,
            include_secrets=include_secrets,
            entities=entities,
            facts=facts,
            scene_title=scene_title,
            scene_summary=scene_summary,
            reference_asset_ids=ref_assets,
            adapters=adapters,
            extra_prompt=extra_prompt,
            task=task.value,
        )

    async def start_generate(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        target_kind: str,
        target_id: str,
        task: VisualTask = VisualTask.PORTRAIT,
        count: int = 1,
        story_time: int | None = None,
        include_secrets: bool = False,
        extra_prompt: str = "",
        seed: int | None = None,
        inpaint_region: tuple[float, float, float, float] | None = None,
        source_draft_id: str | None = None,
        idempotency_key: str = "",
    ) -> tuple[Job, VisualContextManifest]:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        if count < 1 or count > 4:
            raise ValidationError("Choose between 1 and 4 picture drafts at a time.")
        manifest = await self.preview_context(
            scope,
            workspace_id,
            project_id,
            target_kind=target_kind,
            target_id=target_id,
            task=task,
            story_time=story_time,
            include_secrets=include_secrets,
            extra_prompt=extra_prompt,
        )
        payload = {
            "branch_id": manifest.branch_id,
            "target_kind": target_kind,
            "target_id": target_id,
            "task": task.value,
            "count": count,
            "story_time": story_time,
            "include_secrets": include_secrets,
            "extra_prompt": extra_prompt,
            "seed": seed,
            "inpaint_region": list(inpaint_region) if inpaint_region else None,
            "source_draft_id": source_draft_id,
            "manifest": _manifest_dict(manifest),
        }

        if idempotency_key and hasattr(self._runner, "find_by_key"):
            existing_job = await self._runner.find_by_key(
                scope, workspace_id, project_id, idempotency_key
            )
            if existing_job is not None:
                check_gpu_retry(existing_job, VISUAL_GENERATE_JOB, payload)
                return existing_job, manifest
        # Validate GPU availability and quota upfront before queueing background job.
        await self._routing.resolve(workspace_id, reserve_images=count)
        job: Job = await self._runner.submit(
            scope,
            workspace_id,
            project_id,
            JobSubmission(
                kind=VISUAL_GENERATE_JOB, payload=payload, idempotency_key=idempotency_key
            ),
        )
        if idempotency_key:
            check_gpu_retry(job, VISUAL_GENERATE_JOB, payload)
        return job, manifest

    async def run_generate_job(self, ctx: JobContext) -> dict[str, Any]:
        scope = ctx.scope
        ws = scope.workspace_id or ""
        prj = scope.project_id or ""
        p = ctx.job.payload
        manifest_data = dict(p.get("manifest") or {})
        task = VisualTask(str(p.get("task") or "portrait"))
        theme_id = ThemeId(str(manifest_data.get("theme_id") or ThemeId.REALISM.value))
        count = max(1, min(4, int(p.get("count") or 1)))

        endpoint = await self._routing.resolve(ws)
        await ctx.step("Sending picture request to GPU server", 20)
        # Only this job can read the encrypted PNGs in the GPU polling response.
        output_key = generate_dek()
        gpu_req: dict[str, Any] = {
            "project_id": prj,
            "output_key_b64": base64.b64encode(output_key).decode("ascii"),
            "workspace_id": ws,
            "theme_id": theme_id.value,
            "task": task.value,
            "prompt": str(manifest_data.get("prompt") or ""),
            "negative_prompt": str(manifest_data.get("negative_prompt") or ""),
            "count": count,
            "loras": list(manifest_data.get("loras_used") or []),
            "composition_slots": list(manifest_data.get("composition_slots") or []),
            "inpaint_region": p.get("inpaint_region"),
        }
        if p.get("seed") is not None:
            gpu_req["seed"] = int(p["seed"])
        res = await self._adapter.submit_generate(endpoint, gpu_req)
        outputs = await gpu_outputs(
            ctx, self._adapter, endpoint, res, timeout=300, stage="Generating pictures", progress=30
        )
        if not outputs:
            raise CapabilityUnavailableError("The GPU server returned no pictures.")
        await ctx.step("Stripping hidden metadata and preparing previews", 70)

        draft_ids: list[str] = []
        for index, item in enumerate(outputs):
            if "png_nvle1" in item:
                raw_png = decrypt_object_bytes(
                    _decode_bytes(item["png_nvle1"]),
                    dek=output_key,
                    workspace_id=ws,
                    project_id=prj,
                    object_key=f"{res['job_id']}/{index}.png",
                )
            else:
                # In-process adapters may return bytes directly.
                raw_png = _decode_bytes(item.get("png_bytes"))
            if not raw_png:
                raise CapabilityUnavailableError("The GPU server returned no image data.")
            # Mandatory strip of ComfyUI tEXt/iTXt/zTXt chunks + isolated processor validation.
            clean_png = await asyncio.to_thread(strip_metadata, raw_png, "image/png")
            width = int(item.get("width") or 0)
            height = int(item.get("height") or 0)
            preview_key: str | None = None
            thumb_key: str | None = None
            if self._processor is not None:
                processed = await self._processor.process(clean_png)
                width = int(getattr(processed, "width", width) or width)
                height = int(getattr(processed, "height", height) or height)
                for rend in getattr(processed, "renditions", ()) or ():
                    rstat = self._objects.put(
                        rend.data,
                        workspace_id=ws,
                        project_id=prj,
                        content_type="image/webp",
                    )
                    if rend.kind in ("web", "preview"):
                        preview_key = rstat.key
                    elif rend.kind in ("thumbnail", "thumb"):
                        thumb_key = rstat.key

            stat = self._objects.put(
                clean_png, workspace_id=ws, project_id=prj, content_type="image/png"
            )
            draft_id = f"vdr_{uuid7()}"
            draft = VisualDraft(
                workspace_id=ws,
                project_id=prj,
                id=draft_id,
                branch_id=manifest_data.get("branch_id"),
                target_kind=str(p["target_kind"]),
                target_id=str(p["target_id"]),
                task=task,
                theme_id=theme_id,
                status=VisualDraftStatus.READY,
                story_time=p.get("story_time"),
                prompt_text=str(manifest_data.get("prompt") or ""),
                negative_prompt=str(manifest_data.get("negative_prompt") or ""),
                manifest=manifest_data,
                object_key=stat.key,
                preview_key=preview_key,
                thumb_key=thumb_key,
                sha256=hashlib.sha256(clean_png).hexdigest(),
                width=width,
                height=height,
                seed=item.get("seed"),
                job_id=ctx.job.id,
                created_by=scope.actor_user_id,
            )
            await self._store.save_draft(draft)
            draft_ids.append(draft_id)

        await ctx.step("Picture drafts ready", 100)
        return {"draft_ids": draft_ids, "count": len(draft_ids)}

    async def list_drafts(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        target_kind: str | None = None,
        target_id: str | None = None,
    ) -> list[VisualDraft]:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        branch_id = await self._branch_id(workspace_id, project_id)
        drafts = await self._store.list_drafts(
            workspace_id, project_id, target_kind=target_kind, target_id=target_id
        )
        return [draft for draft in drafts if draft.branch_id == branch_id]

    async def _draft_for_branch(
        self, workspace_id: str, project_id: str, draft_id: str
    ) -> VisualDraft:
        draft: VisualDraft | None = await self._store.get_draft(workspace_id, project_id, draft_id)
        if draft is None or draft.branch_id != await self._branch_id(workspace_id, project_id):
            raise NotFoundError("Visual draft not found.")
        return draft

    async def get_draft_image(
        self, scope: AccessScope, workspace_id: str, project_id: str, draft_id: str
    ) -> bytes:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        draft = await self._draft_for_branch(workspace_id, project_id, draft_id)
        if not draft.object_key:
            raise NotFoundError("Visual draft not found.")
        return bytes(
            self._objects.open(draft.object_key, workspace_id=workspace_id, project_id=project_id)
        )

    async def keep_draft(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        draft_id: str,
        *,
        name: str | None = None,
        expected_revision: int | None = None,
    ) -> VisualDraft:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        draft = await self._draft_for_branch(workspace_id, project_id, draft_id)
        if not draft.object_key:
            raise NotFoundError("Visual draft not found.")
        if draft.status is not VisualDraftStatus.READY:
            raise ConflictError("Only a ready draft can be kept.")
        if self._media is None:
            raise ValidationError("Media service is unavailable.")
        raw = bytes(
            self._objects.open(draft.object_key, workspace_id=workspace_id, project_id=project_id)
        )
        head = expected_revision
        if head is None and self._reader is not None and self._journal is not None:
            branch = await self._journal.working_branch(
                workspace_id=workspace_id, project_id=project_id
            )
            head = await self._reader.get_head(
                workspace_id=workspace_id, project_id=project_id, branch_id=branch.id
            )
        if draft.target_kind == "entity":
            _res, _link, version = await self._media.add_picture(
                scope,
                workspace_id,
                project_id,
                entity_id=draft.target_id,
                data=raw,
                name=name or f"Generated {draft.task.value}",
                expected_revision=int(head or 0),
            )
        else:
            _res, _link, version = await self._media.add_scene_picture(
                scope,
                workspace_id,
                project_id,
                scene_id=draft.target_id,
                data=raw,
                name=name or f"Generated {draft.task.value}",
                expected_revision=int(head or 0),
            )
        updated = replace(
            draft,
            status=VisualDraftStatus.KEPT,
            kept_asset_id=version.asset_id,
            kept_version_id=version.id,
        )
        await self._store.save_draft(updated)
        return updated

    async def discard_draft(
        self, scope: AccessScope, workspace_id: str, project_id: str, draft_id: str
    ) -> VisualDraft:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        draft = await self._draft_for_branch(workspace_id, project_id, draft_id)
        updated = replace(draft, status=VisualDraftStatus.DISCARDED)
        await self._store.save_draft(updated)
        return updated

    async def check_draft(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        draft_id: str,
        *,
        model: str | None = None,
    ) -> list[dict[str, Any]]:
        """Check a picture draft against story facts using a vision-capable model."""
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        draft = await self._draft_for_branch(workspace_id, project_id, draft_id)
        if not draft.object_key:
            raise NotFoundError("Visual draft not found.")
        if self._ai is None:
            raise CannotSeePictures(
                "The active assistant model cannot see pictures; switch to a "
                "vision-capable model to check this draft."
            )
        api_key: str | None = None
        base_url: str | None = None
        sink: Any = None
        usage_key = f"visual-check:{uuid7()}"
        if self._settings is not None and (
            self._credentials is not None or self._usage is not None
        ):
            _, api_key, base_url, sink = await resolve_provider(
                settings=self._settings,
                credentials=self._credentials,
                usage=self._usage,
                scope=scope,
                estimated_tokens=1500,
                idempotency_key=usage_key,
                role="vision",
            )
        caps = self._ai.capabilities(base_url=base_url, model=model)
        if not caps.sees_images:
            raise CannotSeePictures(
                "The active assistant model cannot see pictures; switch to a "
                "vision-capable model to check this draft."
            )
        png_bytes = bytes(
            self._objects.open(draft.object_key, workspace_id=workspace_id, project_id=project_id)
        )
        img = ImageInput(
            data=png_bytes,
            content_type="image/png",
            ref="picture 1",
            checksum=draft.sha256 or "",
        )
        facts_list = draft.manifest.get("facts_used") or []
        facts_text = "\n".join(f"- {item}" for item in facts_list)
        resp = await self._ai.generate_structured(
            messages=visual_continuity_check_messages(facts_text, draft.prompt_text),
            response_format=VisualCheckSheet,
            model=model,
            api_key=api_key,
            base_url=base_url,
            images=[img],
        )
        if sink is not None and getattr(resp, "usage", None) is not None:
            await sink(resp.usage, resp.model, idempotency_key=usage_key)
        findings = [f.model_dump() for f in (getattr(resp.parsed, "findings", ()) or ())]
        updated = replace(draft, manifest={**draft.manifest, "check_findings": findings})
        await self._store.save_draft(updated)
        return findings

    async def inpaint_draft(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        draft_id: str,
        *,
        region: tuple[float, float, float, float],
        extra_prompt: str = "",
        seed: int | None = None,
    ) -> tuple[Job, VisualContextManifest]:
        """Queue a targeted inpaint-fix draft over a normalized [x, y, w, h] region."""
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        draft = await self._draft_for_branch(workspace_id, project_id, draft_id)
        x, y, w, h = region
        if not (
            0.0 <= x < 1.0
            and 0.0 <= y < 1.0
            and 0.0 < w <= 1.0
            and 0.0 < h <= 1.0
            and (x + w) <= 1.0001
            and (y + h) <= 1.0001
        ):
            raise ValidationError("Region must lie within the picture (0 to 1).")
        return await self.start_generate(
            scope,
            workspace_id,
            project_id,
            target_kind=draft.target_kind,
            target_id=draft.target_id,
            task=VisualTask.INPAINT,
            count=1,
            story_time=draft.story_time,
            include_secrets=bool(draft.manifest.get("secrets_included")),
            extra_prompt=extra_prompt,
            seed=seed,
            inpaint_region=region,
            source_draft_id=draft.id,
        )


def register_visual_tools(registry: Any, visual_service: VisualService) -> None:
    """Expose ``generate_visual_draft`` inside the shared ``AgentToolRegistry`` (ADR-027/028)."""
    from pydantic import BaseModel, Field

    from backend.domain.agent_harness import ToolCallResult
    from backend.services.agent_tools import AgentTool

    class _GenerateVisualArgs(BaseModel):
        target_kind: str = Field(default="entity", pattern="^(entity|scene)$")
        target_id: str
        task: str = Field(default="portrait")
        extra_prompt: str = ""

    async def _run(ctx: Any, args: BaseModel) -> ToolCallResult:
        parsed = _GenerateVisualArgs.model_validate(args.model_dump())
        try:
            task = VisualTask(parsed.task)
        except ValueError:
            raise ValidationError(f"Unknown visual task '{parsed.task}'.") from None
        job, manifest = await visual_service.start_generate(
            ctx.scope,
            ctx.scope.workspace_id or "",
            ctx.scope.project_id or "",
            target_kind=parsed.target_kind,
            target_id=parsed.target_id,
            task=task,
            count=1,
            extra_prompt=parsed.extra_prompt,
        )
        return ToolCallResult(
            call_id="",
            name="generate_visual_draft",
            ok=True,
            summary=f"Queued a {task.value} picture draft (job {job.id}).",
            data={"job_id": job.id, "secrets_excluded": manifest.secrets_excluded},
        )

    registry.register(
        AgentTool(
            name="generate_visual_draft",
            description="Queue a canon-grounded picture draft for an entry or scene (never modifies canon).",
            arguments=_GenerateVisualArgs,
            run=_run,
            writes=True,
        )
    )


__all__ = [
    "VISUAL_GENERATE_JOB",
    "VisualService",
    "register_visual_tools",
]
