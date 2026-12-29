"""Research, AI generation, and background-job MCP tools (ADR-033, MCP-001)."""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated, Any, Literal

from pydantic import Field

from backend.api.mcp_common import (
    ScopedStoryArgs,
    Tool,
    ToolCall,
    emit_progress,
    require_scope,
    resolve_story,
    working_line,
)
from backend.domain.access_keys import AccessKeyScope
from backend.domain.beta_reader import BetaLens
from backend.domain.check_passes import CheckPass
from backend.domain.errors import CapabilityUnavailableError
from backend.domain.subagent_bundles import ReviewDimension
from backend.domain.tenancy import Permission
from backend.domain.visuals import VisualTask
from backend.domain.world_research import ParallelismMode, ResearchEffort, TravelMode


class _WebSearchArgs(ScopedStoryArgs):
    query: str = Field(min_length=1, max_length=200)
    limit: int = Field(default=5, ge=1, le=8)


class _WebFetchArgs(ScopedStoryArgs):
    url: str = Field(min_length=8, max_length=2000)


class _SaveResearchNoteArgs(ScopedStoryArgs):
    query: str = Field(min_length=1, max_length=200)
    url: str = Field(min_length=8, max_length=2000)
    title: str = Field(min_length=1, max_length=300)
    excerpt: str = Field(min_length=1, max_length=4000)
    provider: str = Field(default="mcp", max_length=60)


class _RunWorldDossierArgs(ScopedStoryArgs):
    anchor_query: str = Field(default="", max_length=200)
    era_genre_brief: str = Field(default="", max_length=500)
    parallelism_mode: ParallelismMode = ParallelismMode.FICTIONAL_PARALLEL
    effort: ResearchEffort = ResearchEffort.QUICK
    drill_down_entity_id: str | None = Field(default=None, max_length=120)
    focus: str = Field(default="", max_length=140)
    travel_mode: TravelMode = "walking"
    confirmed_tokens: int | None = Field(default=None, ge=0, le=10_000_000)


class _SeedWorldDossierArgs(ScopedStoryArgs):
    dossier_id: str = Field(min_length=1, max_length=200)
    include_events: bool = True
    include_distances: bool = True


class _DraftSceneArgs(ScopedStoryArgs):
    scene_id: str = Field(min_length=1, max_length=200)
    mode: Literal["whole", "continue"] = "whole"
    words: int = Field(default=600, ge=100, le=4000)
    variants: int = Field(default=1, ge=1, le=3)
    direction: str = Field(default="", max_length=1000)
    beat_plan: bool = False
    polish_voices: bool = False
    target_beat_ids: list[Annotated[str, Field(min_length=1, max_length=80)]] = Field(
        default_factory=list, max_length=12
    )
    confirmed_tokens: int | None = Field(default=None, ge=0, le=10_000_000)


class _GenerateBeatSheetArgs(ScopedStoryArgs):
    scene_id: str = Field(min_length=1, max_length=200)
    direction: str = Field(default="", max_length=1000)
    confirmed_tokens: int | None = Field(default=None, ge=0, le=10_000_000)


class _PolishVoicesArgs(ScopedStoryArgs):
    scene_id: str = Field(min_length=1, max_length=200)
    confirmed_tokens: int | None = Field(default=None, ge=0, le=10_000_000)


class _AuditionVoiceArgs(ScopedStoryArgs):
    entity_id: str = Field(min_length=1, max_length=200)
    situation: str = Field(min_length=1, max_length=400)
    partner_entity_id: str | None = Field(default=None, max_length=200)
    registers: list[Annotated[str, Field(min_length=1, max_length=40)]] = Field(
        default_factory=list, max_length=6
    )
    confirmed_tokens: int | None = Field(default=None, ge=0, le=10_000_000)


class _DeepAuditArgs(ScopedStoryArgs):
    scene_id: str = Field(min_length=1, max_length=200)
    passes: list[CheckPass] = Field(default_factory=list, max_length=12)
    confirmed_tokens: int | None = Field(default=None, ge=0, le=10_000_000)


class _SubagentAuditArgs(ScopedStoryArgs):
    scene_ids: list[str] = Field(default_factory=list, max_length=40)
    dimensions: list[ReviewDimension] = Field(default_factory=list, max_length=8)
    post_inline_comments: bool = False
    confirmed_tokens: int | None = Field(default=None, ge=0, le=10_000_000)


class _ReadbackExtractArgs(ScopedStoryArgs):
    scene_id: str = Field(min_length=1, max_length=200)
    confirmed_tokens: int | None = Field(default=None, ge=0, le=10_000_000)


class _RunBetaReaderArgs(ScopedStoryArgs):
    scope_kind: Literal["whole", "arc", "beat", "range"] = "whole"
    scope_id: str | None = Field(default=None, max_length=200)
    start_scene: int | None = Field(default=None, ge=1)
    end_scene: int | None = Field(default=None, ge=1)
    lens: BetaLens = BetaLens.GENERAL
    custom_lens: str = Field(default="", max_length=400)
    confirmed_tokens: int | None = Field(default=None, ge=0, le=10_000_000)


class _RunWhatIfAgentArgs(ScopedStoryArgs):
    goal: str = Field(min_length=1, max_length=1000)
    title: str = Field(default="", max_length=200)
    max_rounds: int = Field(default=6, ge=1, le=12)
    confirmed_tokens: int | None = Field(default=None, ge=0, le=10_000_000)


class _GenerateVisualDraftArgs(ScopedStoryArgs):
    target_kind: Literal["entity", "scene"] = "entity"
    target_id: str = Field(min_length=1, max_length=200)
    task: VisualTask = VisualTask.PORTRAIT
    extra_prompt: str = Field(default="", max_length=1000)


class _JobIdArgs(ScopedStoryArgs):
    job_id: str = Field(min_length=1, max_length=200)


async def web_research_search(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.RESEARCH_AND_JOBS)
    args = call.arguments
    assert isinstance(args, _WebSearchArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    hits = await call.container.research_service.search(
        scope, ws, prj, args.query, limit=args.limit
    )
    return {
        "story": prj,
        "query": args.query,
        "hits": [
            {"title": h.title, "url": h.url, "snippet": h.snippet, "provider": h.provider}
            for h in hits
        ],
    }


async def web_research_fetch(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.RESEARCH_AND_JOBS)
    args = call.arguments
    assert isinstance(args, _WebFetchArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    page = await call.container.research_service.fetch_page(scope, ws, prj, args.url)
    return {
        "story": prj,
        "url": page.url,
        "title": page.title,
        "excerpt": page.fenced_excerpt,
        "truncated": page.truncated,
    }


async def save_research_note(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.RESEARCH_AND_JOBS)
    args = call.arguments
    assert isinstance(args, _SaveResearchNoteArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    note = await call.container.research_service.save_note(
        scope,
        ws,
        prj,
        query=args.query,
        url=args.url,
        title=args.title,
        excerpt=args.excerpt,
        provider=args.provider,
    )
    return {"story": prj, "note_id": note.id, "url": note.url}


async def run_world_research_dossier(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.RESEARCH_AND_JOBS)
    args = call.arguments
    assert isinstance(args, _RunWorldDossierArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        dossier, job = await call.container.world_research_service.start_dossier(
            scope,
            ws,
            prj,
            anchor_query=args.anchor_query,
            era_genre_brief=args.era_genre_brief,
            parallelism_mode=args.parallelism_mode,
            effort=args.effort,
            drill_down_entity_id=args.drill_down_entity_id,
            focus=args.focus,
            travel_mode=args.travel_mode,
            confirmed_tokens=args.confirmed_tokens,
        )
    await emit_progress(
        call, 10, 100, f"Queued world research job {job.id} for dossier {dossier.id}"
    )
    return {
        "story": prj,
        "dossier_id": dossier.id,
        "job_id": job.id,
        "status": job.status.value,
        "anchor_query": dossier.anchor_query,
    }


async def seed_world_dossier_to_review(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.RESEARCH_AND_JOBS)
    args = call.arguments
    assert isinstance(args, _SeedWorldDossierArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        res = await call.container.world_research_service.seed_to_review(
            scope,
            ws,
            prj,
            args.dossier_id,
            include_events=args.include_events,
            include_distances=args.include_distances,
        )
    return {
        "story": prj,
        "dossier_id": res.dossier_id,
        "proposal_id": res.proposal_id,
        "via": res.via,
        "status": res.status,
        "operations_count": res.operations_count,
        "mappings_saved": res.mappings_saved,
    }


async def draft_scene(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.RESEARCH_AND_JOBS)
    args = call.arguments
    assert isinstance(args, _DraftSceneArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        job = await call.container.studio_service.start_draft(
            scope,
            ws,
            prj,
            args.scene_id,
            variants=args.variants,
            words=args.words,
            direction=args.direction,
            confirmed_tokens=args.confirmed_tokens,
            beat_plan=args.beat_plan,
            mode=args.mode,
            target_beat_ids=args.target_beat_ids,
            polish_voices=args.polish_voices,
        )
    await emit_progress(call, 10, 100, f"Queued scene draft job {job.id}")
    return {
        "story": prj,
        "scene_id": args.scene_id,
        "job_id": job.id,
        "status": job.status.value,
    }


async def generate_beat_sheet(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.RESEARCH_AND_JOBS)
    args = call.arguments
    assert isinstance(args, _GenerateBeatSheetArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    await emit_progress(call, 25, 100, "Generating scene beat sheet")
    async with working_line(call, scope):
        outcome = await call.container.beat_sheet_service.generate_sheet(
            scope,
            ws,
            prj,
            args.scene_id,
            direction=args.direction,
            confirmed_tokens=args.confirmed_tokens,
        )
    await emit_progress(call, 100, 100, "Beat sheet ready")
    return {
        "story": prj,
        "scene_id": args.scene_id,
        "sheet_id": outcome.sheet.id,
        "beats": [b.as_dict() for b in outcome.sheet.beats],
        "model": outcome.model,
    }


async def polish_scene_voices(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.RESEARCH_AND_JOBS)
    args = call.arguments
    assert isinstance(args, _PolishVoicesArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    await emit_progress(call, 25, 100, "Polishing character voices")
    async with working_line(call, scope):
        outcome = await call.container.character_voice_service.polish_scene_voices(
            scope,
            ws,
            prj,
            args.scene_id,
            confirmed_tokens=args.confirmed_tokens,
        )
    await emit_progress(call, 100, 100, "Voice polish finished")
    return {
        "story": prj,
        "scene_id": args.scene_id,
        "summary": outcome.summary,
        "comment_id": outcome.comment.id if outcome.comment else None,
        "patches": [
            {"id": p.id, "quote": p.anchor.quote, "replacement": p.replacement, "reason": p.reason}
            for p in outcome.patches
        ],
        "model": outcome.model,
    }


async def audition_character_voice(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.RESEARCH_AND_JOBS)
    args = call.arguments
    assert isinstance(args, _AuditionVoiceArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        outcome = await call.container.character_voice_service.run_audition(
            scope,
            ws,
            prj,
            args.entity_id,
            situation=args.situation,
            partner_entity_id=args.partner_entity_id,
            registers=args.registers or None,
            confirmed_tokens=args.confirmed_tokens,
        )
    return {
        "story": prj,
        "entity_id": args.entity_id,
        "model": outcome.model,
        "samples": [
            {
                "id": s.id,
                "line": s.line,
                "register_tag": s.register_tag,
                "status": s.status.value,
            }
            for s in outcome.samples
        ],
    }


async def run_deep_audit(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.RESEARCH_AND_JOBS)
    args = call.arguments
    assert isinstance(args, _DeepAuditArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        job = await call.container.studio_service.start_review(
            scope,
            ws,
            prj,
            args.scene_id,
            passes=args.passes or None,
            confirmed_tokens=args.confirmed_tokens,
        )
    await emit_progress(call, 10, 100, f"Queued review audit job {job.id}")
    return {
        "story": prj,
        "scene_id": args.scene_id,
        "job_id": job.id,
        "status": job.status.value,
    }


async def run_subagent_audit(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.RESEARCH_AND_JOBS)
    args = call.arguments
    assert isinstance(args, _SubagentAuditArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    if call.container.subagent_audit is None:
        raise CapabilityUnavailableError("Subagent audits are unavailable.")
    async with working_line(call, scope):
        job, plan = await call.container.subagent_audit.start(
            scope,
            ws,
            prj,
            scene_ids=args.scene_ids or None,
            dimensions=args.dimensions or None,
            post_inline_comments=args.post_inline_comments,
            confirmed_tokens=args.confirmed_tokens,
        )
    await emit_progress(call, 10, 100, f"Queued subagent audit job {job.id}")
    return {
        "story": prj,
        "job_id": job.id,
        "status": job.status.value,
        "bundles": len(plan.units),
    }


async def run_readback_extract(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.RESEARCH_AND_JOBS)
    args = call.arguments
    assert isinstance(args, _ReadbackExtractArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        job = await call.container.scene_reading.start(
            scope, ws, prj, args.scene_id, confirmed_tokens=args.confirmed_tokens
        )
    await emit_progress(call, 10, 100, f"Queued scene read-back job {job.id}")
    return {
        "story": prj,
        "scene_id": args.scene_id,
        "job_id": job.id,
        "status": job.status.value,
    }


async def run_beta_reader(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.RESEARCH_AND_JOBS)
    args = call.arguments
    assert isinstance(args, _RunBetaReaderArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        run, job = await call.container.beta_reader_service.start_run(
            scope,
            ws,
            prj,
            scope_kind=args.scope_kind,
            scope_id=args.scope_id,
            start_scene=args.start_scene,
            end_scene=args.end_scene,
            lens=args.lens,
            custom_lens=args.custom_lens,
            confirmed_tokens=args.confirmed_tokens,
        )
    await emit_progress(call, 10, 100, f"Queued beta reader job {job.id} for run {run.id}")
    return {"story": prj, "run_id": run.id, "job_id": job.id, "status": job.status.value}


async def run_what_if_agent(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.RESEARCH_AND_JOBS)
    args = call.arguments
    assert isinstance(args, _RunWhatIfAgentArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    job, branch, _ = await call.container.what_if_agent.start(
        scope,
        ws,
        prj,
        goal=args.goal,
        title=args.title,
        max_rounds=args.max_rounds,
        confirmed_tokens=args.confirmed_tokens,
    )
    await emit_progress(call, 10, 100, f"Queued what-if sandbox job {job.id}")
    return {
        "story": prj,
        "branch_id": branch.id,
        "job_id": job.id,
        "status": job.status.value,
    }


async def generate_visual_draft(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.RESEARCH_AND_JOBS)
    args = call.arguments
    assert isinstance(args, _GenerateVisualDraftArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        job, manifest = await call.container.visual_service.start_generate(
            scope,
            ws,
            prj,
            target_kind=args.target_kind,
            target_id=args.target_id,
            task=args.task,
            extra_prompt=args.extra_prompt,
        )
    await emit_progress(call, 10, 100, f"Queued visual draft job {job.id}")
    return {
        "story": prj,
        "job_id": job.id,
        "status": job.status.value,
        "manifest": asdict(manifest),
    }


async def cancel_job(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.RESEARCH_AND_JOBS)
    args = call.arguments
    assert isinstance(args, _JobIdArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    job = await call.container.studio_service.cancel(scope, ws, prj, args.job_id)
    return {"story": prj, "job_id": job.id, "status": job.status.value}


_J = AccessKeyScope.RESEARCH_AND_JOBS

JOB_TOOLS: tuple[Tool, ...] = (
    Tool(
        "web_research_search",
        "Web research search",
        "Run opt-in BYOK web search for worldbuilding research.",
        _WebSearchArgs,
        web_research_search,
        writes=True,
        scope=_J,
    ),
    Tool(
        "web_research_fetch",
        "Fetch web page excerpt",
        "Fetch an SSRF-guarded public web page excerpt for research.",
        _WebFetchArgs,
        web_research_fetch,
        writes=True,
        scope=_J,
    ),
    Tool(
        "save_research_note",
        "Save research note",
        "Save a cited web research excerpt to the story.",
        _SaveResearchNoteArgs,
        save_research_note,
        writes=True,
        scope=_J,
    ),
    Tool(
        "run_world_research_dossier",
        "Run world research dossier job",
        "Start a durable background job researching a real-world anchor or parallel drill-down.",
        _RunWorldDossierArgs,
        run_world_research_dossier,
        writes=True,
        scope=_J,
        streams_progress=True,
    ),
    Tool(
        "seed_world_dossier_to_review",
        "Seed world dossier to review",
        "Turn a curated World Dossier into a VIA_WEB review proposal and parallel mapping ledger.",
        _SeedWorldDossierArgs,
        seed_world_dossier_to_review,
        writes=True,
        scope=_J,
    ),
    Tool(
        "draft_scene",
        "Draft or continue a scene",
        "Start a durable background scene drafting job (whole scene or incremental continue).",
        _DraftSceneArgs,
        draft_scene,
        writes=True,
        scope=_J,
        streams_progress=True,
    ),
    Tool(
        "generate_beat_sheet",
        "Generate scene beat sheet",
        "Draft a structured beat sheet for a scene using the assistant.",
        _GenerateBeatSheetArgs,
        generate_beat_sheet,
        writes=True,
        scope=_J,
        streams_progress=True,
    ),
    Tool(
        "polish_scene_voices",
        "Polish scene character voices",
        "Propose surgical dialogue voice polish patches on a saved scene.",
        _PolishVoicesArgs,
        polish_scene_voices,
        writes=True,
        scope=_J,
        streams_progress=True,
    ),
    Tool(
        "audition_character_voice",
        "Audition character voice",
        "Generate situational or 2-character banter audition speech samples.",
        _AuditionVoiceArgs,
        audition_character_voice,
        writes=True,
        scope=_J,
    ),
    Tool(
        "run_deep_audit",
        "Run scene review passes",
        "Start a durable background continuity/voice review job for a scene.",
        _DeepAuditArgs,
        run_deep_audit,
        writes=True,
        scope=_J,
        streams_progress=True,
    ),
    Tool(
        "run_subagent_audit",
        "Run parallel subagent audit",
        "Start a parallel read-only subagent continuity audit with independent falsifier pass.",
        _SubagentAuditArgs,
        run_subagent_audit,
        writes=True,
        scope=_J,
        streams_progress=True,
    ),
    Tool(
        "run_readback_extract",
        "Run scene read-back extraction",
        "Start a durable background job reading written scene prose back into canon proposals.",
        _ReadbackExtractArgs,
        run_readback_extract,
        writes=True,
        scope=_J,
        streams_progress=True,
    ),
    Tool(
        "run_beta_reader",
        "Run spoiler-free beta reader",
        "Start a durable background spoiler-free simulated beta reader job.",
        _RunBetaReaderArgs,
        run_beta_reader,
        writes=True,
        scope=_J,
        streams_progress=True,
    ),
    Tool(
        "run_what_if_agent",
        "Run isolated what-if sandbox agent",
        "Fork a What-If branch and run a bounded sandbox exploration job.",
        _RunWhatIfAgentArgs,
        run_what_if_agent,
        writes=True,
        scope=_J,
        streams_progress=True,
    ),
    Tool(
        "generate_visual_draft",
        "Generate canon-grounded visual draft",
        "Queue a canon-grounded image draft job through the visual pipeline.",
        _GenerateVisualDraftArgs,
        generate_visual_draft,
        writes=True,
        scope=_J,
        streams_progress=True,
    ),
    Tool(
        "cancel_job",
        "Cancel background job",
        "Cancel a queued or running background job.",
        _JobIdArgs,
        cancel_job,
        writes=True,
        scope=_J,
    ),
)

__all__ = ["JOB_TOOLS"]
