"""Parallel read-only subagent audits with an independent falsifier pass (HAR-005, HAR-006)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from typing import Any, Literal

from pydantic import BaseModel, Field

from backend.adapters.system import uuid7
from backend.core.logging import log_event
from backend.domain.agent_harness import (
    AgentRunEvent,
    AgentRunMode,
    AgentRunRecord,
    AgentRunStatus,
)
from backend.domain.comments import (
    CommentAuthorKind,
    CommentStatus,
    CommentTargetKind,
    InlineComment,
)
from backend.domain.errors import ValidationError
from backend.domain.identity import AccessScope, utcnow
from backend.domain.jobs import Job
from backend.domain.patches import make_anchor
from backend.domain.prompts import prompt_version
from backend.domain.subagent_bundles import (
    DEFAULT_DIMENSIONS,
    DEFAULT_MAX_BUNDLE_TOKENS,
    DIMENSION_LABELS,
    ReviewBundlePlan,
    ReviewDimension,
    ReviewUnit,
    build_review_bundles,
)
from backend.domain.tenancy import Permission
from backend.services.job_runner import JobContext, JobSubmission
from backend.services.provider_route import resolve_provider
from backend.services.send_preview import ask_before_sending

logger = logging.getLogger(__name__)

DEEP_SUBAGENT_AUDIT_JOB = "deep_subagent_audit"
SUBAGENT_PROMPT_VERSION = prompt_version("subagent-bundle-audit")
FALSIFIER_PROMPT_VERSION = prompt_version("falsify-findings")
MAX_PARALLEL_SUBAGENTS = 3


class CandidateFinding(BaseModel):
    scene_id: str
    quote: str = ""
    claim: str
    severity: Literal["note", "warn", "high"] = "warn"
    evidence: str = ""


class CandidateFindingSheet(BaseModel):
    findings: list[CandidateFinding] = Field(default_factory=list)


class FalsifierVerdict(BaseModel):
    finding_index: int
    refuted: bool
    reason: str


class FalsifierVerdictSheet(BaseModel):
    verdicts: list[FalsifierVerdict] = Field(default_factory=list)


def subagent_bundle_messages(
    dimension: str, scenes_text: str, canon_text: str
) -> list[dict[str, str]]:
    return [
        {
            "role": "system",
            "content": (
                f"You are a focused read-only story auditor checking only: {dimension}. "
                "Report only concrete issues anchored with an exact quote from the scene text "
                "and specific evidence from the story bible. Return an empty findings list if clean."
            ),
        },
        {
            "role": "user",
            "content": f"Story bible evidence:\n{canon_text}\n\nScenes:\n{scenes_text}",
        },
    ]


def falsify_findings_messages(
    candidates_text: str, canon_text: str, scenes_text: str
) -> list[dict[str, str]]:
    return [
        {
            "role": "system",
            "content": (
                "You are an independent skeptic reviewing candidate story-audit findings. "
                "Try to disprove each finding using the cited story bible and scene text. "
                "Mark refuted=true when a finding is unsupported, speculative, or contradicts the text."
            ),
        },
        {
            "role": "user",
            "content": (
                f"Story bible evidence:\n{canon_text}\n\n"
                f"Scenes:\n{scenes_text}\n\n"
                f"Candidate findings:\n{candidates_text}"
            ),
        },
    ]


class SubagentAuditService:
    def __init__(
        self,
        *,
        bundler: Any,
        ai: Any,
        runner: Any,
        reader: Any = None,
        run_store: Any = None,
        comment_store: Any = None,
        settings: Any = None,
        credentials: Any = None,
        usage: Any = None,
        previews: Any = None,
        tenancy: Any = None,
        local_mode: bool = False,
        model: str | None = None,
    ) -> None:
        self._bundler = bundler
        self._ai = ai
        self._runner = runner
        self._reader = reader
        self._run_store = run_store
        self._comment_store = comment_store
        self._settings = settings
        self._credentials = credentials
        self._usage = usage
        self._previews = previews
        self._tenancy = tenancy
        self._local_mode = local_mode
        self._model = model

    def register_jobs(self) -> None:
        self._runner.register(DEEP_SUBAGENT_AUDIT_JOB, self.run_job, keeps_partial=True)

    async def _authorize(
        self, scope: AccessScope, workspace_id: str, project_id: str, permission: Permission
    ) -> None:
        if self._local_mode or self._tenancy is None:
            return
        await self._tenancy.require_project(scope, workspace_id, project_id, permission)

    async def preview(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        scene_ids: Sequence[str] | None = None,
        dimensions: Sequence[ReviewDimension] | None = None,
        max_bundle_tokens: int = DEFAULT_MAX_BUNDLE_TOKENS,
    ) -> ReviewBundlePlan:
        return await self._bundler.preview(
            scope,
            workspace_id,
            project_id,
            scene_ids=scene_ids,
            dimensions=dimensions,
            max_bundle_tokens=max_bundle_tokens,
        )

    async def start(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        scene_ids: Sequence[str] | None = None,
        dimensions: Sequence[ReviewDimension] | None = None,
        max_bundle_tokens: int = DEFAULT_MAX_BUNDLE_TOKENS,
        post_inline_comments: bool = True,
        idempotency_key: str = "",
        confirmed_tokens: int | None = None,
    ) -> tuple[Job, ReviewBundlePlan]:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        dims = tuple(dimensions or DEFAULT_DIMENSIONS)
        plan: ReviewBundlePlan = await self._bundler.preview(
            scope,
            workspace_id,
            project_id,
            scene_ids=scene_ids,
            dimensions=dims,
            max_bundle_tokens=max_bundle_tokens,
        )
        if not plan.units:
            raise ValidationError("There are no scenes to audit yet.")

        if self._previews is not None:
            from backend.domain.context_parts import MediaLimits

            preview = await self._previews.preview(
                scope,
                workspace_id,
                words=len(plan.scenes_covered) * 200,
                estimated_tokens=plan.total_estimated_tokens,
                media=[],
                limits=MediaLimits(),
            )
            ask_before_sending(
                preview,
                estimated_tokens=plan.total_estimated_tokens,
                confirmed_tokens=confirmed_tokens,
                threshold=None,
                doing="Running a deep subagent audit",
            )

        job: Job = await self._runner.submit(
            scope,
            workspace_id,
            project_id,
            JobSubmission(
                kind=DEEP_SUBAGENT_AUDIT_JOB,
                payload={
                    "scene_ids": list(scene_ids) if scene_ids else None,
                    "dimensions": [d.value for d in dims],
                    "max_bundle_tokens": max_bundle_tokens,
                    "post_inline_comments": post_inline_comments,
                },
                idempotency_key=idempotency_key,
            ),
        )
        return job, plan

    async def _canon_summary(self, workspace_id: str, project_id: str) -> str:
        if self._reader is None:
            return "(no story bible reader wired)"
        entities = await self._reader.list_entities(
            workspace_id=workspace_id, project_id=project_id, limit=80
        )
        lines = [f"- {e.id}: {e.name} ({e.type})" for e in entities]
        return "\n".join(lines) or "(no entries yet)"

    async def run_job(self, ctx: JobContext) -> dict[str, Any]:
        scope = ctx.scope
        ws = scope.workspace_id or ""
        prj = scope.project_id or ""
        payload = ctx.job.payload
        scene_ids = payload.get("scene_ids")
        raw_dims = payload.get("dimensions") or [d.value for d in DEFAULT_DIMENSIONS]
        dims = [ReviewDimension(d) for d in raw_dims]
        max_tokens = int(payload.get("max_bundle_tokens") or DEFAULT_MAX_BUNDLE_TOKENS)
        post_comments = bool(payload.get("post_inline_comments", True))

        scenes, prose_by_scene = await self._bundler.gather_scenes(
            scope, ws, prj, scene_ids=scene_ids
        )
        plan = build_review_bundles(scenes, dimensions=dims, max_bundle_tokens=max_tokens)
        canon_text = await self._canon_summary(ws, prj)
        by_scene_id = {s.scene_id: s for s in scenes}

        run_id = f"run_{uuid7()}"
        seq = 0
        run_record: AgentRunRecord | None = None
        if self._run_store is not None:
            run_record = AgentRunRecord(
                workspace_id=ws,
                project_id=prj,
                id=run_id,
                mode=AgentRunMode.SUBAGENT_AUDIT,
                status=AgentRunStatus.RUNNING,
                target_kind="audit",
                target_id=ctx.job.id,
                job_id=ctx.job.id,
                actor_user_id=scope.actor_user_id,
            )
            await self._run_store.save_run(run_record)

        async def emit(kind: str, name: str, outcome: str, label: str, tokens: int = 0) -> None:
            nonlocal seq
            if self._run_store is None:
                return
            seq += 1
            await self._run_store.append_event(
                AgentRunEvent(
                    workspace_id=ws,
                    project_id=prj,
                    run_id=run_id,
                    seq=seq,
                    kind=kind,
                    name=name,
                    outcome=outcome,
                    label=label,
                    tokens_delta=tokens,
                )
            )

        api_key: str | None = None
        base_url: str | None = None
        sink: Any = None
        total_prompt = 0
        total_completion = 0
        usage_lock = asyncio.Lock()

        async def record_usage(resp: Any, key: str) -> int:
            nonlocal total_prompt, total_completion
            usage = getattr(resp, "usage", None)
            if usage is None:
                return 0
            pt = int(getattr(usage, "prompt_tokens", 0) or 0)
            ct = int(getattr(usage, "completion_tokens", 0) or 0)
            cached = int(getattr(usage, "cached_prompt_tokens", 0) or 0)
            cost = getattr(usage, "cost_usd", None)
            async with usage_lock:
                total_prompt += pt
                total_completion += ct
            if sink is not None and (pt + ct) > 0:
                await sink(
                    usage, getattr(resp, "model", None) or self._model or "", idempotency_key=key
                )
            if hasattr(ctx, "used") and (pt + ct) > 0:
                await ctx.used(pt, ct, cached, cost)
            return pt + ct

        try:
            if self._credentials is not None or self._usage is not None:
                _, api_key, base_url, sink = await resolve_provider(
                    settings=self._settings,
                    credentials=self._credentials,
                    usage=self._usage,
                    scope=scope,
                    estimated_tokens=max(500, plan.total_estimated_tokens),
                    idempotency_key=f"{run_id}:start",
                    role="check",
                )

            await ctx.step("Running parallel dimension checks", 15)
            sem = asyncio.Semaphore(MAX_PARALLEL_SUBAGENTS)

            async def run_unit(unit_idx: int, unit: ReviewUnit) -> list[dict[str, Any]]:
                async with sem:
                    scenes_text = "\n\n".join(
                        f"### Scene {sid} ({by_scene_id[sid].title})\n"
                        f"{by_scene_id[sid].prose_excerpt if unit.truncated_fallback else (prose_by_scene.get(sid) or by_scene_id[sid].prose_excerpt)}"
                        for sid in unit.scene_ids
                        if sid in by_scene_id
                    )
                    label = DIMENSION_LABELS.get(unit.dimension, unit.dimension.value)
                    messages = subagent_bundle_messages(label, scenes_text, canon_text)
                    resp = await self._ai.generate_structured(
                        messages=messages,
                        response_format=CandidateFindingSheet,
                        model=self._model,
                        api_key=api_key,
                        base_url=base_url,
                    )
                    sheet: CandidateFindingSheet = resp.parsed
                    tokens = await record_usage(resp, f"{run_id}:u{unit_idx}")
                    await emit(
                        "subagent",
                        unit.dimension.value,
                        "ok",
                        f"Checked {label.lower()} ({len(sheet.findings)} candidate"
                        f"{'' if len(sheet.findings) == 1 else 's'})",
                        tokens=tokens,
                    )
                    return [
                        {
                            "dimension": unit.dimension.value,
                            "scene_id": f.scene_id,
                            "quote": f.quote,
                            "claim": f.claim,
                            "severity": f.severity,
                            "evidence": f.evidence,
                        }
                        for f in sheet.findings
                    ]

            async with ctx.holding():
                gathered = await asyncio.gather(
                    *(run_unit(idx, u) for idx, u in enumerate(plan.units))
                )

            candidates: list[dict[str, Any]] = [item for batch in gathered for item in batch]
            ctx.partial = {
                "agent_run_id": run_id,
                "candidates_total": len(candidates),
                "refuted_count": 0,
                "surviving_count": len(candidates),
            }

            surviving: list[dict[str, Any]] = []
            filtered: list[dict[str, Any]] = []

            if candidates:
                await ctx.step("Double-checking candidate notes", 65)
                cand_lines = "\n".join(
                    f"[{idx}] ({c['dimension']}) scene={c['scene_id']} quote={c['quote']!r} "
                    f"claim={c['claim']} evidence={c['evidence']}"
                    for idx, c in enumerate(candidates)
                )
                cited_ids = {str(c.get("scene_id") or "") for c in candidates}
                relevant_scenes = [s for s in scenes if s.scene_id in cited_ids] or list(scenes)
                max_chars = max(12_000, max_tokens * 3)
                full_blocks = [
                    f"### Scene {s.scene_id} ({s.title})\n{prose_by_scene.get(s.scene_id) or s.prose_excerpt}"
                    for s in relevant_scenes
                ]
                all_scenes_text = "\n\n".join(full_blocks)
                if len(all_scenes_text) > max_chars:
                    excerpt_blocks = [
                        f"### Scene {s.scene_id} ({s.title})\n{s.prose_excerpt}"
                        for s in relevant_scenes
                    ]
                    all_scenes_text = "\n\n".join(excerpt_blocks)[:max_chars]
                verdict_messages = falsify_findings_messages(
                    cand_lines, canon_text, all_scenes_text
                )
                async with ctx.holding():
                    verdict_resp = await self._ai.generate_structured(
                        messages=verdict_messages,
                        response_format=FalsifierVerdictSheet,
                        model=self._model,
                        api_key=api_key,
                        base_url=base_url,
                    )
                verdict_tokens = await record_usage(verdict_resp, f"{run_id}:falsifier")
                verdict_map = {v.finding_index: v for v in verdict_resp.parsed.verdicts}
                for idx, cand in enumerate(candidates):
                    verdict = verdict_map.get(idx)
                    if verdict is not None and verdict.refuted:
                        filtered.append({**cand, "falsifier_reason": verdict.reason})
                    else:
                        surviving.append(
                            {
                                **cand,
                                "falsifier_reason": verdict.reason if verdict is not None else "",
                            }
                        )
                await emit(
                    "falsifier",
                    "falsify_findings",
                    "ok",
                    f"Filtered {len(filtered)} of {len(candidates)} candidate note"
                    f"{'' if len(candidates) == 1 else 's'}",
                    tokens=verdict_tokens,
                )
            else:
                await emit(
                    "falsifier", "falsify_findings", "ok", "No candidate notes to double-check"
                )

            posted = 0
            if post_comments and self._comment_store is not None and surviving:
                await ctx.step("Posting notes to scenes", 88)
                for idx, item in enumerate(surviving):
                    sid = item["scene_id"]
                    text = prose_by_scene.get(sid, "")
                    quote = item.get("quote") or ""
                    if text and quote and quote in text:
                        pos = text.index(quote)
                        anchor = make_anchor(text, f"audit:{ctx.job.id}", pos, pos + len(quote))
                    elif quote:
                        anchor = make_anchor(quote, f"audit:{ctx.job.id}", 0, len(quote))
                    else:
                        anchor = make_anchor(
                            text[:120], f"audit:{ctx.job.id}", 0, min(120, len(text))
                        )
                    body = f"[{item['dimension']}] {item['claim']}"
                    if item.get("evidence"):
                        body += f"\nEvidence: {item['evidence']}"
                    await self._comment_store.save_comment(
                        InlineComment(
                            workspace_id=ws,
                            project_id=prj,
                            id=f"cmt_{uuid7()}",
                            target_kind=CommentTargetKind.SCENE,
                            target_id=sid,
                            anchor=anchor,
                            body=body,
                            author_kind=CommentAuthorKind.CHECK,
                            status=CommentStatus.OPEN,
                            source_finding_id=f"audit:{ctx.job.id}:{idx}",
                        )
                    )
                    posted += 1

            summary_text = (
                f"Checked {len(plan.units)} bundle{'' if len(plan.units) == 1 else 's'}: "
                f"{len(surviving)} note{'' if len(surviving) == 1 else 's'} kept, "
                f"{len(filtered)} filtered out."
            )
            if self._run_store is not None and run_record is not None:
                await self._run_store.save_run(
                    AgentRunRecord(
                        workspace_id=run_record.workspace_id,
                        project_id=run_record.project_id,
                        id=run_record.id,
                        mode=run_record.mode,
                        status=AgentRunStatus.SUCCEEDED,
                        target_kind=run_record.target_kind,
                        target_id=run_record.target_id,
                        job_id=run_record.job_id,
                        actor_user_id=run_record.actor_user_id,
                        rounds_used=len(plan.units) + (1 if candidates else 0),
                        tool_calls_used=len(plan.units),
                        prompt_tokens=total_prompt,
                        completion_tokens=total_completion,
                        summary=summary_text,
                        created_at=run_record.created_at,
                        finished_at=utcnow(),
                    )
                )

            result = {
                "agent_run_id": run_id,
                "prompt_versions": {
                    "audit": SUBAGENT_PROMPT_VERSION,
                    "falsifier": FALSIFIER_PROMPT_VERSION,
                },
                "bundle_count": len(plan.units),
                "candidates_total": len(candidates),
                "refuted_count": len(filtered),
                "surviving_count": len(surviving),
                "posted_comments": posted,
                "surviving": surviving,
                "filtered": filtered,
                "summary": summary_text,
            }
            ctx.partial = result
            await ctx.step("Finished deep subagent audit", 100)
            return result
        except BaseException as error:
            if isinstance(error, (KeyboardInterrupt, SystemExit)):
                raise
            from backend.domain.jobs import JobCancelled

            cancelled = isinstance(error, (JobCancelled, asyncio.CancelledError))
            if self._run_store is not None and run_record is not None:
                try:
                    await asyncio.shield(
                        emit(
                            "status",
                            "cancel" if cancelled else "error",
                            "stopped" if cancelled else "error",
                            "Stopped at your request."
                            if cancelled
                            else "The deep audit stopped because something went wrong.",
                        )
                    )
                    await asyncio.shield(
                        self._run_store.save_run(
                            AgentRunRecord(
                                workspace_id=run_record.workspace_id,
                                project_id=run_record.project_id,
                                id=run_record.id,
                                mode=run_record.mode,
                                status=(
                                    AgentRunStatus.CANCELLED if cancelled else AgentRunStatus.FAILED
                                ),
                                target_kind=run_record.target_kind,
                                target_id=run_record.target_id,
                                job_id=run_record.job_id,
                                actor_user_id=run_record.actor_user_id,
                                prompt_tokens=total_prompt,
                                completion_tokens=total_completion,
                                error_code=None if cancelled else type(error).__name__,
                                summary=(
                                    "Stopped at your request."
                                    if cancelled
                                    else "The deep audit stopped because something went wrong."
                                ),
                                created_at=run_record.created_at,
                                finished_at=utcnow(),
                            )
                        )
                    )
                except Exception as cleanup_error:  # noqa: BLE001 - preserve original error
                    log_event(
                        logger,
                        "subagent_audit.status_save_failed",
                        level=logging.WARNING,
                        exc_info=True,
                        error_type=type(cleanup_error).__name__,
                    )
            raise


__all__ = [
    "DEEP_SUBAGENT_AUDIT_JOB",
    "CandidateFinding",
    "CandidateFindingSheet",
    "FalsifierVerdict",
    "FalsifierVerdictSheet",
    "SubagentAuditService",
    "falsify_findings_messages",
    "subagent_bundle_messages",
]
