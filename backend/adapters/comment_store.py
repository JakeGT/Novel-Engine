"""Storage adapters for unified inline comments, replies, and targeted patches (ADR-027)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import text

from backend.core.database import session_scope
from backend.domain.comments import (
    CommentAuthorKind,
    CommentKind,
    CommentReply,
    CommentStatus,
    CommentTargetKind,
    InlineComment,
    InlinePatch,
    PatchStatus,
)
from backend.domain.patches import TextAnchor

_COMMENT_COLS = (
    "workspace_id, project_id, id, branch_id, target_kind, target_id, target_field, "
    "version_id, anchor_start, anchor_end, quote, prefix, suffix, author_kind, "
    "author_user_id, body, status, source_finding_id, comment_kind, origin_target_kind, "
    "origin_target_id, created_at, updated_at"
)
_REPLY_COLS = (
    "workspace_id, project_id, id, comment_id, author_kind, author_user_id, body, "
    "agent_run_id, proposal_id, created_at"
)
_PATCH_COLS = (
    "workspace_id, project_id, id, comment_id, target_kind, target_id, target_field, "
    "version_id, anchor_start, anchor_end, quote, prefix, suffix, replacement, reason, "
    "status, applied_version_id, agent_run_id, created_at, decided_at"
)


def _row_comment(r: Any) -> InlineComment:
    return InlineComment(
        workspace_id=r[0],
        project_id=r[1],
        id=r[2],
        branch_id=r[3],
        target_kind=CommentTargetKind(r[4]),
        target_id=r[5],
        target_field=r[6] or "",
        anchor=TextAnchor(
            version_id=r[7] or "",
            start=int(r[8]),
            end=int(r[9]),
            quote=r[10],
            prefix=r[11] or "",
            suffix=r[12] or "",
        ),
        author_kind=CommentAuthorKind(r[13]),
        author_user_id=r[14],
        body=r[15],
        status=CommentStatus(r[16]),
        source_finding_id=r[17],
        comment_kind=CommentKind(r[18] or "note"),
        origin_target_kind=CommentTargetKind(r[19]) if r[19] else None,
        origin_target_id=r[20],
        created_at=r[21],
        updated_at=r[22],
    )


def _row_reply(r: Any) -> CommentReply:
    return CommentReply(
        workspace_id=r[0],
        project_id=r[1],
        id=r[2],
        comment_id=r[3],
        author_kind=CommentAuthorKind(r[4]),
        author_user_id=r[5],
        body=r[6],
        agent_run_id=r[7],
        proposal_id=r[8],
        created_at=r[9],
    )


def _row_patch(r: Any) -> InlinePatch:
    return InlinePatch(
        workspace_id=r[0],
        project_id=r[1],
        id=r[2],
        comment_id=r[3],
        target_kind=CommentTargetKind(r[4]),
        target_id=r[5],
        target_field=r[6] or "",
        anchor=TextAnchor(
            version_id=r[7] or "",
            start=int(r[8]),
            end=int(r[9]),
            quote=r[10],
            prefix=r[11] or "",
            suffix=r[12] or "",
        ),
        replacement=r[13],
        reason=r[14] or "",
        status=PatchStatus(r[15]),
        applied_version_id=r[16],
        agent_run_id=r[17],
        created_at=r[18],
        decided_at=r[19],
    )


class PostgresCommentStore:
    def __init__(self, session_factory: Any) -> None:
        self._factory = session_factory

    async def save_comment(self, comment: InlineComment) -> None:
        async with session_scope(self._factory) as session:
            await session.execute(
                text(
                    """
                    INSERT INTO inline_comments (
                        workspace_id, project_id, id, branch_id, target_kind, target_id,
                        target_field, version_id, anchor_start, anchor_end, quote, prefix,
                        suffix, author_kind, author_user_id, body, status, source_finding_id,
                        comment_kind, origin_target_kind, origin_target_id, created_at, updated_at
                    ) VALUES (
                        :workspace_id, :project_id, :id, :branch_id, :target_kind, :target_id,
                        :target_field, :version_id, :anchor_start, :anchor_end, :quote, :prefix,
                        :suffix, :author_kind, :author_user_id, :body, :status, :source_finding_id,
                        :comment_kind, :origin_target_kind, :origin_target_id, :created_at, :updated_at
                    )
                    ON CONFLICT (workspace_id, project_id, id) DO UPDATE SET
                        body = EXCLUDED.body,
                        status = EXCLUDED.status,
                        comment_kind = EXCLUDED.comment_kind,
                        origin_target_kind = EXCLUDED.origin_target_kind,
                        origin_target_id = EXCLUDED.origin_target_id,
                        updated_at = EXCLUDED.updated_at
                    """
                ),
                {
                    "workspace_id": comment.workspace_id,
                    "project_id": comment.project_id,
                    "id": comment.id,
                    "branch_id": comment.branch_id,
                    "target_kind": comment.target_kind.value,
                    "target_id": comment.target_id,
                    "target_field": comment.target_field,
                    "version_id": comment.anchor.version_id,
                    "anchor_start": comment.anchor.start,
                    "anchor_end": comment.anchor.end,
                    "quote": comment.anchor.quote,
                    "prefix": comment.anchor.prefix,
                    "suffix": comment.anchor.suffix,
                    "author_kind": comment.author_kind.value,
                    "author_user_id": comment.author_user_id,
                    "body": comment.body,
                    "status": comment.status.value,
                    "source_finding_id": comment.source_finding_id,
                    "comment_kind": comment.comment_kind.value,
                    "origin_target_kind": (
                        comment.origin_target_kind.value if comment.origin_target_kind else None
                    ),
                    "origin_target_id": comment.origin_target_id,
                    "created_at": comment.created_at,
                    "updated_at": comment.updated_at,
                },
            )

    async def get_comment(
        self, workspace_id: str, project_id: str, comment_id: str
    ) -> InlineComment | None:
        async with session_scope(self._factory) as session:
            row = (
                await session.execute(
                    text(
                        f"SELECT {_COMMENT_COLS} FROM inline_comments "
                        "WHERE workspace_id = :w AND project_id = :p AND id = :id"
                    ),
                    {"w": workspace_id, "p": project_id, "id": comment_id},
                )
            ).fetchone()
        return _row_comment(row) if row else None

    async def list_comments(
        self,
        workspace_id: str,
        project_id: str,
        *,
        target_kind: CommentTargetKind | None = None,
        target_id: str | None = None,
        branch_id: str | None = None,
        all_branches: bool = False,
        status: CommentStatus | None = None,
        comment_kind: CommentKind | None = None,
    ) -> list[InlineComment]:
        clauses = ["workspace_id = :w", "project_id = :p"]
        params: dict[str, Any] = {"w": workspace_id, "p": project_id}
        if target_kind is not None:
            clauses.append("target_kind = :kind")
            params["kind"] = target_kind.value
        if target_id is not None:
            clauses.append("target_id = :tid")
            params["tid"] = target_id
        if not all_branches:
            if branch_id is None:
                clauses.append("branch_id IS NULL")
            else:
                clauses.append("(branch_id IS NULL OR branch_id = :bid)")
                params["bid"] = branch_id
        if status is not None:
            clauses.append("status = :st")
            params["st"] = status.value
        if comment_kind is not None:
            clauses.append("comment_kind = :ck")
            params["ck"] = comment_kind.value
        where = " AND ".join(clauses)
        async with session_scope(self._factory) as session:
            rows = (
                await session.execute(
                    text(
                        f"SELECT {_COMMENT_COLS} FROM inline_comments WHERE {where} ORDER BY created_at ASC"
                    ),
                    params,
                )
            ).fetchall()
        return [_row_comment(r) for r in rows]

    async def reply_and_patch_counts(
        self, workspace_id: str, project_id: str, comment_ids: list[str]
    ) -> dict[str, tuple[int, int]]:
        """Batch count (replies, proposed_patches) per comment_id in two aggregate queries."""
        ids = list(dict.fromkeys(comment_ids))
        if not ids:
            return {}
        reply_counts: dict[str, int] = {}
        patch_counts: dict[str, int] = {}
        async with session_scope(self._factory) as session:
            r_rows = (
                await session.execute(
                    text(
                        "SELECT comment_id, count(*) FROM comment_replies "
                        "WHERE workspace_id = :w AND project_id = :p AND comment_id = ANY(:cids) "
                        "GROUP BY comment_id"
                    ),
                    {"w": workspace_id, "p": project_id, "cids": ids},
                )
            ).fetchall()
            for r in r_rows:
                reply_counts[str(r[0])] = int(r[1])
            p_rows = (
                await session.execute(
                    text(
                        "SELECT comment_id, count(*) FROM inline_patches "
                        "WHERE workspace_id = :w AND project_id = :p AND comment_id = ANY(:cids) "
                        "AND status = 'proposed' GROUP BY comment_id"
                    ),
                    {"w": workspace_id, "p": project_id, "cids": ids},
                )
            ).fetchall()
            for r in p_rows:
                patch_counts[str(r[0])] = int(r[1])
        return {cid: (reply_counts.get(cid, 0), patch_counts.get(cid, 0)) for cid in ids}

    async def list_replies_for(
        self, workspace_id: str, project_id: str, comment_ids: list[str]
    ) -> dict[str, list[CommentReply]]:
        ids = list(dict.fromkeys(comment_ids))
        if not ids:
            return {}
        async with session_scope(self._factory) as session:
            rows = (
                await session.execute(
                    text(
                        f"SELECT {_REPLY_COLS} FROM comment_replies "
                        "WHERE workspace_id = :w AND project_id = :p AND comment_id = ANY(:cids) "
                        "ORDER BY comment_id, created_at ASC"
                    ),
                    {"w": workspace_id, "p": project_id, "cids": ids},
                )
            ).fetchall()
        grouped: dict[str, list[CommentReply]] = {}
        for r in rows:
            rep = _row_reply(r)
            grouped.setdefault(rep.comment_id, []).append(rep)
        return grouped

    async def list_patches_for(
        self, workspace_id: str, project_id: str, comment_ids: list[str]
    ) -> dict[str, list[InlinePatch]]:
        ids = list(dict.fromkeys(comment_ids))
        if not ids:
            return {}
        async with session_scope(self._factory) as session:
            rows = (
                await session.execute(
                    text(
                        f"SELECT {_PATCH_COLS} FROM inline_patches "
                        "WHERE workspace_id = :w AND project_id = :p AND comment_id = ANY(:cids) "
                        "ORDER BY comment_id, created_at ASC"
                    ),
                    {"w": workspace_id, "p": project_id, "cids": ids},
                )
            ).fetchall()
        grouped: dict[str, list[InlinePatch]] = {}
        for r in rows:
            p = _row_patch(r)
            grouped.setdefault(p.comment_id, []).append(p)
        return grouped

    async def add_reply(self, reply: CommentReply) -> None:
        async with session_scope(self._factory) as session:
            await session.execute(
                text(
                    """
                    INSERT INTO comment_replies (
                        workspace_id, project_id, id, comment_id, author_kind,
                        author_user_id, body, agent_run_id, proposal_id, created_at
                    ) VALUES (
                        :workspace_id, :project_id, :id, :comment_id, :author_kind,
                        :author_user_id, :body, :agent_run_id, :proposal_id, :created_at
                    )
                    ON CONFLICT (workspace_id, project_id, id) DO NOTHING
                    """
                ),
                {
                    "workspace_id": reply.workspace_id,
                    "project_id": reply.project_id,
                    "id": reply.id,
                    "comment_id": reply.comment_id,
                    "author_kind": reply.author_kind.value,
                    "author_user_id": reply.author_user_id,
                    "body": reply.body,
                    "agent_run_id": reply.agent_run_id,
                    "proposal_id": reply.proposal_id,
                    "created_at": reply.created_at,
                },
            )

    async def list_replies(
        self, workspace_id: str, project_id: str, comment_id: str
    ) -> list[CommentReply]:
        async with session_scope(self._factory) as session:
            rows = (
                await session.execute(
                    text(
                        f"SELECT {_REPLY_COLS} FROM comment_replies "
                        "WHERE workspace_id = :w AND project_id = :p AND comment_id = :cid "
                        "ORDER BY created_at ASC"
                    ),
                    {"w": workspace_id, "p": project_id, "cid": comment_id},
                )
            ).fetchall()
        return [_row_reply(r) for r in rows]

    async def save_patch(self, patch: InlinePatch) -> None:
        async with session_scope(self._factory) as session:
            await session.execute(
                text(
                    """
                    INSERT INTO inline_patches (
                        workspace_id, project_id, id, comment_id, target_kind, target_id,
                        target_field, version_id, anchor_start, anchor_end, quote, prefix,
                        suffix, replacement, reason, status, applied_version_id,
                        agent_run_id, created_at, decided_at
                    ) VALUES (
                        :workspace_id, :project_id, :id, :comment_id, :target_kind, :target_id,
                        :target_field, :version_id, :anchor_start, :anchor_end, :quote, :prefix,
                        :suffix, :replacement, :reason, :status, :applied_version_id,
                        :agent_run_id, :created_at, :decided_at
                    )
                    ON CONFLICT (workspace_id, project_id, id) DO UPDATE SET
                        status = EXCLUDED.status,
                        applied_version_id = EXCLUDED.applied_version_id,
                        decided_at = EXCLUDED.decided_at
                    """
                ),
                {
                    "workspace_id": patch.workspace_id,
                    "project_id": patch.project_id,
                    "id": patch.id,
                    "comment_id": patch.comment_id,
                    "target_kind": patch.target_kind.value,
                    "target_id": patch.target_id,
                    "target_field": patch.target_field,
                    "version_id": patch.anchor.version_id,
                    "anchor_start": patch.anchor.start,
                    "anchor_end": patch.anchor.end,
                    "quote": patch.anchor.quote,
                    "prefix": patch.anchor.prefix,
                    "suffix": patch.anchor.suffix,
                    "replacement": patch.replacement,
                    "reason": patch.reason,
                    "status": patch.status.value,
                    "applied_version_id": patch.applied_version_id,
                    "agent_run_id": patch.agent_run_id,
                    "created_at": patch.created_at,
                    "decided_at": patch.decided_at,
                },
            )

    async def get_patch(
        self, workspace_id: str, project_id: str, patch_id: str
    ) -> InlinePatch | None:
        async with session_scope(self._factory) as session:
            row = (
                await session.execute(
                    text(
                        f"SELECT {_PATCH_COLS} FROM inline_patches "
                        "WHERE workspace_id = :w AND project_id = :p AND id = :id"
                    ),
                    {"w": workspace_id, "p": project_id, "id": patch_id},
                )
            ).fetchone()
        return _row_patch(row) if row else None

    async def list_patches(
        self, workspace_id: str, project_id: str, comment_id: str
    ) -> list[InlinePatch]:
        async with session_scope(self._factory) as session:
            rows = (
                await session.execute(
                    text(
                        f"SELECT {_PATCH_COLS} FROM inline_patches "
                        "WHERE workspace_id = :w AND project_id = :p AND comment_id = :cid "
                        "ORDER BY created_at ASC"
                    ),
                    {"w": workspace_id, "p": project_id, "cid": comment_id},
                )
            ).fetchall()
        return [_row_patch(r) for r in rows]

    async def set_patch_status(
        self,
        workspace_id: str,
        project_id: str,
        patch_id: str,
        status: PatchStatus,
        *,
        decided_at: datetime,
        applied_version_id: str | None = None,
    ) -> None:
        async with session_scope(self._factory) as session:
            await session.execute(
                text(
                    "UPDATE inline_patches SET status = :s, decided_at = :d, "
                    "applied_version_id = COALESCE(:v, applied_version_id) "
                    "WHERE workspace_id = :w AND project_id = :p AND id = :id"
                ),
                {
                    "s": status.value,
                    "d": decided_at,
                    "v": applied_version_id,
                    "w": workspace_id,
                    "p": project_id,
                    "id": patch_id,
                },
            )


class InMemoryCommentStore:
    def __init__(self) -> None:
        self._comments: dict[tuple[str, str, str], InlineComment] = {}
        self._replies: dict[tuple[str, str, str], list[CommentReply]] = {}
        self._patches: dict[tuple[str, str, str], InlinePatch] = {}

    async def save_comment(self, comment: InlineComment) -> None:
        self._comments[(comment.workspace_id, comment.project_id, comment.id)] = comment

    async def get_comment(
        self, workspace_id: str, project_id: str, comment_id: str
    ) -> InlineComment | None:
        return self._comments.get((workspace_id, project_id, comment_id))

    async def list_comments(
        self,
        workspace_id: str,
        project_id: str,
        *,
        target_kind: CommentTargetKind | None = None,
        target_id: str | None = None,
        branch_id: str | None = None,
        all_branches: bool = False,
        status: CommentStatus | None = None,
        comment_kind: CommentKind | None = None,
    ) -> list[InlineComment]:
        items = [
            c
            for (ws, prj, _), c in self._comments.items()
            if ws == workspace_id
            and prj == project_id
            and (target_kind is None or c.target_kind is target_kind)
            and (target_id is None or c.target_id == target_id)
            and (all_branches or c.branch_id is None or c.branch_id == branch_id)
            and (status is None or c.status is status)
            and (comment_kind is None or c.comment_kind is comment_kind)
        ]
        items.sort(key=lambda c: c.created_at)
        return items

    async def reply_and_patch_counts(
        self, workspace_id: str, project_id: str, comment_ids: list[str]
    ) -> dict[str, tuple[int, int]]:
        ids = list(dict.fromkeys(comment_ids))
        if not ids:
            return {}
        id_set = set(ids)
        patch_counts: dict[str, int] = {}
        for (ws, prj, _), p in self._patches.items():
            if (
                ws == workspace_id
                and prj == project_id
                and p.comment_id in id_set
                and p.status is PatchStatus.PROPOSED
            ):
                patch_counts[p.comment_id] = patch_counts.get(p.comment_id, 0) + 1
        return {
            cid: (
                len(self._replies.get((workspace_id, project_id, cid), ())),
                patch_counts.get(cid, 0),
            )
            for cid in ids
        }

    async def list_replies_for(
        self, workspace_id: str, project_id: str, comment_ids: list[str]
    ) -> dict[str, list[CommentReply]]:
        return {
            cid: list(self._replies.get((workspace_id, project_id, cid), ()))
            for cid in dict.fromkeys(comment_ids)
            if (workspace_id, project_id, cid) in self._replies
        }

    async def list_patches_for(
        self, workspace_id: str, project_id: str, comment_ids: list[str]
    ) -> dict[str, list[InlinePatch]]:
        id_set = set(comment_ids)
        grouped: dict[str, list[InlinePatch]] = {}
        for (ws, prj, _), p in self._patches.items():
            if ws == workspace_id and prj == project_id and p.comment_id in id_set:
                grouped.setdefault(p.comment_id, []).append(p)
        for items in grouped.values():
            items.sort(key=lambda p: p.created_at)
        return grouped

    async def add_reply(self, reply: CommentReply) -> None:
        key = (reply.workspace_id, reply.project_id, reply.comment_id)
        bucket = self._replies.setdefault(key, [])
        if any(existing.id == reply.id for existing in bucket):
            return
        bucket.append(reply)
        bucket.sort(key=lambda r: r.created_at)

    async def list_replies(
        self, workspace_id: str, project_id: str, comment_id: str
    ) -> list[CommentReply]:
        return list(self._replies.get((workspace_id, project_id, comment_id), ()))

    async def save_patch(self, patch: InlinePatch) -> None:
        self._patches[(patch.workspace_id, patch.project_id, patch.id)] = patch

    async def get_patch(
        self, workspace_id: str, project_id: str, patch_id: str
    ) -> InlinePatch | None:
        return self._patches.get((workspace_id, project_id, patch_id))

    async def list_patches(
        self, workspace_id: str, project_id: str, comment_id: str
    ) -> list[InlinePatch]:
        items = [
            p
            for (ws, prj, _), p in self._patches.items()
            if ws == workspace_id and prj == project_id and p.comment_id == comment_id
        ]
        items.sort(key=lambda p: p.created_at)
        return items

    async def set_patch_status(
        self,
        workspace_id: str,
        project_id: str,
        patch_id: str,
        status: PatchStatus,
        *,
        decided_at: datetime,
        applied_version_id: str | None = None,
    ) -> None:
        key = (workspace_id, project_id, patch_id)
        patch = self._patches.get(key)
        if patch is None:
            return
        from dataclasses import replace

        self._patches[key] = replace(
            patch,
            status=status,
            decided_at=decided_at,
            applied_version_id=applied_version_id or patch.applied_version_id,
        )
