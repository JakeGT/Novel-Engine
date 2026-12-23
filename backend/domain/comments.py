"""Domain records for unified inline comments and targeted patches (ADR-027)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from backend.domain.identity import utcnow
from backend.domain.patches import TextAnchor


class CommentTargetKind(StrEnum):
    SCENE = "scene"
    SOURCE_TEXT = "source_text"
    PLAN_ITEM = "plan_item"
    ENTITY = "entity"


class CommentAuthorKind(StrEnum):
    AUTHOR = "author"
    ASSISTANT = "assistant"
    CHECK = "check"


class CommentStatus(StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"
    ORPHANED = "orphaned"


class CommentKind(StrEnum):
    NOTE = "note"
    RIPPLE = "ripple"


class PatchStatus(StrEnum):
    PROPOSED = "proposed"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    STALE = "stale"


def default_target_field(kind: CommentTargetKind) -> str:
    if kind is CommentTargetKind.ENTITY:
        return "description"
    if kind is CommentTargetKind.PLAN_ITEM:
        return "summary"
    return ""


@dataclass(frozen=True)
class InlineComment:
    workspace_id: str
    project_id: str
    id: str
    target_kind: CommentTargetKind
    target_id: str
    anchor: TextAnchor
    body: str
    target_field: str = ""
    branch_id: str | None = None
    author_kind: CommentAuthorKind = CommentAuthorKind.AUTHOR
    author_user_id: str | None = None
    status: CommentStatus = CommentStatus.OPEN
    source_finding_id: str | None = None
    comment_kind: CommentKind = CommentKind.NOTE
    origin_target_kind: CommentTargetKind | None = None
    origin_target_id: str | None = None
    created_at: datetime = field(default_factory=utcnow)
    updated_at: datetime = field(default_factory=utcnow)


@dataclass(frozen=True)
class CommentReply:
    workspace_id: str
    project_id: str
    id: str
    comment_id: str
    author_kind: CommentAuthorKind
    body: str
    author_user_id: str | None = None
    agent_run_id: str | None = None
    proposal_id: str | None = None
    created_at: datetime = field(default_factory=utcnow)


@dataclass(frozen=True)
class InlinePatch:
    workspace_id: str
    project_id: str
    id: str
    comment_id: str
    target_kind: CommentTargetKind
    target_id: str
    anchor: TextAnchor
    replacement: str
    target_field: str = ""
    reason: str = ""
    status: PatchStatus = PatchStatus.PROPOSED
    applied_version_id: str | None = None
    agent_run_id: str | None = None
    created_at: datetime = field(default_factory=utcnow)
    decided_at: datetime | None = None


@dataclass(frozen=True)
class CommentThread:
    comment: InlineComment
    replies: tuple[CommentReply, ...] = ()
    patches: tuple[InlinePatch, ...] = ()
    located_start: int | None = None
    located_end: int | None = None
    orphaned: bool = False
    read_only_finding: bool = False
