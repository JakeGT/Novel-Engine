"""HTTP endpoint for the book-wide Revision Inbox ([TK], Ripple Notes, Inline Comments) (ADR-031, WRT-003)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from backend.api.auth import get_project_scope
from backend.api.dependencies import get_container
from backend.container import Container
from backend.domain.identity import AccessScope
from backend.services.revision_inbox import (
    CommentInboxItem,
    RevisionInboxService,
    TkInboxItem,
)

router = APIRouter(prefix="/projects/{project_id}", tags=["revision-inbox"])


def get_revision_inbox_service(
    container: Container = Depends(get_container),
) -> RevisionInboxService:
    return container.revision_inbox_service  # type: ignore[no-any-return]


class TkInboxItemModel(BaseModel):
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


class CommentInboxItemModel(BaseModel):
    id: str
    comment_kind: str
    status: str
    target_kind: str
    target_id: str
    target_label: str
    scene_number: int | None = None
    origin_target_kind: str | None = None
    origin_target_id: str | None = None
    origin_label: str | None = None
    body: str
    quote: str = ""
    start: int = 0
    end: int = 0
    reply_count: int = 0
    open_patch_count: int = 0
    created_at: datetime
    updated_at: datetime


class RevisionInboxResponse(BaseModel):
    branch_id: str | None = None
    tk_count: int
    open_ripple_count: int
    open_comment_count: int
    resolved_count: int
    tk_markers: list[TkInboxItemModel] = Field(default_factory=list)
    ripple_notes: list[CommentInboxItemModel] = Field(default_factory=list)
    comments: list[CommentInboxItemModel] = Field(default_factory=list)


def _tk_model(item: TkInboxItem) -> TkInboxItemModel:
    return TkInboxItemModel(
        id=item.id,
        plan_id=item.plan_id,
        scene_number=item.scene_number,
        scene_title=item.scene_title,
        source_id=item.source_id,
        version_id=item.version_id,
        start=item.start,
        end=item.end,
        line_number=item.line_number,
        raw=item.raw,
        note=item.note,
        snippet=item.snippet,
    )


def _comment_item_model(item: CommentInboxItem) -> CommentInboxItemModel:
    return CommentInboxItemModel(
        id=item.id,
        comment_kind=item.comment_kind.value,
        status=item.status.value,
        target_kind=item.target_kind.value,
        target_id=item.target_id,
        target_label=item.target_label,
        scene_number=item.scene_number,
        origin_target_kind=item.origin_target_kind.value if item.origin_target_kind else None,
        origin_target_id=item.origin_target_id,
        origin_label=item.origin_label,
        body=item.body,
        quote=item.quote,
        start=item.start,
        end=item.end,
        reply_count=item.reply_count,
        open_patch_count=item.open_patch_count,
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


@router.get("/revision-inbox", response_model=RevisionInboxResponse)
async def get_revision_inbox(
    project_id: str,
    status: Literal["open", "resolved", "all"] = Query(default="open"),
    kind: Literal["all", "tk", "ripple", "comment"] = Query(default="all"),
    scope: AccessScope = Depends(get_project_scope),
    service: RevisionInboxService = Depends(get_revision_inbox_service),
) -> RevisionInboxResponse:
    report = await service.inbox(
        scope, scope.workspace_id or "", project_id, status=status, kind=kind
    )
    return RevisionInboxResponse(
        branch_id=report.branch_id,
        tk_count=report.tk_count,
        open_ripple_count=report.open_ripple_count,
        open_comment_count=report.open_comment_count,
        resolved_count=report.resolved_count,
        tk_markers=[_tk_model(x) for x in report.tk_markers],
        ripple_notes=[_comment_item_model(x) for x in report.ripple_notes],
        comments=[_comment_item_model(x) for x in report.comments],
    )
