"""Full authoring workflow MCP tools across Waves 1-3D and all 6 access-key scopes (ADR-033, MCP-001).

Every tool delegates to the exact application services used by the HTTP API. No tool accesses
storage directly or bypasses PostgreSQL canon validation. Workspace/member/credential/key
administration and raw binary uploads remain strictly outside MCP.
"""

from __future__ import annotations

import base64
from dataclasses import asdict
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.api.v1.canon_mutations import OperationDecisionItem
from backend.api.v1.impact import get_impact_service
from backend.domain.access_keys import AccessKeyScope
from backend.domain.beta_reader import BetaLens
from backend.domain.character_voice import SampleOrigin, SampleStatus, SceneBeat, SpeechRules
from backend.domain.comments import CommentKind, CommentTargetKind
from backend.domain.errors import (
    CapabilityUnavailableError,
    ForbiddenError,
    NotFoundError,
    ValidationError,
)
from backend.domain.manuscript import ChapterGrouping, ExportFormat, TkExportMode
from backend.domain.operations import parse_operation
from backend.domain.patches import TextAnchor
from backend.domain.review import MutationIntent
from backend.domain.sources import SourceKind
from backend.domain.tenancy import Permission
from backend.domain.visuals import VisualTask
from backend.domain.world_research import ParallelismMode, ResearchEffort


def _comment_target(value: str) -> CommentTargetKind:
    return CommentTargetKind({"plan": "plan_item", "source": "source_text"}.get(value, value))


def _scope_refusal(required: AccessKeyScope) -> str:
    if required is AccessKeyScope.SUGGEST_CANON:
        return "This key may only read."
    if required is AccessKeyScope.COMMIT_CANON:
        return "This key is not allowed to approve or commit canon changes (requires an owner key with commit_canon)."
    return f"This key does not have the {required.value!r} permission."


async def _emit_progress(call: Any, progress: float, total: float | None, message: str) -> None:
    if call.progress is not None:
        await call.progress(progress, total, message)


# ------------------------------------------------------------------ argument models


class _BaseArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _ScopedStoryArgs(_BaseArgs):
    story: str | None = Field(default=None, max_length=200)
    what_if: str | None = Field(default=None, max_length=200)


class _SceneIdArgs(_ScopedStoryArgs):
    scene_id: str = Field(min_length=1, max_length=200)


class _SearchPassagesArgs(_ScopedStoryArgs):
    query: str = Field(min_length=1, max_length=200)
    limit: int = Field(default=10, ge=1, le=30)


class _RunChecksArgs(_ScopedStoryArgs):
    scene_id: str | None = Field(default=None, max_length=200)


class _ImpactPreviewArgs(_ScopedStoryArgs):
    mutation_id: str | None = Field(default=None, max_length=200)
    entity_id: str | None = Field(default=None, max_length=200)


class _ListCommentsArgs(_ScopedStoryArgs):
    target_kind: Literal["scene", "plan", "entity", "source"] | None = None
    target_id: str | None = Field(default=None, max_length=200)
    status: Literal["open", "resolved"] | None = None


class _ListLimitArgs(_ScopedStoryArgs):
    limit: int = Field(default=30, ge=1, le=100)


class _WorldDossierArgs(_ScopedStoryArgs):
    dossier_id: str | None = Field(default=None, max_length=200)


class _CharacterVoiceArgs(_ScopedStoryArgs):
    entity_id: str = Field(min_length=1, max_length=200)


class _BetaRunArgs(_ScopedStoryArgs):
    run_id: str = Field(min_length=1, max_length=200)


class _JobIdArgs(_ScopedStoryArgs):
    job_id: str = Field(min_length=1, max_length=200)


class _ProposePatchArgs(_ScopedStoryArgs):
    scene_id: str = Field(min_length=1, max_length=200)
    quote: str = Field(min_length=1, max_length=1000)
    replacement: str = Field(max_length=4000)
    reason: str = Field(default="Suggested prose patch", max_length=500)


class _SaveSceneTextArgs(_ScopedStoryArgs):
    scene_id: str = Field(min_length=1, max_length=200)
    content: str = Field(max_length=250_000)
    base_version_id: str | None = Field(default=None, max_length=200)


class _AddCommentArgs(_ScopedStoryArgs):
    target_kind: Literal["scene", "plan", "entity", "source"] = "scene"
    target_id: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=4000)
    quote: str = Field(default="", max_length=1000)
    comment_kind: Literal["note", "ripple"] = "note"
    origin_target_kind: Literal["scene", "plan", "entity", "source"] | None = None
    origin_target_id: str | None = Field(default=None, max_length=200)


class _ResolveCommentArgs(_ScopedStoryArgs):
    comment_id: str = Field(min_length=1, max_length=200)
    status: Literal["open", "resolved"] = "resolved"


class _UpsertBeatSheetArgs(_ScopedStoryArgs):
    scene_id: str = Field(min_length=1, max_length=200)
    opening_bridge: str = Field(default="", max_length=1000)
    beats: list[dict[str, Any]] = Field(default_factory=list, max_length=40)
    show_details: list[str] = Field(default_factory=list, max_length=20)
    keep_silent: list[str] = Field(default_factory=list, max_length=20)


class _UpsertCharacterVoiceArgs(_ScopedStoryArgs):
    entity_id: str = Field(min_length=1, max_length=200)
    speech_rules: dict[str, Any] = Field(default_factory=dict)


class _ManageVoiceSampleArgs(_ScopedStoryArgs):
    entity_id: str = Field(min_length=1, max_length=200)
    action: Literal["add", "pin", "unpin", "keep", "discard", "delete"] = "add"
    sample_id: str | None = Field(default=None, max_length=200)
    line: str = Field(default="", max_length=1000)
    register_tag: str = Field(default="", max_length=80)
    note: str = Field(default="", max_length=400)


class _HarvestVoiceSamplesArgs(_ScopedStoryArgs):
    entity_id: str = Field(min_length=1, max_length=200)
    limit: int = Field(default=12, ge=1, le=40)


class _WebSearchArgs(_ScopedStoryArgs):
    query: str = Field(min_length=1, max_length=200)
    limit: int = Field(default=5, ge=1, le=8)


class _WebFetchArgs(_ScopedStoryArgs):
    url: str = Field(min_length=8, max_length=2000)


class _SaveResearchNoteArgs(_ScopedStoryArgs):
    query: str = Field(min_length=1, max_length=200)
    url: str = Field(min_length=8, max_length=2000)
    title: str = Field(min_length=1, max_length=300)
    excerpt: str = Field(min_length=1, max_length=4000)
    provider: str = Field(default="mcp", max_length=60)


class _RunWorldDossierArgs(_ScopedStoryArgs):
    anchor_query: str = Field(default="", max_length=200)
    era_genre_brief: str = Field(default="", max_length=500)
    parallelism_mode: ParallelismMode = ParallelismMode.FICTIONAL_PARALLEL
    effort: ResearchEffort = ResearchEffort.QUICK
    drill_down_entity_id: str | None = Field(default=None, max_length=120)
    focus: str = Field(default="", max_length=140)
    travel_mode: str = Field(default="walking", max_length=30)
    confirmed_tokens: int = Field(default=25_000, ge=0)


class _SeedWorldDossierArgs(_ScopedStoryArgs):
    dossier_id: str = Field(min_length=1, max_length=200)
    include_events: bool = True
    include_distances: bool = True


class _DraftSceneArgs(_ScopedStoryArgs):
    scene_id: str = Field(min_length=1, max_length=200)
    mode: Literal["whole", "continue"] = "whole"
    words: int = Field(default=600, ge=100, le=4000)
    variants: int = Field(default=1, ge=1, le=3)
    direction: str = Field(default="", max_length=1000)
    beat_plan: bool = False
    polish_voices: bool = False
    target_beat_ids: list[str] = Field(default_factory=list, max_length=12)
    confirmed_tokens: int = Field(default=40_000, ge=0)


class _GenerateBeatSheetArgs(_ScopedStoryArgs):
    scene_id: str = Field(min_length=1, max_length=200)
    direction: str = Field(default="", max_length=1000)
    confirmed_tokens: int = Field(default=20_000, ge=0)


class _PolishVoicesArgs(_ScopedStoryArgs):
    scene_id: str = Field(min_length=1, max_length=200)
    mode: Literal["patches"] = "patches"
    confirmed_tokens: int = Field(default=25_000, ge=0)


class _AuditionVoiceArgs(_ScopedStoryArgs):
    entity_id: str = Field(min_length=1, max_length=200)
    situation: str = Field(min_length=1, max_length=400)
    partner_entity_id: str | None = Field(default=None, max_length=200)
    count: int = Field(default=3, ge=1, le=6)
    confirmed_tokens: int = Field(default=15_000, ge=0)


class _DeepAuditArgs(_ScopedStoryArgs):
    scene_id: str = Field(min_length=1, max_length=200)
    passes: list[str] = Field(default_factory=list, max_length=12)
    confirmed_tokens: int = Field(default=40_000, ge=0)


class _SubagentAuditArgs(_ScopedStoryArgs):
    scene_ids: list[str] = Field(default_factory=list, max_length=40)
    dimensions: list[str] = Field(default_factory=list, max_length=8)
    post_inline_comments: bool = False
    confirmed_tokens: int = Field(default=50_000, ge=0)


class _ReadbackExtractArgs(_ScopedStoryArgs):
    scene_id: str = Field(min_length=1, max_length=200)
    confirmed_tokens: int = Field(default=25_000, ge=0)


class _RunBetaReaderArgs(_ScopedStoryArgs):
    scope_kind: Literal["whole", "arc", "beat", "range"] = "whole"
    scope_id: str | None = Field(default=None, max_length=200)
    lens: BetaLens = BetaLens.GENERAL
    custom_lens: str = Field(default="", max_length=400)
    confirmed_tokens: int = Field(default=50_000, ge=0)


class _RunWhatIfAgentArgs(_ScopedStoryArgs):
    goal: str = Field(min_length=1, max_length=1000)
    title: str = Field(default="", max_length=200)
    max_rounds: int = Field(default=6, ge=1, le=12)
    confirmed_tokens: int = Field(default=40_000, ge=0)


class _GenerateVisualDraftArgs(_ScopedStoryArgs):
    target_kind: Literal["entity", "scene"] = "entity"
    target_id: str = Field(min_length=1, max_length=200)
    task: VisualTask = VisualTask.PORTRAIT
    extra_prompt: str = Field(default="", max_length=1000)


class _CreateStoryArgs(_BaseArgs):
    name: str = Field(min_length=1, max_length=120)
    slug: str = Field(min_length=1, max_length=80)


class _CreateWhatIfArgs(_ScopedStoryArgs):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)


class _CompareWhatIfArgs(_ScopedStoryArgs):
    branch_id: str = Field(min_length=1, max_length=200)


class _CompileManuscriptArgs(_ScopedStoryArgs):
    format: ExportFormat = "markdown"
    grouping: ChapterGrouping = "beats_as_chapters"
    tk_mode: TkExportMode = "strip"
    title: str | None = Field(default=None, max_length=200)
    author_name: str = Field(default="", max_length=120)


class _ReviewProposalArgs(_ScopedStoryArgs):
    proposal_id: str = Field(min_length=1, max_length=200)
    decision: Literal["approve", "reject"] = "approve"
    operation_decisions: list[OperationDecisionItem] = Field(default_factory=list, max_length=100)
    note: str = Field(default="", max_length=500)


class _CommitProposalArgs(_ScopedStoryArgs):
    proposal_id: str = Field(min_length=1, max_length=200)
    approve_if_pending: bool = False
    note: str = Field(default="", max_length=500)


class _RevertCommitArgs(_ScopedStoryArgs):
    from_revision: int = Field(ge=0)
    to_revision: int | None = Field(default=None, ge=1)
    note: str = Field(default="", max_length=500)


# ------------------------------------------------------------------ builders


def build_extended_tools(
    tool_cls: type[Any],
    story_fn: Any,
    line_fn: Any,
) -> tuple[Any, ...]:
    """Construct all Wave 1-3D workflow MCP tools bound to mcp_tools helpers."""

    async def _require(call: Any, required: AccessKeyScope) -> None:
        if not call.caller.has_scope(required):
            raise ForbiddenError(_scope_refusal(required))

    # ------------------------------ READ_ONLY (19 new tools)

    async def get_scene_context(call: Any) -> dict[str, Any]:
        args: _SceneIdArgs = call.arguments
        scope = await story_fn(call)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
            ctx = await call.container.context_service.for_scene(scope, ws, prj, args.scene_id)
        return {
            "story": prj,
            "scene_id": args.scene_id,
            "words": ctx.manifest.words,
            "budget": ctx.manifest.budget,
            "items": [
                {
                    "section": item.section.value,
                    "label": item.key,
                    "text": item.text,
                    "reason": item.reason,
                }
                for item in ctx.manifest.items
            ],
        }

    async def search_passages(call: Any) -> dict[str, Any]:
        args: _SearchPassagesArgs = call.arguments
        scope = await story_fn(call)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
            texts = await call.container.source_service.texts(scope, ws, prj)
            linked = await call.container.studio_service.scene_texts(ws, prj)
        q = args.query.lower()
        hits: list[dict[str, Any]] = []
        for src in texts:
            if src.kind == SourceKind.SCENE and src.id not in linked:
                continue
            try:
                _, ver, _ = await call.container.source_service.version(ws, prj, src.id)
            except NotFoundError:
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

    async def list_rules(call: Any) -> dict[str, Any]:
        scope = await story_fn(call)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
            found = await call.container.rule_service.rules(scope, ws, prj)
        return {
            "story": prj,
            "rules": [
                {
                    "id": r.rule.id,
                    "name": r.rule.title,
                    "body": r.rule.sentence,
                    "status": r.rule.status.value,
                }
                for r in found
            ],
        }

    async def run_checks(call: Any) -> dict[str, Any]:
        args: _RunChecksArgs = call.arguments
        scope = await story_fn(call)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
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

    async def impact_preview(call: Any) -> dict[str, Any]:
        args: _ImpactPreviewArgs = call.arguments
        scope = await story_fn(call)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
            if args.mutation_id:
                impact = await get_impact_service(call.container).for_mutation(
                    scope, args.mutation_id
                )
            elif args.entity_id:
                impact = await get_impact_service(call.container).for_entry(
                    scope, ws, prj, args.entity_id
                )
            else:
                raise ValidationError("Provide either mutation_id or entity_id.")
        return {
            "story": prj,
            "affected_records": len(impact.affected),
            "summary": ", ".join(impact.about),
            "warnings": impact.not_checked,
            "affected": [asdict(row) for row in impact.affected],
            "may_be_affected": [asdict(row) for row in impact.may_be_affected],
        }

    async def list_comments(call: Any) -> dict[str, Any]:
        args: _ListCommentsArgs = call.arguments
        scope = await story_fn(call)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
            threads = await call.container.comment_service.list_threads(
                scope,
                ws,
                prj,
                target_kind=_comment_target(args.target_kind) if args.target_kind else None,
                target_id=args.target_id,
            )
        items = []
        for th in threads:
            c = th.comment
            if args.status and c.status.value != args.status:
                continue
            items.append(
                {
                    "id": c.id,
                    "target_kind": c.target_kind.value,
                    "target_id": c.target_id,
                    "comment_kind": c.comment_kind.value,
                    "status": c.status.value,
                    "body": c.body,
                    "quote": c.anchor.quote,
                    "replies": len(th.replies),
                    "patches": len(th.patches),
                }
            )
        return {"story": prj, "comments": items}

    async def get_revision_inbox(call: Any) -> dict[str, Any]:
        scope = await story_fn(call)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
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

    async def get_pacing(call: Any) -> dict[str, Any]:
        scope = await story_fn(call)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
            report = await call.container.pacing_service.book_pacing(scope, ws, prj)
        return {
            "story": prj,
            "total_words": report.total_words,
            "total_scenes": report.total_scenes,
            "written_scenes": report.written_scenes,
            "pov_distribution": [asdict(p) for p in report.pov_balance],
            "scenes": [asdict(s) for s in report.scenes],
        }

    async def list_what_ifs(call: Any) -> dict[str, Any]:
        scope = await story_fn(call)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        items = await call.container.what_if_service.what_ifs(scope, ws, prj)
        return {
            "story": prj,
            "what_ifs": [
                {
                    "id": b.id,
                    "name": b.name,
                    "description": b.description or "",
                    "status": b.status,
                    "fork_revision": b.fork_revision,
                    "head_revision": b.head_revision,
                }
                for b in (item.branch for item in items)
            ],
        }

    async def list_research_notes(call: Any) -> dict[str, Any]:
        args: _ListLimitArgs = call.arguments
        scope = await story_fn(call)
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

    async def get_world_dossier(call: Any) -> dict[str, Any]:
        args: _WorldDossierArgs = call.arguments
        scope = await story_fn(call)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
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

    async def get_parallel_map(call: Any) -> dict[str, Any]:
        args: _WorldDossierArgs = call.arguments
        scope = await story_fn(call)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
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

    async def get_character_voice(call: Any) -> dict[str, Any]:
        args: _CharacterVoiceArgs = call.arguments
        scope = await story_fn(call)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
            bundle = await call.container.character_voice_service.get_voice(
                scope, ws, prj, args.entity_id
            )
        return {
            "story": prj,
            "entity_id": args.entity_id,
            "speech_rules": bundle.active_profile.speech_rules.as_dict()
            if bundle.active_profile
            else {},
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

    async def get_beat_sheet(call: Any) -> dict[str, Any]:
        args: _SceneIdArgs = call.arguments
        scope = await story_fn(call)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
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

    async def list_beta_runs(call: Any) -> dict[str, Any]:
        args: _ListLimitArgs = call.arguments
        scope = await story_fn(call)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
            runs = await call.container.beta_reader_service.list_runs(
                scope, ws, prj, limit=args.limit
            )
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

    async def get_beta_run(call: Any) -> dict[str, Any]:
        args: _BetaRunArgs = call.arguments
        scope = await story_fn(call)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
            run, notes = await call.container.beta_reader_service.get_run(
                scope, ws, prj, args.run_id
            )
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
                }
                for n in notes
            ],
        }

    async def list_visuals_and_loras(call: Any) -> dict[str, Any]:
        scope = await story_fn(call)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        style = await call.container.visual_service.get_style(scope, ws, prj)
        async with line_fn(call, scope):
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

    async def list_jobs(call: Any) -> dict[str, Any]:
        args: _ListLimitArgs = call.arguments
        scope = await story_fn(call)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
            jobs = await call.container.studio_service.list_jobs(scope, ws, prj, limit=args.limit)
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

    async def get_job_status(call: Any) -> dict[str, Any]:
        args: _JobIdArgs = call.arguments
        scope = await story_fn(call)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
            job = await call.container.studio_service.job_in_branch(scope, ws, prj, args.job_id)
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

    # ------------------------------ SUGGEST_CANON (1 new tool)

    async def propose_prose_patch(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.SUGGEST_CANON)
        args: _ProposePatchArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
            comment = await call.container.comment_service.create_comment(
                scope,
                ws,
                prj,
                target_kind=CommentTargetKind.SCENE,
                target_id=args.scene_id,
                body=f"[MCP prose patch suggestion (key {call.caller.key.id})] {args.reason}",
                quote=args.quote,
            )
            from backend.adapters.system import uuid7
            from backend.domain.comments import InlinePatch, PatchStatus

            patch = InlinePatch(
                workspace_id=ws,
                project_id=prj,
                id=f"pch_{uuid7()}",
                comment_id=comment.id,
                target_kind=CommentTargetKind.SCENE,
                target_id=args.scene_id,
                target_field="",
                anchor=TextAnchor(
                    version_id=comment.anchor.version_id,
                    start=comment.anchor.start,
                    end=comment.anchor.end,
                    quote=args.quote,
                    prefix=comment.anchor.prefix,
                    suffix=comment.anchor.suffix,
                ),
                replacement=args.replacement,
                reason=args.reason,
                status=PatchStatus.PROPOSED,
            )
            await call.container.comment_store.save_patch(patch)
        return {
            "story": prj,
            "comment_id": comment.id,
            "patch_id": patch.id,
            "status": patch.status.value,
        }

    # ------------------------------ STUDIO_WRITE (7 tools)

    async def save_scene_text(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.STUDIO_WRITE)
        args: _SaveSceneTextArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
            state = await call.container.studio_service.save(
                scope,
                ws,
                prj,
                args.scene_id,
                content=args.content,
                base_version_id=args.base_version_id,
            )
        return {
            "story": prj,
            "scene_id": args.scene_id,
            "version_id": state.current.id if state.current else None,
            "words": len(args.content.split()),
        }

    async def add_inline_comment(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.STUDIO_WRITE)
        args: _AddCommentArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
            comment = await call.container.comment_service.create_comment(
                scope,
                ws,
                prj,
                target_kind=_comment_target(args.target_kind),
                target_id=args.target_id,
                body=args.body,
                quote=args.quote,
                comment_kind=CommentKind(args.comment_kind),
                origin_target_kind=(
                    _comment_target(args.origin_target_kind) if args.origin_target_kind else None
                ),
                origin_target_id=args.origin_target_id,
            )
        return {
            "story": prj,
            "comment_id": comment.id,
            "comment_kind": comment.comment_kind.value,
            "status": comment.status.value,
        }

    async def resolve_inline_comment(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.STUDIO_WRITE)
        args: _ResolveCommentArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        from backend.domain.comments import CommentStatus

        async with line_fn(call, scope):
            updated = await call.container.comment_service.set_status(
                scope, ws, prj, args.comment_id, CommentStatus(args.status)
            )
        return {"story": prj, "comment_id": updated.id, "status": updated.status.value}

    async def upsert_beat_sheet(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.STUDIO_WRITE)
        args: _UpsertBeatSheetArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        parsed_beats = [
            SceneBeat.from_dict(
                {**b, "text": b.get("text") or b.get("summary") or ""}, fallback_id=f"beat_{idx}"
            )
            for idx, b in enumerate(args.beats, start=1)
        ]
        async with line_fn(call, scope):
            sheet = await call.container.beat_sheet_service.save_sheet(
                scope,
                ws,
                prj,
                args.scene_id,
                opening_bridge=args.opening_bridge,
                beats=parsed_beats,
                show_details=args.show_details,
                keep_silent=args.keep_silent,
            )
        return {
            "story": prj,
            "scene_id": args.scene_id,
            "sheet_id": sheet.id,
            "beats": len(sheet.beats),
        }

    async def upsert_character_voice(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.STUDIO_WRITE)
        args: _UpsertCharacterVoiceArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
            profile = await call.container.character_voice_service.save_voice(
                scope,
                ws,
                prj,
                args.entity_id,
                speech_rules=SpeechRules.from_dict(args.speech_rules),
            )
        return {
            "story": prj,
            "entity_id": args.entity_id,
            "profile_id": profile.id,
            "speech_rules": profile.speech_rules.as_dict(),
        }

    async def manage_voice_sample(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.STUDIO_WRITE)
        args: _ManageVoiceSampleArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        svc = call.container.character_voice_service
        async with line_fn(call, scope):
            if args.action == "add":
                sample = await svc.add_sample(
                    scope,
                    ws,
                    prj,
                    args.entity_id,
                    line=args.line,
                    register_tag=args.register_tag,
                    note=args.note,
                    origin=SampleOrigin.AUTHOR,
                )
                return {"story": prj, "sample_id": sample.id, "status": sample.status.value}
            if not args.sample_id:
                raise ValidationError("sample_id is required for this action.")
            bundle = await svc.get_voice(scope, ws, prj, args.entity_id)
            if not any(
                sample.id == args.sample_id and sample.branch_id == bundle.branch_id
                for sample in bundle.samples
            ):
                raise NotFoundError("That voice sample was not found.")
            if args.action == "delete":
                await svc.delete_sample(scope, ws, prj, args.sample_id)
                return {"story": prj, "sample_id": args.sample_id, "deleted": True}
            updated = await svc.update_sample(
                scope,
                ws,
                prj,
                args.sample_id,
                pinned=(
                    True if args.action == "pin" else False if args.action == "unpin" else None
                ),
                status=(
                    SampleStatus.KEPT
                    if args.action == "keep"
                    else SampleStatus.DISCARDED
                    if args.action == "discard"
                    else None
                ),
            )
            return {
                "story": prj,
                "sample_id": updated.id,
                "status": updated.status.value,
                "pinned": updated.pinned,
            }

    async def harvest_voice_samples(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.STUDIO_WRITE)
        args: _HarvestVoiceSamplesArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
            harvested = await call.container.character_voice_service.harvest_samples(
                scope, ws, prj, args.entity_id, limit=args.limit
            )
        return {
            "story": prj,
            "entity_id": args.entity_id,
            "harvested_count": len(harvested),
            "samples": [asdict(s) for s in harvested],
        }

    # ------------------------------ RESEARCH_AND_JOBS (16 tools)

    async def web_research_search(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.RESEARCH_AND_JOBS)
        args: _WebSearchArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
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

    async def web_research_fetch(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.RESEARCH_AND_JOBS)
        args: _WebFetchArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        page = await call.container.research_service.fetch_page(scope, ws, prj, args.url)
        return {
            "story": prj,
            "url": page.url,
            "title": page.title,
            "excerpt": page.fenced_excerpt,
            "truncated": page.truncated,
        }

    async def save_research_note(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.RESEARCH_AND_JOBS)
        args: _SaveResearchNoteArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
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

    async def run_world_research_dossier(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.RESEARCH_AND_JOBS)
        args: _RunWorldDossierArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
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
        await _emit_progress(
            call, 10, 100, f"Queued world research job {job.id} for dossier {dossier.id}"
        )
        return {
            "story": prj,
            "dossier_id": dossier.id,
            "job_id": job.id,
            "status": job.status.value,
            "anchor_query": dossier.anchor_query,
        }

    async def seed_world_dossier_to_review(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.RESEARCH_AND_JOBS)
        args: _SeedWorldDossierArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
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

    async def draft_scene(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.RESEARCH_AND_JOBS)
        args: _DraftSceneArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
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
        await _emit_progress(call, 10, 100, f"Queued scene draft job {job.id}")
        return {
            "story": prj,
            "scene_id": args.scene_id,
            "job_id": job.id,
            "status": job.status.value,
        }

    async def generate_beat_sheet(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.RESEARCH_AND_JOBS)
        args: _GenerateBeatSheetArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        await _emit_progress(call, 25, 100, "Generating scene beat sheet")
        async with line_fn(call, scope):
            outcome = await call.container.beat_sheet_service.generate_sheet(
                scope,
                ws,
                prj,
                args.scene_id,
                direction=args.direction,
                confirmed_tokens=args.confirmed_tokens,
            )
            sheet = outcome.sheet
        await _emit_progress(call, 100, 100, "Beat sheet ready")
        return {
            "story": prj,
            "scene_id": args.scene_id,
            "sheet_id": sheet.id,
            "beats": [b.as_dict() for b in sheet.beats],
        }

    async def polish_scene_voices(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.RESEARCH_AND_JOBS)
        args: _PolishVoicesArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        await _emit_progress(call, 25, 100, "Polishing character voices")
        async with line_fn(call, scope):
            result = await call.container.character_voice_service.polish_scene_voices(
                scope,
                ws,
                prj,
                args.scene_id,
                confirmed_tokens=args.confirmed_tokens,
            )
        await _emit_progress(call, 100, 100, "Voice polish finished")
        return {
            "story": prj,
            "scene_id": args.scene_id,
            "mode": args.mode,
            "result": result if isinstance(result, dict) else asdict(result),
        }

    async def audition_character_voice(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.RESEARCH_AND_JOBS)
        args: _AuditionVoiceArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
            candidates = await call.container.character_voice_service.run_audition(
                scope,
                ws,
                prj,
                args.entity_id,
                situation=args.situation,
                partner_entity_id=args.partner_entity_id,
                count=args.count,
                confirmed_tokens=args.confirmed_tokens,
            )
        return {
            "story": prj,
            "entity_id": args.entity_id,
            "samples": [
                {"id": s.id, "line": s.line, "status": s.status.value} for s in candidates.samples
            ],
        }

    async def run_deep_audit(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.RESEARCH_AND_JOBS)
        args: _DeepAuditArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
            job = await call.container.studio_service.start_review(
                scope,
                ws,
                prj,
                args.scene_id,
                passes=args.passes or None,
                confirmed_tokens=args.confirmed_tokens,
            )
        await _emit_progress(call, 10, 100, f"Queued review audit job {job.id}")
        return {
            "story": prj,
            "scene_id": args.scene_id,
            "job_id": job.id,
            "status": job.status.value,
        }

    async def run_subagent_audit(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.RESEARCH_AND_JOBS)
        args: _SubagentAuditArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        if call.container.subagent_audit is None:
            raise CapabilityUnavailableError("Subagent audits are unavailable.")
        from backend.domain.subagent_bundles import ReviewDimension

        dims = [ReviewDimension(d) for d in args.dimensions] if args.dimensions else None
        async with line_fn(call, scope):
            job, plan = await call.container.subagent_audit.start(
                scope,
                ws,
                prj,
                scene_ids=args.scene_ids or None,
                dimensions=dims,
                post_inline_comments=args.post_inline_comments,
                confirmed_tokens=args.confirmed_tokens,
            )
        await _emit_progress(call, 10, 100, f"Queued subagent audit job {job.id}")
        return {
            "story": prj,
            "job_id": job.id,
            "status": job.status.value,
            "bundles": len(plan.bundles),
        }

    async def run_readback_extract(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.RESEARCH_AND_JOBS)
        args: _ReadbackExtractArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
            job = await call.container.scene_reading.start(
                scope, ws, prj, args.scene_id, confirmed_tokens=args.confirmed_tokens
            )
        await _emit_progress(call, 10, 100, f"Queued scene read-back job {job.id}")
        return {
            "story": prj,
            "scene_id": args.scene_id,
            "job_id": job.id,
            "status": job.status.value,
        }

    async def run_beta_reader(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.RESEARCH_AND_JOBS)
        args: _RunBetaReaderArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
            run, job = await call.container.beta_reader_service.start_run(
                scope,
                ws,
                prj,
                scope_kind=args.scope_kind,
                scope_id=args.scope_id,
                lens=args.lens,
                custom_lens=args.custom_lens,
                confirmed_tokens=args.confirmed_tokens,
            )
        await _emit_progress(call, 10, 100, f"Queued beta reader job {job.id} for run {run.id}")
        return {"story": prj, "run_id": run.id, "job_id": job.id, "status": job.status.value}

    async def run_what_if_agent(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.RESEARCH_AND_JOBS)
        args: _RunWhatIfAgentArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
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
        await _emit_progress(call, 10, 100, f"Queued what-if sandbox job {job.id}")
        return {
            "story": prj,
            "branch_id": branch.id,
            "job_id": job.id,
            "status": job.status.value,
        }

    async def generate_visual_draft(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.RESEARCH_AND_JOBS)
        args: _GenerateVisualDraftArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
            job, manifest = await call.container.visual_service.start_generate(
                scope,
                ws,
                prj,
                target_kind=args.target_kind,
                target_id=args.target_id,
                task=args.task,
                extra_prompt=args.extra_prompt,
            )
        await _emit_progress(call, 10, 100, f"Queued visual draft job {job.id}")
        return {
            "story": prj,
            "target_id": manifest.target_id,
            "job_id": job.id,
            "status": job.status.value,
        }

    async def cancel_job(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.RESEARCH_AND_JOBS)
        args: _JobIdArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
            await call.container.studio_service.job_in_branch(scope, ws, prj, args.job_id)
            job = await call.container.studio_service.cancel(scope, ws, prj, args.job_id)
        return {"story": prj, "job_id": job.id, "status": job.status.value}

    # ------------------------------ MANAGE_PROJECTS (4 tools)

    async def create_story(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.MANAGE_PROJECTS)
        args: _CreateStoryArgs = call.arguments
        if call.caller.key.project_id is not None:
            raise ForbiddenError("A single-story access key cannot create new stories.")
        scope = call.caller.scope(None, call.correlation_id)
        ws = scope.workspace_id or ""
        project = await call.container.tenancy_service.create_project(
            scope, ws, slug=args.slug, name=args.name
        )
        return {"id": project.id, "name": project.name, "slug": project.slug}

    async def create_what_if(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.MANAGE_PROJECTS)
        args: _CreateWhatIfArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        branch = await call.container.what_if_service.start(
            scope, ws, prj, name=args.name, description=args.description
        )
        return {
            "story": prj,
            "branch_id": branch.id,
            "name": branch.name,
            "fork_revision": branch.fork_revision,
        }

    async def compare_what_if(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.MANAGE_PROJECTS)
        args: _CompareWhatIfArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_READ)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        diff = await call.container.what_if_service.compare(scope, ws, prj, args.branch_id)
        return {
            "story": prj,
            "branch_id": args.branch_id,
            "changes": len(diff.in_what_if),
            "summary": diff.branch.name,
            "conflicts": len(diff.conflicts),
        }

    async def compile_manuscript(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.MANAGE_PROJECTS)
        args: _CompileManuscriptArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_READ)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        async with line_fn(call, scope):
            compiled = await call.container.manuscript_service.compile(
                scope,
                ws,
                prj,
                grouping=args.grouping,
                tk_mode="keep",
                title=args.title,
                author_name=args.author_name,
            )
            data, media_type, filename = await call.container.manuscript_service.export(
                scope,
                ws,
                prj,
                export_format=args.format,
                grouping=args.grouping,
                tk_mode=args.tk_mode,
                title=args.title,
                author_name=args.author_name,
            )
        if args.format in ("markdown", "latex"):
            return {
                "story": prj,
                "format": args.format,
                "filename": filename,
                "media_type": media_type,
                "content": data.decode("utf-8", errors="replace"),
                "tk_count": compiled.tk_count,
                "words": compiled.total_words,
            }
        return {
            "story": prj,
            "format": args.format,
            "filename": filename,
            "media_type": media_type,
            "content_base64": base64.b64encode(data).decode("ascii"),
            "byte_length": len(data),
            "tk_count": compiled.tk_count,
            "words": compiled.total_words,
        }

    # ------------------------------ COMMIT_CANON (3 owner-only tools — full MutationService + journal provenance!)

    async def review_proposal(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.COMMIT_CANON)
        args: _ReviewProposalArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
        mutations = call.container.mutation_service
        key_id = call.caller.key.id
        note = f"reviewed via MCP access key {key_id}" + (
            f": {args.note.strip()}" if args.note.strip() else ""
        )
        async with line_fn(call, scope):
            if args.operation_decisions:
                await mutations.decide_operations(
                    scope,
                    args.proposal_id,
                    [
                        (dec.ordinal, dec.decision.value, dec.note or note)
                        for dec in args.operation_decisions
                    ],
                )
            if args.decision == "approve":
                await mutations.approve(
                    scope,
                    args.proposal_id,
                    note=note,
                    machine_approved=True,
                    approved_by_key_id=key_id,
                )
            else:
                await mutations.reject(
                    scope,
                    args.proposal_id,
                    note=note,
                    machine_approved=True,
                    approved_by_key_id=key_id,
                )
            review = await mutations.review(scope, args.proposal_id)
        return {
            "story": scope.project_id,
            "proposal_id": args.proposal_id,
            "status": review.mutation.status.value,
            "machine_approved": True,
            "approved_by_key_id": key_id,
        }

    async def commit_proposal(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.COMMIT_CANON)
        args: _CommitProposalArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
        mutations = call.container.mutation_service
        key_id = call.caller.key.id
        note = f"approved and committed via MCP access key {key_id}" + (
            f": {args.note.strip()}" if args.note.strip() else ""
        )
        async with line_fn(call, scope):
            review = await mutations.review(scope, args.proposal_id)
            if args.approve_if_pending and review.mutation.status.value in (
                "draft",
                "needs_review",
            ):
                await mutations.approve(
                    scope,
                    args.proposal_id,
                    note=note,
                    machine_approved=True,
                    approved_by_key_id=key_id,
                )
            committed = await mutations.commit(scope, args.proposal_id)
        return {
            "story": scope.project_id,
            "proposal_id": args.proposal_id,
            "commit_id": committed.commit_id,
            "revision": committed.revision,
            "machine_approved": True,
            "approved_by_key_id": key_id,
        }

    async def revert_commit(call: Any) -> dict[str, Any]:
        await _require(call, AccessKeyScope.COMMIT_CANON)
        args: _RevertCommitArgs = call.arguments
        scope = await story_fn(call, Permission.PROJECT_WRITE)
        ws, prj = scope.workspace_id or "", scope.project_id or ""
        history = call.container.canon_history_service
        mutations = call.container.mutation_service
        key_id = call.caller.key.id
        note = f"reverted via MCP access key {key_id}" + (
            f": {args.note.strip()}" if args.note.strip() else ""
        )
        async with line_fn(call, scope):
            proposal = await history.propose_revert(
                scope,
                ws,
                prj,
                from_revision=args.from_revision,
                to_revision=args.to_revision,
            )
            if proposal.conflicts:
                raise ValidationError(
                    "Revert blocked by intervening conflicts: " + "; ".join(proposal.conflicts)
                )
            if not proposal.operations:
                raise ValidationError("Nothing to revert in that revision range.")
            branch = await call.container.journal.working_branch(workspace_id=ws, project_id=prj)
            head = await call.container.canon_repository.get_head(
                workspace_id=ws, project_id=prj, branch_id=branch.id
            )
            ops = [parse_operation(op) for op in proposal.operations]
            mutation = await mutations.create_draft(
                scope,
                workspace_id=ws,
                project_id=prj,
                operations=ops,
                expected_head=head,
                intent=MutationIntent.REVERT.value,
            )
            await mutations.approve(
                scope,
                mutation.id,
                note=note,
                machine_approved=True,
                approved_by_key_id=key_id,
            )
            committed = await mutations.commit(scope, mutation.id)
        return {
            "story": prj,
            "mutation_id": mutation.id,
            "commit_id": committed.commit_id,
            "revision": committed.revision,
            "machine_approved": True,
            "approved_by_key_id": key_id,
        }

    R = AccessKeyScope.READ_ONLY
    S = AccessKeyScope.SUGGEST_CANON
    W = AccessKeyScope.STUDIO_WRITE
    J = AccessKeyScope.RESEARCH_AND_JOBS
    M = AccessKeyScope.MANAGE_PROJECTS
    C = AccessKeyScope.COMMIT_CANON

    return (
        # Read-only (19)
        tool_cls(
            "get_scene_context",
            "Get scene context",
            "Explainable POV-safe context pack for drafting a scene.",
            _SceneIdArgs,
            get_scene_context,
            scope=R,
        ),
        tool_cls(
            "search_passages",
            "Search passages",
            "Search across the author's saved texts and scenes.",
            _SearchPassagesArgs,
            search_passages,
            scope=R,
        ),
        tool_cls(
            "list_rules",
            "List story rules",
            "List story continuity rules.",
            _ScopedStoryArgs,
            list_rules,
            scope=R,
        ),
        tool_cls(
            "run_checks",
            "Run deterministic checks",
            "Run deterministic timeline, travel, and state continuity checks.",
            _RunChecksArgs,
            run_checks,
            scope=R,
        ),
        tool_cls(
            "impact_preview",
            "Preview change impact",
            "Preview downstream story impact of a proposal or entry.",
            _ImpactPreviewArgs,
            impact_preview,
            scope=R,
        ),
        tool_cls(
            "list_comments",
            "List inline comments",
            "List open or resolved inline comments and ripple notes.",
            _ListCommentsArgs,
            list_comments,
            scope=R,
        ),
        tool_cls(
            "get_revision_inbox",
            "Get revision inbox",
            "Inspect [TK] markers, ripple notes, open comments, and unaddressed findings.",
            _ScopedStoryArgs,
            get_revision_inbox,
            scope=R,
        ),
        tool_cls(
            "get_pacing",
            "Get pacing report",
            "Inspect scene word counts, POV distribution, and structural pacing.",
            _ScopedStoryArgs,
            get_pacing,
            scope=R,
        ),
        tool_cls(
            "list_what_ifs",
            "List what-if branches",
            "List all alternate what-if branches for a story.",
            _ScopedStoryArgs,
            list_what_ifs,
            scope=R,
        ),
        tool_cls(
            "list_research_notes",
            "List research notes",
            "List saved web research citations and excerpts.",
            _ListLimitArgs,
            list_research_notes,
            scope=R,
        ),
        tool_cls(
            "get_world_dossier",
            "Get world research dossier",
            "List or read a Real-World Research & Parallel Worldbuilding dossier.",
            _WorldDossierArgs,
            get_world_dossier,
            scope=R,
        ),
        tool_cls(
            "get_parallel_map",
            "Get real-to-fictional parallel map",
            "Read the Real<->Fictional Mapping Ledger for a story.",
            _WorldDossierArgs,
            get_parallel_map,
            scope=R,
        ),
        tool_cls(
            "get_character_voice",
            "Get character voice profile",
            "Read a character's voice rules and dialogue speech samples.",
            _CharacterVoiceArgs,
            get_character_voice,
            scope=R,
        ),
        tool_cls(
            "get_beat_sheet",
            "Get scene beat sheet",
            "Read the editable beat sheet for a scene.",
            _SceneIdArgs,
            get_beat_sheet,
            scope=R,
        ),
        tool_cls(
            "list_beta_runs",
            "List beta reader runs",
            "List simulated spoiler-free beta reader runs.",
            _ListLimitArgs,
            list_beta_runs,
            scope=R,
        ),
        tool_cls(
            "get_beta_run",
            "Get beta reader run",
            "Read scene-by-scene reactions and final takeaway report for a beta reader run.",
            _BetaRunArgs,
            get_beta_run,
            scope=R,
        ),
        tool_cls(
            "list_visuals_and_loras",
            "List visual style, drafts, and LoRAs",
            "Inspect visual style, image drafts, and trained LoRA adapters.",
            _ScopedStoryArgs,
            list_visuals_and_loras,
            scope=R,
        ),
        tool_cls(
            "list_jobs",
            "List background jobs",
            "List recent and active background jobs for a story.",
            _ListLimitArgs,
            list_jobs,
            scope=R,
        ),
        tool_cls(
            "get_job_status",
            "Get background job status",
            "Check status, progress, and result of a durable background job.",
            _JobIdArgs,
            get_job_status,
            scope=R,
        ),
        # Suggest canon (1)
        tool_cls(
            "propose_prose_patch",
            "Propose prose patch",
            "Propose an anchored surgical prose patch on a scene for author review.",
            _ProposePatchArgs,
            propose_prose_patch,
            writes=True,
            scope=S,
        ),
        # Studio write (7)
        tool_cls(
            "save_scene_text",
            "Save scene text",
            "Save a new scene draft version in the Studio.",
            _SaveSceneTextArgs,
            save_scene_text,
            writes=True,
            scope=W,
        ),
        tool_cls(
            "add_inline_comment",
            "Add inline comment or ripple note",
            "Add an inline comment or revision ripple note.",
            _AddCommentArgs,
            add_inline_comment,
            writes=True,
            scope=W,
        ),
        tool_cls(
            "resolve_inline_comment",
            "Resolve inline comment",
            "Resolve or reopen an inline comment or ripple note.",
            _ResolveCommentArgs,
            resolve_inline_comment,
            writes=True,
            scope=W,
        ),
        tool_cls(
            "upsert_beat_sheet",
            "Save scene beat sheet",
            "Create or update a scene's ordered beat sheet.",
            _UpsertBeatSheetArgs,
            upsert_beat_sheet,
            writes=True,
            scope=W,
        ),
        tool_cls(
            "upsert_character_voice",
            "Save character voice profile",
            "Create or update a character's speech rules and voice profile.",
            _UpsertCharacterVoiceArgs,
            upsert_character_voice,
            writes=True,
            scope=W,
        ),
        tool_cls(
            "manage_voice_sample",
            "Manage character speech sample",
            "Add, pin, keep, discard, or delete a character speech sample.",
            _ManageVoiceSampleArgs,
            manage_voice_sample,
            writes=True,
            scope=W,
        ),
        tool_cls(
            "harvest_voice_samples",
            "Harvest character voice samples",
            "Extract candidate dialogue lines for a character from written scenes (zero model tokens).",
            _HarvestVoiceSamplesArgs,
            harvest_voice_samples,
            writes=True,
            scope=W,
        ),
        # Research & jobs (16)
        tool_cls(
            "web_research_search",
            "Web research search",
            "Run opt-in BYOK web search for worldbuilding research.",
            _WebSearchArgs,
            web_research_search,
            writes=True,
            scope=J,
        ),
        tool_cls(
            "web_research_fetch",
            "Fetch web page excerpt",
            "Fetch an SSRF-guarded public web page excerpt for research.",
            _WebFetchArgs,
            web_research_fetch,
            writes=True,
            scope=J,
        ),
        tool_cls(
            "save_research_note",
            "Save research note",
            "Save a cited web research excerpt to the story.",
            _SaveResearchNoteArgs,
            save_research_note,
            writes=True,
            scope=J,
        ),
        tool_cls(
            "run_world_research_dossier",
            "Run world research dossier job",
            "Start a durable background job researching a real-world anchor or parallel drill-down.",
            _RunWorldDossierArgs,
            run_world_research_dossier,
            writes=True,
            scope=J,
            streams_progress=True,
        ),
        tool_cls(
            "seed_world_dossier_to_review",
            "Seed world dossier to review",
            "Turn a curated World Dossier into a VIA_WEB review proposal and parallel mapping ledger.",
            _SeedWorldDossierArgs,
            seed_world_dossier_to_review,
            writes=True,
            scope=J,
        ),
        tool_cls(
            "draft_scene",
            "Draft or continue a scene",
            "Start a durable background scene drafting job (whole scene or incremental continue).",
            _DraftSceneArgs,
            draft_scene,
            writes=True,
            scope=J,
            streams_progress=True,
        ),
        tool_cls(
            "generate_beat_sheet",
            "Generate scene beat sheet",
            "Draft a structured beat sheet for a scene using the assistant.",
            _GenerateBeatSheetArgs,
            generate_beat_sheet,
            writes=True,
            scope=J,
            streams_progress=True,
        ),
        tool_cls(
            "polish_scene_voices",
            "Polish scene character voices",
            "Run a dialogue voice polish pass (rewrite or surgical inline patches).",
            _PolishVoicesArgs,
            polish_scene_voices,
            writes=True,
            scope=J,
            streams_progress=True,
        ),
        tool_cls(
            "audition_character_voice",
            "Audition character voice",
            "Generate situational or 2-character banter audition speech samples.",
            _AuditionVoiceArgs,
            audition_character_voice,
            writes=True,
            scope=J,
        ),
        tool_cls(
            "run_deep_audit",
            "Run scene review passes",
            "Start a durable background continuity/voice review job for a scene.",
            _DeepAuditArgs,
            run_deep_audit,
            writes=True,
            scope=J,
            streams_progress=True,
        ),
        tool_cls(
            "run_subagent_audit",
            "Run parallel subagent audit",
            "Start a parallel read-only subagent continuity audit with independent falsifier pass.",
            _SubagentAuditArgs,
            run_subagent_audit,
            writes=True,
            scope=J,
            streams_progress=True,
        ),
        tool_cls(
            "run_readback_extract",
            "Run scene read-back extraction",
            "Start a durable background job reading written scene prose back into canon proposals.",
            _ReadbackExtractArgs,
            run_readback_extract,
            writes=True,
            scope=J,
            streams_progress=True,
        ),
        tool_cls(
            "run_beta_reader",
            "Run spoiler-free beta reader",
            "Start a durable background spoiler-free simulated beta reader job.",
            _RunBetaReaderArgs,
            run_beta_reader,
            writes=True,
            scope=J,
            streams_progress=True,
        ),
        tool_cls(
            "run_what_if_agent",
            "Run isolated what-if sandbox agent",
            "Fork a What-If branch and run a bounded sandbox exploration job.",
            _RunWhatIfAgentArgs,
            run_what_if_agent,
            writes=True,
            scope=J,
            streams_progress=True,
        ),
        tool_cls(
            "generate_visual_draft",
            "Generate canon-grounded visual draft",
            "Queue a canon-grounded image draft job through the visual pipeline.",
            _GenerateVisualDraftArgs,
            generate_visual_draft,
            writes=True,
            scope=J,
            streams_progress=True,
        ),
        tool_cls(
            "cancel_job",
            "Cancel background job",
            "Cancel a queued or running background job.",
            _JobIdArgs,
            cancel_job,
            writes=True,
            scope=J,
        ),
        # Manage projects (4)
        tool_cls(
            "create_story",
            "Create story",
            "Create a new story project in this workspace.",
            _CreateStoryArgs,
            create_story,
            writes=True,
            scope=M,
        ),
        tool_cls(
            "create_what_if",
            "Create what-if branch",
            "Fork a new alternate What-If branch from the current canon revision.",
            _CreateWhatIfArgs,
            create_what_if,
            writes=True,
            scope=M,
        ),
        tool_cls(
            "compare_what_if",
            "Compare what-if branch",
            "Compare a What-If branch against the main story.",
            _CompareWhatIfArgs,
            compare_what_if,
            writes=False,
            scope=M,
        ),
        tool_cls(
            "compile_manuscript",
            "Compile and export manuscript",
            "Compile and export the manuscript in Markdown, DOCX, EPUB 3, or LaTeX.",
            _CompileManuscriptArgs,
            compile_manuscript,
            writes=False,
            scope=M,
        ),
        # Commit canon — Owner-only, 30-day max TTL, full MutationService + validator + journal provenance (3)
        tool_cls(
            "review_proposal",
            "Review canon proposal",
            "Approve or reject a canon proposal (owner-only commit_canon scope; recorded with machine_approved provenance).",
            _ReviewProposalArgs,
            review_proposal,
            writes=True,
            scope=C,
        ),
        tool_cls(
            "commit_proposal",
            "Commit canon proposal",
            "Commit an approved canon proposal through PostgreSQL validation and immutable journal (owner-only commit_canon scope).",
            _CommitProposalArgs,
            commit_proposal,
            writes=True,
            scope=C,
        ),
        tool_cls(
            "revert_commit",
            "Revert canon commit",
            "Revert a committed canon revision range via a compensating reviewed commit (owner-only commit_canon scope).",
            _RevertCommitArgs,
            revert_commit,
            writes=True,
            scope=C,
        ),
    )


__all__ = ["build_extended_tools"]
