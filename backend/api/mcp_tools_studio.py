"""Suggest-canon & studio-write MCP tools (ADR-033, MCP-001)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from backend.api.mcp_common import (
    BaseArgs,
    ScopedStoryArgs,
    Tool,
    ToolCall,
    require_scope,
    resolve_story,
    working_line,
)
from backend.domain.access_keys import AccessKeyScope
from backend.domain.character_voice import SampleOrigin, SampleStatus, SceneBeat, SpeechRules
from backend.domain.comments import CommentKind, CommentStatus, CommentTargetKind
from backend.domain.errors import ValidationError
from backend.domain.tenancy import Permission


class _ProposePatchArgs(ScopedStoryArgs):
    scene_id: str = Field(min_length=1, max_length=200)
    quote: str = Field(min_length=1, max_length=1000)
    replacement: str = Field(max_length=4000)
    reason: str = Field(default="Suggested prose patch", max_length=500)


class _SaveSceneTextArgs(ScopedStoryArgs):
    scene_id: str = Field(min_length=1, max_length=200)
    content: str = Field(max_length=250_000)
    base_version_id: str | None = Field(default=None, max_length=200)


class _AddCommentArgs(ScopedStoryArgs):
    target_kind: CommentTargetKind = CommentTargetKind.SCENE
    target_id: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=4000)
    quote: str = Field(default="", max_length=1000)
    comment_kind: CommentKind = CommentKind.NOTE
    origin_target_kind: CommentTargetKind | None = None
    origin_target_id: str | None = Field(default=None, max_length=200)


class _ResolveCommentArgs(ScopedStoryArgs):
    comment_id: str = Field(min_length=1, max_length=200)
    status: CommentStatus = CommentStatus.RESOLVED


class _SceneBeatArg(BaseArgs):
    id: str = Field(default="", max_length=80)
    text: str = Field(min_length=1, max_length=600)
    speaker_registers: dict[str, str] = Field(default_factory=dict)


class _UpsertBeatSheetArgs(ScopedStoryArgs):
    scene_id: str = Field(min_length=1, max_length=200)
    opening_bridge: str = Field(default="", max_length=1000)
    beats: list[_SceneBeatArg] = Field(default_factory=list, max_length=40)
    show_details: list[str] = Field(default_factory=list, max_length=20)
    keep_silent: list[str] = Field(default_factory=list, max_length=20)


class _UpsertCharacterVoiceArgs(ScopedStoryArgs):
    entity_id: str = Field(min_length=1, max_length=200)
    speech_rules: dict[str, Any] = Field(default_factory=dict)


class _ManageVoiceSampleArgs(ScopedStoryArgs):
    entity_id: str = Field(min_length=1, max_length=200)
    action: Literal["add", "pin", "unpin", "keep", "discard", "delete"] = "add"
    sample_id: str | None = Field(default=None, max_length=200)
    line: str = Field(default="", max_length=1000)
    register_tag: str = Field(default="", max_length=80)
    note: str = Field(default="", max_length=400)


class _HarvestVoiceSamplesArgs(ScopedStoryArgs):
    entity_id: str = Field(min_length=1, max_length=200)
    limit: int = Field(default=12, ge=1, le=40)


async def propose_prose_patch(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.SUGGEST_CANON)
    args = call.arguments
    assert isinstance(args, _ProposePatchArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        comment, patch = await call.container.comment_service.propose_patch(
            scope,
            ws,
            prj,
            scene_id=args.scene_id,
            quote=args.quote,
            replacement=args.replacement,
            reason=f"[MCP prose patch suggestion (key {call.caller.key.id})] {args.reason}",
        )
    return {
        "story": prj,
        "comment_id": comment.id,
        "patch_id": patch.id,
        "status": patch.status.value,
    }


async def save_scene_text(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.STUDIO_WRITE)
    args = call.arguments
    assert isinstance(args, _SaveSceneTextArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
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


async def add_inline_comment(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.STUDIO_WRITE)
    args = call.arguments
    assert isinstance(args, _AddCommentArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        comment = await call.container.comment_service.create_comment(
            scope,
            ws,
            prj,
            target_kind=args.target_kind,
            target_id=args.target_id,
            body=args.body,
            quote=args.quote,
            comment_kind=args.comment_kind,
            origin_target_kind=args.origin_target_kind,
            origin_target_id=args.origin_target_id,
        )
    return {
        "story": prj,
        "comment_id": comment.id,
        "comment_kind": comment.comment_kind.value,
        "status": comment.status.value,
    }


async def resolve_inline_comment(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.STUDIO_WRITE)
    args = call.arguments
    assert isinstance(args, _ResolveCommentArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        updated = await call.container.comment_service.set_status(
            scope, ws, prj, args.comment_id, args.status
        )
    return {"story": prj, "comment_id": updated.id, "status": updated.status.value}


async def upsert_beat_sheet(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.STUDIO_WRITE)
    args = call.arguments
    assert isinstance(args, _UpsertBeatSheetArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    parsed_beats = [
        SceneBeat(
            id=b.id.strip() or f"beat_{idx}",
            text=b.text.strip(),
            speaker_registers=dict(b.speaker_registers),
        )
        for idx, b in enumerate(args.beats, start=1)
    ]
    async with working_line(call, scope):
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


async def upsert_character_voice(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.STUDIO_WRITE)
    args = call.arguments
    assert isinstance(args, _UpsertCharacterVoiceArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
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


async def manage_voice_sample(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.STUDIO_WRITE)
    args = call.arguments
    assert isinstance(args, _ManageVoiceSampleArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    svc = call.container.character_voice_service
    async with working_line(call, scope):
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
        if args.action == "delete":
            await svc.delete_sample(scope, ws, prj, args.sample_id)
            return {"story": prj, "sample_id": args.sample_id, "deleted": True}
        updated = await svc.update_sample(
            scope,
            ws,
            prj,
            args.sample_id,
            pinned=(True if args.action == "pin" else False if args.action == "unpin" else None),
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


async def harvest_voice_samples(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.STUDIO_WRITE)
    args = call.arguments
    assert isinstance(args, _HarvestVoiceSamplesArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        harvested = await call.container.character_voice_service.harvest_samples(
            scope, ws, prj, args.entity_id, limit=args.limit
        )
    return {
        "story": prj,
        "entity_id": args.entity_id,
        "harvested_count": len(harvested),
        "samples": [
            {
                "line": s.line,
                "plan_id": s.plan_id,
                "scene_title": s.scene_title,
                "how": s.how,
                "already_saved": s.already_saved,
            }
            for s in harvested
        ],
    }


_S = AccessKeyScope.SUGGEST_CANON
_W = AccessKeyScope.STUDIO_WRITE

STUDIO_TOOLS: tuple[Tool, ...] = (
    Tool(
        "propose_prose_patch",
        "Propose prose patch",
        "Propose an anchored surgical prose patch on a scene for author review.",
        _ProposePatchArgs,
        propose_prose_patch,
        writes=True,
        scope=_S,
    ),
    Tool(
        "save_scene_text",
        "Save scene text",
        "Save a new scene draft version in the Studio.",
        _SaveSceneTextArgs,
        save_scene_text,
        writes=True,
        scope=_W,
    ),
    Tool(
        "add_inline_comment",
        "Add inline comment or ripple note",
        "Add an inline comment or revision ripple note.",
        _AddCommentArgs,
        add_inline_comment,
        writes=True,
        scope=_W,
    ),
    Tool(
        "resolve_inline_comment",
        "Resolve inline comment",
        "Resolve or reopen an inline comment or ripple note.",
        _ResolveCommentArgs,
        resolve_inline_comment,
        writes=True,
        scope=_W,
    ),
    Tool(
        "upsert_beat_sheet",
        "Save scene beat sheet",
        "Create or update a scene's ordered beat sheet.",
        _UpsertBeatSheetArgs,
        upsert_beat_sheet,
        writes=True,
        scope=_W,
    ),
    Tool(
        "upsert_character_voice",
        "Save character voice profile",
        "Create or update a character's speech rules and voice profile.",
        _UpsertCharacterVoiceArgs,
        upsert_character_voice,
        writes=True,
        scope=_W,
    ),
    Tool(
        "manage_voice_sample",
        "Manage character speech sample",
        "Add, pin, keep, discard, or delete a character speech sample.",
        _ManageVoiceSampleArgs,
        manage_voice_sample,
        writes=True,
        scope=_W,
    ),
    Tool(
        "harvest_voice_samples",
        "Harvest character voice samples",
        "Extract candidate dialogue lines for a character from written scenes (zero model tokens).",
        _HarvestVoiceSamplesArgs,
        harvest_voice_samples,
        writes=True,
        scope=_W,
    ),
)

__all__ = ["STUDIO_TOOLS"]
