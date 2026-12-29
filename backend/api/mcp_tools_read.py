"""Read-only extended MCP tools across Waves 1-3D (ADR-033, MCP-001)."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from pydantic import Field

from backend.api.mcp_common import ScopedStoryArgs, Tool, ToolCall, resolve_story, working_line
from backend.api.v1 import impact as impact_api
from backend.domain.access_keys import AccessKeyScope
from backend.domain.comments import CommentStatus, CommentTargetKind
from backend.domain.errors import ValidationError


class _SceneIdArgs(ScopedStoryArgs):
    scene_id: str = Field(min_length=1, max_length=200)


class _SearchPassagesArgs(ScopedStoryArgs):
    query: str = Field(min_length=1, max_length=200)
    limit: int = Field(default=10, ge=1, le=30)


class _RunChecksArgs(ScopedStoryArgs):
    scene_id: str | None = Field(default=None, max_length=200)


class _ImpactPreviewArgs(ScopedStoryArgs):
    mutation_id: str | None = Field(default=None, max_length=200)
    entity_id: str | None = Field(default=None, max_length=200)


class _ListCommentsArgs(ScopedStoryArgs):
    target_kind: CommentTargetKind | None = None
    target_id: str | None = Field(default=None, max_length=200)
    status: CommentStatus | None = None


class _ListLimitArgs(ScopedStoryArgs):
    limit: int = Field(default=30, ge=1, le=100)


class _WorldDossierArgs(ScopedStoryArgs):
    dossier_id: str | None = Field(default=None, max_length=200)


class _CharacterVoiceArgs(ScopedStoryArgs):
    entity_id: str = Field(min_length=1, max_length=200)


class _BetaRunArgs(ScopedStoryArgs):
    run_id: str = Field(min_length=1, max_length=200)


class _JobIdArgs(ScopedStoryArgs):
    job_id: str = Field(min_length=1, max_length=200)


async def get_scene_context(call: ToolCall) -> dict[str, Any]:
    args = call.arguments
    assert isinstance(args, _SceneIdArgs)
    scope = await resolve_story(call)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        ctx = await call.container.context_service.for_scene(scope, ws, prj, args.scene_id)
    manifest = ctx.manifest
    return {
        "story": prj,
        "scene_id": args.scene_id,
        "point_of_view": ctx.point_of_view,
        "words": manifest.words,
        "budget": manifest.budget,
        "items": [
            {
                "key": item.key,
                "section": item.section.value,
                "record_type": item.record_type,
                "record_id": item.record_id,
                "authority": item.authority,
                "text": item.text,
                "reason": item.reason,
            }
            for item in manifest.items
        ],
    }


async def search_passages(call: ToolCall) -> dict[str, Any]:
    args = call.arguments
    assert isinstance(args, _SearchPassagesArgs)
    scope = await resolve_story(call)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        texts = await call.container.source_service.texts(scope, ws, prj)
        source_ids = [src.id for src in texts]
        latest = (
            await call.container.source_service.latest_versions_for(ws, prj, source_ids)
            if source_ids
            else {}
        )
    q = args.query.lower()
    hits: list[dict[str, Any]] = []
    for src in texts:
        ver = latest.get(src.id)
        if ver is None:
            continue
        body = ver.content or ""
        idx = body.lower().find(q)
        if idx != -1:
            lo = max(0, idx - 120)
            hi = min(len(body), idx + len(q) + 180)
            hits.append(
                {
                    "source_id": src.id,
                    "title": src.title,
                    "excerpt": body[lo:hi].strip(),
                }
            )
            if len(hits) >= args.limit:
                break
    return {"story": prj, "query": args.query, "hits": hits}


async def list_rules(call: ToolCall) -> dict[str, Any]:
    scope = await resolve_story(call)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        found = await call.container.rule_service.rules(scope, ws, prj)
    return {
        "story": prj,
        "rules": [
            {
                "id": item.rule.id,
                "title": item.rule.title,
                "sentence": item.rule.sentence,
                "reading": item.reading,
                "status": item.rule.status.value,
            }
            for item in found
        ],
    }


async def run_checks(call: ToolCall) -> dict[str, Any]:
    args = call.arguments
    assert isinstance(args, _RunChecksArgs)
    scope = await resolve_story(call)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        findings = await call.container.story_time_service.continuity(scope, ws, prj)
    items = [
        {
            "check": f.check,
            "code": f.code,
            "severity": f.severity,
            "message": f.message,
            "scene_ids": list(f.scene_ids),
        }
        for f in findings
        if not args.scene_id or args.scene_id in f.scene_ids
    ]
    return {"story": prj, "findings": items, "count": len(items)}


async def impact_preview(call: ToolCall) -> dict[str, Any]:
    args = call.arguments
    assert isinstance(args, _ImpactPreviewArgs)
    scope = await resolve_story(call)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    svc = impact_api.get_impact_service(call.container)
    async with working_line(call, scope):
        if args.mutation_id:
            impact = await svc.for_mutation(scope, args.mutation_id)
        elif args.entity_id:
            impact = await svc.for_entry(scope, ws, prj, args.entity_id)
        else:
            raise ValidationError("Provide either mutation_id or entity_id.")
    return {"story": prj, **impact_api.impact_model(impact).model_dump(mode="json")}


async def list_comments(call: ToolCall) -> dict[str, Any]:
    args = call.arguments
    assert isinstance(args, _ListCommentsArgs)
    scope = await resolve_story(call)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    if bool(args.target_kind) != bool(args.target_id):
        raise ValidationError("Provide both target_kind and target_id, or omit both.")
    async with working_line(call, scope):
        threads = await call.container.comment_service.list_project_comments(
            scope,
            ws,
            prj,
            target_kind=args.target_kind,
            target_id=args.target_id,
            status=args.status,
        )
        items = [
            {
                "id": th.comment.id,
                "target_kind": th.comment.target_kind.value,
                "target_id": th.comment.target_id,
                "comment_kind": th.comment.comment_kind.value,
                "status": th.comment.status.value,
                "body": th.comment.body,
                "quote": th.comment.anchor.quote,
                "replies": len(th.replies),
                "patches": len(th.patches),
            }
            for th in threads
        ]
    return {"story": prj, "comments": items}


async def get_revision_inbox(call: ToolCall) -> dict[str, Any]:
    scope = await resolve_story(call)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        data = await call.container.revision_inbox_service.inbox(scope, ws, prj)
    return {
        "story": prj,
        "counts": {
            "tk_markers": data.tk_count,
            "ripple_notes": data.open_ripple_count,
            "open_comments": data.open_comment_count,
            "resolved": data.resolved_count,
        },
        "tk_markers": [asdict(m) for m in data.tk_markers[:50]],
        "ripple_notes": [asdict(r) for r in data.ripple_notes[:50]],
        "open_comments": [asdict(c) for c in data.comments[:50]],
    }


async def get_pacing(call: ToolCall) -> dict[str, Any]:
    scope = await resolve_story(call)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        report = await call.container.pacing_service.book_pacing(scope, ws, prj)
    return {
        "story": prj,
        "total_words": report.total_words,
        "total_scenes": report.total_scenes,
        "written_scenes": report.written_scenes,
        "avg_scene_words": report.avg_scene_words,
        "overall_dialogue_share": report.overall_dialogue_share,
        "total_tk_markers": report.total_tk_markers,
        "pov_balance": [asdict(p) for p in report.pov_balance],
        "arcs": [asdict(a) for a in report.arcs],
        "beats": [asdict(b) for b in report.beats],
        "alerts": [asdict(al) for al in report.alerts],
        "scenes": [asdict(s) for s in report.scenes],
    }


async def list_what_ifs(call: ToolCall) -> dict[str, Any]:
    scope = await resolve_story(call)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    items = await call.container.what_if_service.what_ifs(scope, ws, prj)
    return {
        "story": prj,
        "what_ifs": [
            {
                "id": item.branch.id,
                "name": item.branch.name,
                "description": item.branch.description or "",
                "status": getattr(item.branch.status, "value", item.branch.status),
                "fork_revision": item.branch.fork_revision,
                "head_revision": item.branch.head_revision,
                "changes": item.changes,
            }
            for item in items
        ],
    }


async def list_research_notes(call: ToolCall) -> dict[str, Any]:
    args = call.arguments
    assert isinstance(args, _ListLimitArgs)
    scope = await resolve_story(call)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    notes = await call.container.research_service.list_notes(scope, ws, prj, limit=args.limit)
    return {
        "story": prj,
        "notes": [
            {
                "id": n.id,
                "query": n.query,
                "url": n.url,
                "title": n.title,
                "excerpt": n.excerpt,
                "provider": n.provider,
            }
            for n in notes
        ],
    }


async def get_world_dossier(call: ToolCall) -> dict[str, Any]:
    args = call.arguments
    assert isinstance(args, _WorldDossierArgs)
    scope = await resolve_story(call)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        if args.dossier_id:
            d = await call.container.world_research_service.get_dossier(
                scope, ws, prj, args.dossier_id
            )
            return {
                "story": prj,
                "dossier": {
                    "id": d.id,
                    "anchor_query": d.anchor_query,
                    "parallelism_mode": d.parallelism_mode.value,
                    "effort": d.effort.value,
                    "status": d.status.value,
                    "proposal_id": d.proposal_id,
                    "content": d.content.model_dump(mode="json"),
                },
            }
        items = await call.container.world_research_service.list_dossiers(scope, ws, prj)
        return {
            "story": prj,
            "dossiers": [
                {
                    "id": d.id,
                    "anchor_query": d.anchor_query,
                    "parallelism_mode": d.parallelism_mode.value,
                    "effort": d.effort.value,
                    "status": d.status.value,
                    "places": len(d.content.places),
                    "proposal_id": d.proposal_id,
                }
                for d in items
            ],
        }


async def get_parallel_map(call: ToolCall) -> dict[str, Any]:
    args = call.arguments
    assert isinstance(args, _WorldDossierArgs)
    scope = await resolve_story(call)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        mappings = await call.container.world_research_service.list_parallel_map(
            scope, ws, prj, dossier_id=args.dossier_id
        )
    return {
        "story": prj,
        "mappings": [
            {
                "id": m.id,
                "dossier_id": m.dossier_id,
                "canon_entity_id": m.canon_entity_id,
                "fictional_name": m.fictional_name,
                "real_world_name": m.real_world_name,
                "real_world_kind": m.real_world_kind,
                "norm_x": m.norm_x,
                "norm_y": m.norm_y,
            }
            for m in mappings
        ],
    }


async def get_character_voice(call: ToolCall) -> dict[str, Any]:
    args = call.arguments
    assert isinstance(args, _CharacterVoiceArgs)
    scope = await resolve_story(call)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        bundle = await call.container.character_voice_service.get_voice(
            scope, ws, prj, args.entity_id
        )
    profile = bundle.active_profile
    return {
        "story": prj,
        "entity_id": args.entity_id,
        "profile_id": profile.id if profile else None,
        "speech_rules": profile.speech_rules.as_dict() if profile else {},
        "samples": [
            {
                "id": s.id,
                "line": s.line,
                "register_tag": s.register_tag,
                "status": s.status.value,
                "pinned": s.pinned,
            }
            for s in bundle.samples
        ],
    }


async def get_beat_sheet(call: ToolCall) -> dict[str, Any]:
    args = call.arguments
    assert isinstance(args, _SceneIdArgs)
    scope = await resolve_story(call)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        sheet = await call.container.beat_sheet_service.get_sheet(scope, ws, prj, args.scene_id)
    if sheet is None:
        return {"story": prj, "scene_id": args.scene_id, "sheet": None}
    return {
        "story": prj,
        "scene_id": args.scene_id,
        "sheet": {
            "id": sheet.id,
            "opening_bridge": sheet.opening_bridge,
            "beats": [b.as_dict() for b in sheet.beats],
            "show_details": list(sheet.show_details),
            "keep_silent": list(sheet.keep_silent),
        },
    }


async def list_beta_runs(call: ToolCall) -> dict[str, Any]:
    args = call.arguments
    assert isinstance(args, _ListLimitArgs)
    scope = await resolve_story(call)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        runs = await call.container.beta_reader_service.list_runs(scope, ws, prj, limit=args.limit)
    return {
        "story": prj,
        "runs": [
            {
                "id": r.id,
                "status": r.status,
                "lens": r.lens.value,
                "scene_count": r.scene_count,
                "scenes_completed": r.scenes_completed,
                "job_id": r.job_id,
            }
            for r in runs
        ],
    }


async def get_beta_run(call: ToolCall) -> dict[str, Any]:
    args = call.arguments
    assert isinstance(args, _BetaRunArgs)
    scope = await resolve_story(call)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        run, notes = await call.container.beta_reader_service.get_run(scope, ws, prj, args.run_id)
    return {
        "story": prj,
        "run": {
            "id": run.id,
            "status": run.status,
            "lens": run.lens.value,
            "scene_count": run.scene_count,
            "scenes_completed": run.scenes_completed,
            "takeaway": run.takeaway_report,
        },
        "notes": [
            {
                "scene_number": n.scene_number,
                "scene_title": n.scene_title,
                "summary_reaction": n.summary_reaction,
                "engagement_score": n.engagement_score,
                "questions_raised": list(n.questions_raised),
                "confusion_points": list(n.confusion_points),
                "highlights": list(n.highlights),
            }
            for n in notes
        ],
    }


async def list_visuals_and_loras(call: ToolCall) -> dict[str, Any]:
    scope = await resolve_story(call)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        style = await call.container.visual_service.get_style(scope, ws, prj)
        drafts = await call.container.visual_service.list_drafts(scope, ws, prj)
        adapters = await call.container.lora_service.list_adapters(scope, ws, prj)
    return {
        "story": prj,
        "style": {
            "theme_id": style.theme_id.value,
            "base_checkpoint": style.base_checkpoint,
            "negative_guidance": style.negative_guidance,
        },
        "drafts": [
            {
                "id": d.id,
                "target_kind": d.target_kind,
                "target_id": d.target_id,
                "status": d.status.value,
            }
            for d in drafts[:30]
        ],
        "loras": [
            {
                "id": a.id,
                "name": a.name,
                "status": a.status.value,
                "trigger_word": a.trigger_word,
            }
            for a in adapters[:30]
        ],
    }


async def list_jobs(call: ToolCall) -> dict[str, Any]:
    args = call.arguments
    assert isinstance(args, _ListLimitArgs)
    scope = await resolve_story(call)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    jobs = await call.container.jobs.list_for_project(
        workspace_id=ws, project_id=prj, limit=args.limit
    )
    return {
        "story": prj,
        "jobs": [
            {
                "id": j.id,
                "kind": j.kind,
                "status": j.status.value,
                "stage": j.stage,
                "progress": j.progress,
            }
            for j in jobs
        ],
    }


async def get_job_status(call: ToolCall) -> dict[str, Any]:
    args = call.arguments
    assert isinstance(args, _JobIdArgs)
    scope = await resolve_story(call)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    job = await call.container.studio_service.job(scope, ws, prj, args.job_id)
    return {
        "story": prj,
        "job": {
            "id": job.id,
            "kind": job.kind,
            "status": job.status.value,
            "stage": job.stage,
            "progress": job.progress,
            "result": job.result,
            "error_message": job.error_message,
        },
    }


_R = AccessKeyScope.READ_ONLY

EXTENDED_READ_TOOLS: tuple[Tool, ...] = (
    Tool(
        "get_scene_context",
        "Get scene context",
        "Explainable POV-safe context pack for drafting a scene.",
        _SceneIdArgs,
        get_scene_context,
        scope=_R,
    ),
    Tool(
        "search_passages",
        "Search passages",
        "Search across the author's saved texts and scenes.",
        _SearchPassagesArgs,
        search_passages,
        scope=_R,
    ),
    Tool(
        "list_rules",
        "List story rules",
        "List story continuity rules.",
        ScopedStoryArgs,
        list_rules,
        scope=_R,
    ),
    Tool(
        "run_checks",
        "Run deterministic checks",
        "Run deterministic timeline, travel, and state continuity checks.",
        _RunChecksArgs,
        run_checks,
        scope=_R,
    ),
    Tool(
        "impact_preview",
        "Preview change impact",
        "Preview downstream story impact of a proposal or entry.",
        _ImpactPreviewArgs,
        impact_preview,
        scope=_R,
    ),
    Tool(
        "list_comments",
        "List inline comments",
        "List open or resolved inline comments and ripple notes.",
        _ListCommentsArgs,
        list_comments,
        scope=_R,
    ),
    Tool(
        "get_revision_inbox",
        "Get revision inbox",
        "Inspect [TK] markers, ripple notes, open comments, and unaddressed findings.",
        ScopedStoryArgs,
        get_revision_inbox,
        scope=_R,
    ),
    Tool(
        "get_pacing",
        "Get pacing report",
        "Inspect scene word counts, POV balance, arcs, beats, and structural alerts.",
        ScopedStoryArgs,
        get_pacing,
        scope=_R,
    ),
    Tool(
        "list_what_ifs",
        "List what-if branches",
        "List all alternate what-if branches for a story.",
        ScopedStoryArgs,
        list_what_ifs,
        scope=_R,
    ),
    Tool(
        "list_research_notes",
        "List research notes",
        "List saved web research citations and excerpts.",
        _ListLimitArgs,
        list_research_notes,
        scope=_R,
    ),
    Tool(
        "get_world_dossier",
        "Get world research dossier",
        "List or read a Real-World Research & Parallel Worldbuilding dossier.",
        _WorldDossierArgs,
        get_world_dossier,
        scope=_R,
    ),
    Tool(
        "get_parallel_map",
        "Get real-to-fictional parallel map",
        "Read the Real<->Fictional Mapping Ledger for a story.",
        _WorldDossierArgs,
        get_parallel_map,
        scope=_R,
    ),
    Tool(
        "get_character_voice",
        "Get character voice profile",
        "Read a character's voice rules and dialogue speech samples.",
        _CharacterVoiceArgs,
        get_character_voice,
        scope=_R,
    ),
    Tool(
        "get_beat_sheet",
        "Get scene beat sheet",
        "Read the editable beat sheet for a scene.",
        _SceneIdArgs,
        get_beat_sheet,
        scope=_R,
    ),
    Tool(
        "list_beta_runs",
        "List beta reader runs",
        "List simulated spoiler-free beta reader runs.",
        _ListLimitArgs,
        list_beta_runs,
        scope=_R,
    ),
    Tool(
        "get_beta_run",
        "Get beta reader run",
        "Read scene-by-scene reactions and final takeaway report for a beta reader run.",
        _BetaRunArgs,
        get_beta_run,
        scope=_R,
    ),
    Tool(
        "list_visuals_and_loras",
        "List visual style, drafts, and LoRAs",
        "Inspect visual style, image drafts, and trained LoRA adapters.",
        ScopedStoryArgs,
        list_visuals_and_loras,
        scope=_R,
    ),
    Tool(
        "list_jobs",
        "List background jobs",
        "List recent and active background jobs for a story.",
        _ListLimitArgs,
        list_jobs,
        scope=_R,
    ),
    Tool(
        "get_job_status",
        "Get background job status",
        "Check status, progress, and result of a durable background job.",
        _JobIdArgs,
        get_job_status,
        scope=_R,
    ),
)

__all__ = ["EXTENDED_READ_TOOLS"]
