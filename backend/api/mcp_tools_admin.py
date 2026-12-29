"""Project-management and owner-only commit_canon MCP tools (ADR-033, MCP-001)."""

from __future__ import annotations

import base64
from dataclasses import asdict
from typing import Any, Literal

from pydantic import Field

from backend.api.mcp_common import (
    BaseArgs,
    ScopedStoryArgs,
    Tool,
    ToolCall,
    is_local_mode,
    require_scope,
    resolve_story,
    working_line,
)
from backend.domain.access_keys import AccessKeyScope
from backend.domain.errors import ForbiddenError, ValidationError
from backend.domain.manuscript import ChapterGrouping, ExportFormat, TkExportMode
from backend.domain.operations import parse_operation
from backend.domain.review import MutationIntent, OperationDecisionKind
from backend.domain.tenancy import Permission


class _CreateStoryArgs(BaseArgs):
    name: str = Field(min_length=1, max_length=120)
    slug: str = Field(min_length=1, max_length=80)


class _CreateWhatIfArgs(ScopedStoryArgs):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)


class _CompareWhatIfArgs(ScopedStoryArgs):
    branch_id: str = Field(min_length=1, max_length=200)


class _CompileManuscriptArgs(ScopedStoryArgs):
    format: ExportFormat = "markdown"
    grouping: ChapterGrouping = "beats_as_chapters"
    tk_mode: TkExportMode = "strip"
    title: str | None = Field(default=None, max_length=200)
    author_name: str = Field(default="", max_length=120)


class _OperationDecisionArg(BaseArgs):
    ordinal: int = Field(ge=0)
    decision: OperationDecisionKind
    note: str | None = Field(default=None, max_length=500)


class _ReviewProposalArgs(ScopedStoryArgs):
    proposal_id: str = Field(min_length=1, max_length=200)
    decision: Literal["approve", "reject"] = "approve"
    operation_decisions: list[_OperationDecisionArg] = Field(default_factory=list, max_length=100)
    note: str = Field(default="", max_length=500)


class _CommitProposalArgs(ScopedStoryArgs):
    proposal_id: str = Field(min_length=1, max_length=200)
    approve_if_pending: bool = False
    note: str = Field(default="", max_length=500)


class _RevertCommitArgs(ScopedStoryArgs):
    from_revision: int = Field(ge=0)
    to_revision: int | None = Field(default=None, ge=1)
    note: str = Field(default="", max_length=500)


async def create_story(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.MANAGE_PROJECTS)
    args = call.arguments
    assert isinstance(args, _CreateStoryArgs)
    if call.caller.key.project_id is not None:
        raise ForbiddenError("A single-story access key cannot create new stories.")
    if is_local_mode(call):
        raise ValidationError(
            "Local mode runs one story; creating extra stories requires hosted mode."
        )
    scope = call.caller.scope(None, call.correlation_id)
    ws = scope.workspace_id or ""
    project = await call.container.tenancy_service.create_project(
        scope, ws, slug=args.slug, name=args.name
    )
    return {"id": project.id, "name": project.name, "slug": project.slug}


async def create_what_if(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.MANAGE_PROJECTS)
    args = call.arguments
    assert isinstance(args, _CreateWhatIfArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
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


async def compare_what_if(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.MANAGE_PROJECTS)
    args = call.arguments
    assert isinstance(args, _CompareWhatIfArgs)
    scope = await resolve_story(call, Permission.PROJECT_READ)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    diff = await call.container.what_if_service.compare(scope, ws, prj, args.branch_id)
    return {
        "story": prj,
        "branch_id": args.branch_id,
        "main_head": diff.main_head,
        "in_what_if": [asdict(c) for c in diff.in_what_if],
        "in_main": [asdict(c) for c in diff.in_main],
        "conflicts": [asdict(c) for c in diff.conflicts],
        "changes": len(diff.in_what_if),
    }


async def compile_manuscript(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.MANAGE_PROJECTS)
    args = call.arguments
    assert isinstance(args, _CompileManuscriptArgs)
    scope = await resolve_story(call, Permission.PROJECT_READ)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    async with working_line(call, scope):
        (
            data,
            media_type,
            filename,
            compiled,
        ) = await call.container.manuscript_service.export_with_meta(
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


async def review_proposal(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.COMMIT_CANON)
    args = call.arguments
    assert isinstance(args, _ReviewProposalArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    mutations = call.container.mutation_service
    key_id = call.caller.key.id
    note = f"reviewed via MCP access key {key_id}" + (
        f": {args.note.strip()}" if args.note.strip() else ""
    )
    async with working_line(call, scope):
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


async def commit_proposal(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.COMMIT_CANON)
    args = call.arguments
    assert isinstance(args, _CommitProposalArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    mutations = call.container.mutation_service
    key_id = call.caller.key.id
    note = f"approved and committed via MCP access key {key_id}" + (
        f": {args.note.strip()}" if args.note.strip() else ""
    )
    async with working_line(call, scope):
        review = await mutations.review(scope, args.proposal_id)
        if review.mutation.status.value in ("draft", "needs_review"):
            if not args.approve_if_pending:
                raise ValidationError(
                    "Proposal is not approved yet. Review it first or pass approve_if_pending=true."
                )
            await mutations.approve(
                scope,
                args.proposal_id,
                note=note,
                machine_approved=True,
                approved_by_key_id=key_id,
            )
        committed = await mutations.commit(scope, args.proposal_id)
        post_review = await mutations.review(scope, args.proposal_id)
    approval = next(
        (
            d
            for d in reversed(post_review.decisions)
            if getattr(d.decision, "value", d.decision) == "approved"
        ),
        None,
    )
    return {
        "story": scope.project_id,
        "proposal_id": args.proposal_id,
        "commit_id": committed.commit_id,
        "revision": committed.revision,
        "machine_approved": bool(getattr(approval, "machine_approved", False)),
        "approved_by_key_id": getattr(approval, "approved_by_key_id", None),
    }


async def revert_commit(call: ToolCall) -> dict[str, Any]:
    require_scope(call, AccessKeyScope.COMMIT_CANON)
    args = call.arguments
    assert isinstance(args, _RevertCommitArgs)
    scope = await resolve_story(call, Permission.PROJECT_WRITE)
    ws, prj = scope.workspace_id or "", scope.project_id or ""
    history = call.container.canon_history_service
    mutations = call.container.mutation_service
    key_id = call.caller.key.id
    note = f"reverted via MCP access key {key_id}" + (
        f": {args.note.strip()}" if args.note.strip() else ""
    )
    async with working_line(call, scope):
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
        schema_version_id: str | None = None
        if call.container.schema_versions is not None:
            published = await call.container.schema_versions.get_published(
                workspace_id=ws, project_id=prj
            )
            if published is not None:
                schema_version_id = published.id
        ops = [parse_operation(op) for op in proposal.operations]
        mutation = await mutations.create_draft(
            scope,
            workspace_id=ws,
            project_id=prj,
            operations=ops,
            expected_head=head,
            schema_version_id=schema_version_id,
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
    non_invertible = [
        {
            "record_type": c.record_type,
            "record_id": c.record_id,
            "operation_type": c.operation_type,
            "reason": c.reason,
        }
        for c in proposal.changes
        if c.inverse_operation is None
    ]
    return {
        "story": prj,
        "mutation_id": mutation.id,
        "commit_id": committed.commit_id,
        "revision": committed.revision,
        "machine_approved": True,
        "approved_by_key_id": key_id,
        "non_invertible_changes": non_invertible,
    }


_M = AccessKeyScope.MANAGE_PROJECTS
_C = AccessKeyScope.COMMIT_CANON

ADMIN_TOOLS: tuple[Tool, ...] = (
    Tool(
        "create_story",
        "Create story",
        "Create a new story project in this workspace.",
        _CreateStoryArgs,
        create_story,
        writes=True,
        scope=_M,
    ),
    Tool(
        "create_what_if",
        "Create what-if branch",
        "Fork a new alternate What-If branch from the current canon revision.",
        _CreateWhatIfArgs,
        create_what_if,
        writes=True,
        scope=_M,
    ),
    Tool(
        "compare_what_if",
        "Compare what-if branch",
        "Compare a What-If branch against the main story.",
        _CompareWhatIfArgs,
        compare_what_if,
        writes=False,
        scope=_M,
    ),
    Tool(
        "compile_manuscript",
        "Compile and export manuscript",
        "Compile and export the manuscript in Markdown, DOCX, EPUB 3, or LaTeX.",
        _CompileManuscriptArgs,
        compile_manuscript,
        writes=False,
        scope=_M,
    ),
    Tool(
        "review_proposal",
        "Review canon proposal",
        "Approve or reject a canon proposal (owner-only commit_canon scope; recorded with machine_approved provenance).",
        _ReviewProposalArgs,
        review_proposal,
        writes=True,
        scope=_C,
    ),
    Tool(
        "commit_proposal",
        "Commit canon proposal",
        "Commit an approved canon proposal through PostgreSQL validation and immutable journal (owner-only commit_canon scope).",
        _CommitProposalArgs,
        commit_proposal,
        writes=True,
        scope=_C,
    ),
    Tool(
        "revert_commit",
        "Revert canon commit",
        "Revert a committed canon revision range via a compensating reviewed commit (owner-only commit_canon scope).",
        _RevertCommitArgs,
        revert_commit,
        writes=True,
        scope=_C,
    ),
)

__all__ = ["ADMIN_TOOLS"]
