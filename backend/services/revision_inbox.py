"""Unified Revision Inbox aggregating ``[TK]`` markers, Ripple Notes, and Inline Comments (ADR-031, WRT-003)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from backend.domain.comments import CommentKind, CommentStatus, CommentTargetKind, InlineComment
from backend.domain.identity import AccessScope
from backend.domain.tenancy import Permission
from backend.domain.tk_markers import scan_tk_markers
from backend.services.story_scenes import load_reading_order_scenes

InboxStatusFilter = Literal["open", "resolved", "all"]
InboxKindFilter = Literal["all", "tk", "ripple", "comment"]


@dataclass(frozen=True)
class TkInboxItem:
    id: str
    plan_id: str
    scene_number: int
    scene_title: str
    source_id: str
    version_id: str
    start: int
    end: int
    line_number: int
    raw: str
    note: str
    snippet: str


@dataclass(frozen=True)
class CommentInboxItem:
    id: str
    comment_kind: CommentKind
    status: CommentStatus
    target_kind: CommentTargetKind
    target_id: str
    target_label: str
    scene_number: int | None
    origin_target_kind: CommentTargetKind | None
    origin_target_id: str | None
    origin_label: str | None
    body: str
    quote: str
    start: int
    end: int
    reply_count: int
    open_patch_count: int
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class RevisionInboxReport:
    branch_id: str | None
    tk_count: int
    open_ripple_count: int
    open_comment_count: int
    resolved_count: int
    tk_markers: tuple[TkInboxItem, ...] = field(default_factory=tuple)
    ripple_notes: tuple[CommentInboxItem, ...] = field(default_factory=tuple)
    comments: tuple[CommentInboxItem, ...] = field(default_factory=tuple)


class RevisionInboxService:
    """Zero-token book-wide Revision Inbox combining [TK] markers, ripples, and comments."""

    def __init__(
        self,
        *,
        reader: Any,
        journal: Any,
        studio_store: Any,
        sources: Any,
        comment_store: Any,
        tenancy: Any = None,
        local_mode: bool = False,
    ) -> None:
        self._reader = reader
        self._journal = journal
        self._studio_store = studio_store
        self._sources = sources
        self._comment_store = comment_store
        self._tenancy = tenancy
        self._local_mode = local_mode

    async def _authorize(
        self, scope: AccessScope, workspace_id: str, project_id: str, permission: Permission
    ) -> None:
        if self._local_mode or self._tenancy is None:
            return
        await self._tenancy.require_project(scope, workspace_id, project_id, permission)

    async def inbox(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        status: InboxStatusFilter = "open",
        kind: InboxKindFilter = "all",
    ) -> RevisionInboxReport:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        loaded = await load_reading_order_scenes(
            reader=self._reader,
            journal=self._journal,
            studio_store=self._studio_store,
            sources=self._sources,
            workspace_id=workspace_id,
            project_id=project_id,
        )
        branch_id = loaded.branch_id
        plan_by_id = loaded.items_by_id
        scene_index = {sc.item.id: sc.scene_number for sc in loaded.scenes}

        tk_items: list[TkInboxItem] = []
        for sc in loaded.scenes:
            if sc.source_id is None or sc.version is None:
                continue
            for m_idx, marker in enumerate(scan_tk_markers(sc.raw_content), start=1):
                tk_items.append(
                    TkInboxItem(
                        id=f"tk:{sc.item.id}:{marker.start}:{m_idx}",
                        plan_id=sc.item.id,
                        scene_number=sc.scene_number,
                        scene_title=sc.item.title,
                        source_id=sc.source_id,
                        version_id=sc.version.id,
                        start=marker.start,
                        end=marker.end,
                        line_number=marker.line_number,
                        raw=marker.raw,
                        note=marker.note,
                        snippet=marker.snippet,
                    )
                )

        all_comments: list[InlineComment] = await self._comment_store.list_comments(
            workspace_id, project_id, branch_id=branch_id
        )
        open_ripple_count = sum(
            1
            for c in all_comments
            if c.comment_kind is CommentKind.RIPPLE and c.status is CommentStatus.OPEN
        )
        open_comment_count = sum(
            1
            for c in all_comments
            if c.comment_kind is CommentKind.NOTE and c.status is CommentStatus.OPEN
        )
        resolved_count = sum(1 for c in all_comments if c.status is CommentStatus.RESOLVED)

        if kind == "tk":
            return RevisionInboxReport(
                branch_id=branch_id,
                tk_count=len(tk_items),
                open_ripple_count=open_ripple_count,
                open_comment_count=open_comment_count,
                resolved_count=resolved_count,
                tk_markers=tuple(tk_items) if status != "resolved" else (),
                ripple_notes=(),
                comments=(),
            )

        filtered_comments = [
            c
            for c in all_comments
            if (status == "all")
            or (status == "open" and c.status is CommentStatus.OPEN)
            or (status == "resolved" and c.status is CommentStatus.RESOLVED)
        ]
        if kind == "ripple":
            filtered_comments = [
                c for c in filtered_comments if c.comment_kind is CommentKind.RIPPLE
            ]
        elif kind == "comment":
            filtered_comments = [c for c in filtered_comments if c.comment_kind is CommentKind.NOTE]

        entity_names: dict[str, str] = {}
        source_titles: dict[str, str] = {}
        if filtered_comments:
            entities = await self._reader.list_entities(
                workspace_id=workspace_id,
                project_id=project_id,
                include_retired=True,
                limit=5000,
            )
            entity_names = {e.id: e.name for e in entities}
            if hasattr(self._sources, "all_texts"):
                for src in await self._sources.all_texts(workspace_id, project_id):
                    source_titles[src.id] = src.title

        counts_by_comment = await self._comment_store.reply_and_patch_counts(
            workspace_id, project_id, [c.id for c in filtered_comments]
        )

        def _label_for(tk: CommentTargetKind | None, tid: str | None) -> str | None:
            if tk is None or not tid:
                return None
            if tk in (CommentTargetKind.SCENE, CommentTargetKind.PLAN_ITEM):
                item = plan_by_id.get(tid)
                return item.title if item is not None else tid
            if tk is CommentTargetKind.ENTITY:
                return entity_names.get(tid, tid)
            if tk is CommentTargetKind.SOURCE_TEXT:
                return source_titles.get(tid, tid)
            return tid

        ripples: list[CommentInboxItem] = []
        notes: list[CommentInboxItem] = []
        for c in filtered_comments:
            reply_count, open_patches = counts_by_comment.get(c.id, (0, 0))
            s_num = (
                scene_index.get(c.target_id) if c.target_kind is CommentTargetKind.SCENE else None
            )
            entry = CommentInboxItem(
                id=c.id,
                comment_kind=c.comment_kind,
                status=c.status,
                target_kind=c.target_kind,
                target_id=c.target_id,
                target_label=_label_for(c.target_kind, c.target_id) or c.target_id,
                scene_number=s_num,
                origin_target_kind=c.origin_target_kind,
                origin_target_id=c.origin_target_id,
                origin_label=_label_for(c.origin_target_kind, c.origin_target_id),
                body=c.body,
                quote=c.anchor.quote,
                start=c.anchor.start,
                end=c.anchor.end,
                reply_count=reply_count,
                open_patch_count=open_patches,
                created_at=c.created_at,
                updated_at=c.updated_at,
            )
            if c.comment_kind is CommentKind.RIPPLE:
                ripples.append(entry)
            else:
                notes.append(entry)

        def _sort_key(item: CommentInboxItem) -> tuple[int, int, float]:
            return (
                0 if item.scene_number is not None else 1,
                item.scene_number or 0,
                -item.updated_at.timestamp(),
            )

        ripples.sort(key=_sort_key)
        notes.sort(key=_sort_key)

        return RevisionInboxReport(
            branch_id=branch_id,
            tk_count=len(tk_items),
            open_ripple_count=open_ripple_count,
            open_comment_count=open_comment_count,
            resolved_count=resolved_count,
            tk_markers=tuple(tk_items) if kind in ("all", "tk") and status != "resolved" else (),
            ripple_notes=tuple(ripples) if kind in ("all", "ripple") else (),
            comments=tuple(notes) if kind in ("all", "comment") else (),
        )


__all__ = [
    "CommentInboxItem",
    "InboxKindFilter",
    "InboxStatusFilter",
    "RevisionInboxReport",
    "RevisionInboxService",
    "TkInboxItem",
]
