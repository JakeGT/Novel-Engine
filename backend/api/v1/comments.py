"""HTTP endpoints for unified inline comments and targeted patches across all 4 surfaces (ADR-027)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Header, Query, status
from pydantic import BaseModel, ConfigDict, Field

from backend.api.auth import get_project_scope, require_project_scope
from backend.api.dependencies import get_container
from backend.container import Container
from backend.domain.comments import (
    CommentKind,
    CommentReply,
    CommentStatus,
    CommentTargetKind,
    CommentThread,
    InlineComment,
    InlinePatch,
)
from backend.domain.identity import AccessScope

router = APIRouter(prefix="/projects/{project_id}/comments", tags=["comments"])


class AnchorModel(BaseModel):
    version_id: str
    start: int
    end: int
    quote: str
    prefix: str = ""
    suffix: str = ""


class CommentReplyModel(BaseModel):
    id: str
    comment_id: str
    author_kind: str
    body: str
    agent_run_id: str | None = None
    proposal_id: str | None = None
    created_at: datetime


class InlinePatchModel(BaseModel):
    id: str
    comment_id: str
    target_kind: str
    target_id: str
    target_field: str = ""
    anchor: AnchorModel
    replacement: str
    reason: str = ""
    status: str
    applied_version_id: str | None = None
    agent_run_id: str | None = None
    created_at: datetime
    decided_at: datetime | None = None


class InlineCommentModel(BaseModel):
    id: str
    target_kind: str
    target_id: str
    target_field: str = ""
    branch_id: str | None = None
    anchor: AnchorModel
    author_kind: str
    body: str
    status: str
    source_finding_id: str | None = None
    comment_kind: str = "note"
    origin_target_kind: str | None = None
    origin_target_id: str | None = None
    created_at: datetime
    updated_at: datetime


class CommentThreadModel(BaseModel):
    comment: InlineCommentModel
    replies: list[CommentReplyModel] = Field(default_factory=list)
    patches: list[InlinePatchModel] = Field(default_factory=list)
    located_start: int | None = None
    located_end: int | None = None
    orphaned: bool = False
    read_only_finding: bool = False


class CommentThreadListModel(BaseModel):
    items: list[CommentThreadModel]


class CreateCommentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_kind: CommentTargetKind
    target_id: str = Field(min_length=1, max_length=200)
    target_field: str = Field(default="", max_length=100)
    body: str = Field(min_length=1, max_length=4000)
    start: int | None = Field(default=None, ge=0)
    end: int | None = Field(default=None, ge=0)
    quote: str = Field(default="", max_length=4000)
    comment_kind: CommentKind = CommentKind.NOTE
    origin_target_kind: CommentTargetKind | None = None
    origin_target_id: str | None = Field(default=None, max_length=200)


class ReplyCommentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    body: str = Field(min_length=1, max_length=4000)


class AskCommentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["reply", "patch", "story_change"] = "reply"


class AskCommentResponse(BaseModel):
    reply: CommentReplyModel
    patch: InlinePatchModel | None = None


def _comment_model(c: InlineComment) -> InlineCommentModel:
    return InlineCommentModel(
        id=c.id,
        target_kind=c.target_kind.value,
        target_id=c.target_id,
        target_field=c.target_field,
        branch_id=c.branch_id,
        anchor=AnchorModel(
            version_id=c.anchor.version_id,
            start=c.anchor.start,
            end=c.anchor.end,
            quote=c.anchor.quote,
            prefix=c.anchor.prefix,
            suffix=c.anchor.suffix,
        ),
        author_kind=c.author_kind.value,
        body=c.body,
        status=c.status.value,
        source_finding_id=c.source_finding_id,
        comment_kind=c.comment_kind.value,
        origin_target_kind=c.origin_target_kind.value if c.origin_target_kind else None,
        origin_target_id=c.origin_target_id,
        created_at=c.created_at,
        updated_at=c.updated_at,
    )


def _reply_model(r: CommentReply) -> CommentReplyModel:
    return CommentReplyModel(
        id=r.id,
        comment_id=r.comment_id,
        author_kind=r.author_kind.value,
        body=r.body,
        agent_run_id=r.agent_run_id,
        proposal_id=r.proposal_id,
        created_at=r.created_at,
    )


def _patch_model(p: InlinePatch) -> InlinePatchModel:
    return InlinePatchModel(
        id=p.id,
        comment_id=p.comment_id,
        target_kind=p.target_kind.value,
        target_id=p.target_id,
        target_field=p.target_field,
        anchor=AnchorModel(
            version_id=p.anchor.version_id,
            start=p.anchor.start,
            end=p.anchor.end,
            quote=p.anchor.quote,
            prefix=p.anchor.prefix,
            suffix=p.anchor.suffix,
        ),
        replacement=p.replacement,
        reason=p.reason,
        status=p.status.value,
        applied_version_id=p.applied_version_id,
        agent_run_id=p.agent_run_id,
        created_at=p.created_at,
        decided_at=p.decided_at,
    )


def _thread_model(t: CommentThread) -> CommentThreadModel:
    return CommentThreadModel(
        comment=_comment_model(t.comment),
        replies=[_reply_model(r) for r in t.replies],
        patches=[_patch_model(p) for p in t.patches],
        located_start=t.located_start,
        located_end=t.located_end,
        orphaned=t.orphaned,
        read_only_finding=t.read_only_finding,
    )


def _confirm_header(
    x_confirm_tokens: str | None = Header(default=None, alias="X-Confirm-Tokens"),
) -> int | None:
    if not x_confirm_tokens:
        return None
    try:
        return int(x_confirm_tokens)
    except ValueError:
        return None


@router.get("", response_model=CommentThreadListModel)
async def list_comments(
    project_id: str,
    target_kind: CommentTargetKind = Query(...),
    target_id: str = Query(..., min_length=1, max_length=200),
    include_findings: bool = Query(default=True),
    scope: AccessScope = Depends(get_project_scope),
    container: Container = Depends(get_container),
) -> CommentThreadListModel:
    threads = await container.comment_service.list_threads(
        scope,
        scope.workspace_id or "",
        project_id,
        target_kind,
        target_id,
        include_findings=include_findings,
    )
    return CommentThreadListModel(items=[_thread_model(t) for t in threads])


@router.post("", response_model=InlineCommentModel, status_code=status.HTTP_201_CREATED)
async def create_comment(
    project_id: str,
    body: CreateCommentRequest,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> InlineCommentModel:
    comment = await container.comment_service.create_comment(
        scope,
        scope.workspace_id or "",
        project_id,
        target_kind=body.target_kind,
        target_id=body.target_id,
        target_field=body.target_field,
        body=body.body,
        start=body.start,
        end=body.end,
        quote=body.quote,
        comment_kind=body.comment_kind,
        origin_target_kind=body.origin_target_kind,
        origin_target_id=body.origin_target_id,
    )
    return _comment_model(comment)


@router.post(
    "/{comment_id}/reply", response_model=CommentReplyModel, status_code=status.HTTP_201_CREATED
)
async def reply_comment(
    project_id: str,
    comment_id: str,
    body: ReplyCommentRequest,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> CommentReplyModel:
    reply = await container.comment_service.reply(
        scope, scope.workspace_id or "", project_id, comment_id, body.body
    )
    return _reply_model(reply)


@router.post("/{comment_id}/ask", response_model=AskCommentResponse)
async def ask_comment(
    project_id: str,
    comment_id: str,
    body: AskCommentRequest,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
    confirmed: int | None = Depends(_confirm_header),
) -> AskCommentResponse:
    reply, patch = await container.comment_service.ask_assistant(
        scope,
        scope.workspace_id or "",
        project_id,
        comment_id,
        mode=body.mode,
        confirmed_tokens=confirmed,
    )
    return AskCommentResponse(
        reply=_reply_model(reply),
        patch=_patch_model(patch) if patch is not None else None,
    )


@router.post("/{comment_id}/resolve", response_model=InlineCommentModel)
async def resolve_comment(
    project_id: str,
    comment_id: str,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> InlineCommentModel:
    comment = await container.comment_service.set_status(
        scope, scope.workspace_id or "", project_id, comment_id, CommentStatus.RESOLVED
    )
    return _comment_model(comment)


@router.post("/{comment_id}/reopen", response_model=InlineCommentModel)
async def reopen_comment(
    project_id: str,
    comment_id: str,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> InlineCommentModel:
    comment = await container.comment_service.set_status(
        scope, scope.workspace_id or "", project_id, comment_id, CommentStatus.OPEN
    )
    return _comment_model(comment)


@router.post("/patches/{patch_id}/accept", response_model=InlinePatchModel)
async def accept_patch(
    project_id: str,
    patch_id: str,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> InlinePatchModel:
    patch = await container.comment_service.accept_patch(
        scope, scope.workspace_id or "", project_id, patch_id
    )
    return _patch_model(patch)


@router.post("/patches/{patch_id}/reject", response_model=InlinePatchModel)
async def reject_patch(
    project_id: str,
    patch_id: str,
    scope: AccessScope = Depends(require_project_scope),
    container: Container = Depends(get_container),
) -> InlinePatchModel:
    patch = await container.comment_service.reject_patch(
        scope, scope.workspace_id or "", project_id, patch_id
    )
    return _patch_model(patch)
