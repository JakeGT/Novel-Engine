"""Unified inline comments and targeted diff patches across all 4 authoring surfaces (ADR-027).

Surfaces:
- ``scene``: scene studio's current text (patches write a new immutable SourceVersion).
- ``source_text``: an uploaded/pasted source text (patches write a new immutable SourceVersion).
- ``plan_item``: a plan card's summary (patches commit an author UpdatePlanItemOp).
- ``entity``: an entry's description/attribute (patches merge attributes and commit UpdateEntityOp).
"""

from __future__ import annotations

import logging
from contextlib import nullcontext
from dataclasses import replace
from typing import Any, Literal

from backend.adapters.system import uuid7
from backend.domain.agent_harness import AgentBudget, AgentRunMode
from backend.domain.branching import working_in
from backend.domain.comments import (
    CommentAuthorKind,
    CommentKind,
    CommentReply,
    CommentStatus,
    CommentTargetKind,
    CommentThread,
    InlineComment,
    InlinePatch,
    PatchStatus,
    default_target_field,
)
from backend.domain.errors import ConflictError, NotFoundError, ValidationError
from backend.domain.identity import AccessScope, utcnow
from backend.domain.operations import UpdateEntityOp, UpdatePlanItemOp
from backend.domain.patches import make_anchor, relocate_anchor
from backend.domain.prompts import prompt_version
from backend.domain.tenancy import Permission
from backend.services.send_preview import ask_before_sending

logger = logging.getLogger(__name__)

INLINE_COMMENT_PROMPT_VERSION = prompt_version("inline-comment-assist")


class StaleAnchorError(ConflictError):
    code = "stale_anchor"
    title = "Passage changed"


def inline_comment_messages(
    *,
    mode: str,
    target_kind: str,
    quote: str,
    comment_body: str,
    surrounding: str = "",
) -> list[dict[str, str]]:
    instruction = {
        "reply": "Answer the author's inline comment clearly and concisely without rewriting canon.",
        "patch": (
            "Answer the comment and call propose_prose_patch with a minimal replacement for the "
            "quoted passage."
        ),
        "story_change": (
            "If the comment implies a story-bible change, call suggest_changes (it goes to Review, "
            "never straight to canon) and briefly explain what you suggested."
        ),
    }.get(mode, "Answer the author's inline comment clearly and concisely.")
    user = (
        f"Surface: {target_kind}\nQuoted text:\n<<<\n{quote}\n>>>\nAuthor comment:\n{comment_body}"
    )
    if surrounding:
        user += f"\n\nNearby text:\n{surrounding[:1200]}"
    return [
        {"role": "system", "content": f"You are a careful fiction editor. {instruction}"},
        {"role": "user", "content": user},
    ]


class CommentService:
    def __init__(
        self,
        *,
        store: Any,
        reader: Any,
        journal: Any,
        mutations: Any,
        sources: Any = None,
        studio: Any = None,
        agent_runtime: Any = None,
        previews: Any = None,
        tenancy: Any = None,
        local_mode: bool = False,
    ) -> None:
        self._store = store
        self._reader = reader
        self._journal = journal
        self._mutations = mutations
        self._sources = sources
        self._studio = studio
        self._agent_runtime = agent_runtime
        self._previews = previews
        self._tenancy = tenancy
        self._local_mode = local_mode

    async def _authorize(
        self, scope: AccessScope, workspace_id: str, project_id: str, permission: Permission
    ) -> None:
        if self._local_mode or self._tenancy is None:
            return
        await self._tenancy.require_project(scope, workspace_id, project_id, permission)

    async def _branch_id(self, workspace_id: str, project_id: str) -> str | None:
        branch = await self._journal.working_branch(
            workspace_id=workspace_id, project_id=project_id
        )
        return None if branch.is_root else branch.id

    async def _resolve_surface(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        target_kind: CommentTargetKind,
        target_id: str,
        target_field: str = "",
    ) -> tuple[str, str, str]:
        """Return ``(current_text, version_id, resolved_field)`` for any of the 4 surfaces."""
        field = target_field.strip() or default_target_field(target_kind)
        if target_kind is CommentTargetKind.ENTITY and field.startswith("_"):
            raise ValidationError("Reserved internal fields cannot be targeted by inline comments.")
        if target_kind is CommentTargetKind.SCENE:
            if self._studio is None:
                raise NotFoundError("Scene studio is unavailable.")
            state = await self._studio.state(scope, workspace_id, project_id, target_id)
            if state.current is None:
                return ("", "", "")
            return (state.current.content or "", state.current.id, "")
        if target_kind is CommentTargetKind.SOURCE_TEXT:
            if self._sources is None:
                raise NotFoundError("Texts are unavailable.")
            _, current, _ = await self._sources.version(workspace_id, project_id, target_id)
            return (current.content or "", current.id, "")
        if target_kind is CommentTargetKind.PLAN_ITEM:
            item = await self._reader.get_plan_item(
                workspace_id=workspace_id, project_id=project_id, plan_id=target_id
            )
            if item is None:
                raise NotFoundError("That plan card was not found.")
            branch = await self._journal.working_branch(
                workspace_id=workspace_id, project_id=project_id
            )
            head = await self._reader.get_head(
                workspace_id=workspace_id, project_id=project_id, branch_id=branch.id
            )
            return (item.summary or "", f"rev:{head}", "summary")
        entity = await self._reader.get_entity(
            workspace_id=workspace_id, project_id=project_id, entity_id=target_id
        )
        if entity is None:
            raise NotFoundError("That entry was not found.")
        branch = await self._journal.working_branch(
            workspace_id=workspace_id, project_id=project_id
        )
        head = await self._reader.get_head(
            workspace_id=workspace_id, project_id=project_id, branch_id=branch.id
        )
        value = entity.attributes.get(field)
        return (str(value) if value is not None else "", f"rev:{head}", field)

    async def list_threads(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        target_kind: CommentTargetKind,
        target_id: str,
        *,
        include_findings: bool = True,
    ) -> list[CommentThread]:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        branch_id = await self._branch_id(workspace_id, project_id)
        try:
            content, version_id, _ = await self._resolve_surface(
                scope, workspace_id, project_id, target_kind, target_id
            )
        except NotFoundError:
            content, version_id = "", ""

        comments = await self._store.list_comments(
            workspace_id,
            project_id,
            target_kind=target_kind,
            target_id=target_id,
            branch_id=branch_id,
        )
        cids = [c.id for c in comments]
        replies_map = await self._store.list_replies_for(workspace_id, project_id, cids)
        patches_map = await self._store.list_patches_for(workspace_id, project_id, cids)
        entity_cache: Any = None
        if target_kind is CommentTargetKind.ENTITY and any(c.target_field for c in comments):
            entity_cache = await self._reader.get_entity(
                workspace_id=workspace_id, project_id=project_id, entity_id=target_id
            )
        threads: list[CommentThread] = []
        for comment in comments:
            replies = tuple(replies_map.get(comment.id, ()))
            patches = tuple(patches_map.get(comment.id, ()))
            surface_text = content
            if target_kind is CommentTargetKind.ENTITY and comment.target_field:
                surface_text = (
                    str(entity_cache.attributes.get(comment.target_field) or "")
                    if entity_cache
                    else ""
                )
            is_anchored_note = comment.comment_kind is not CommentKind.RIPPLE and bool(
                comment.anchor.quote.strip()
            )
            located = (
                relocate_anchor(surface_text, comment.anchor)
                if (surface_text and is_anchored_note)
                else None
            )
            orphaned = (
                is_anchored_note
                and located is None
                and comment.status is CommentStatus.OPEN
                and bool(surface_text)
            )
            threads.append(
                CommentThread(
                    comment=comment,
                    replies=replies,
                    patches=patches,
                    located_start=located[0] if located else None,
                    located_end=located[1] if located else None,
                    orphaned=orphaned,
                )
            )

        if include_findings and target_kind is CommentTargetKind.SCENE and self._studio is not None:
            try:
                state = await self._studio.state(scope, workspace_id, project_id, target_id)
                for idx, check in enumerate(getattr(state, "checks", ()) or ()):
                    fid = (
                        state.check_keys[idx]
                        if idx < len(getattr(state, "check_keys", ()))
                        else f"chk_{idx}"
                    )
                    start = int(check.start or 0)
                    end = int(check.end if check.end is not None else start)
                    anchor = (
                        make_anchor(content, version_id, start, end)
                        if content
                        else make_anchor("", version_id, 0, 0)
                    )
                    synthetic = InlineComment(
                        workspace_id=workspace_id,
                        project_id=project_id,
                        id=f"finding:{fid}",
                        branch_id=branch_id,
                        target_kind=target_kind,
                        target_id=target_id,
                        anchor=anchor,
                        author_kind=CommentAuthorKind.CHECK,
                        body=check.message,
                        status=CommentStatus.OPEN,
                        source_finding_id=str(fid),
                    )
                    threads.append(
                        CommentThread(
                            comment=synthetic,
                            located_start=start if content else None,
                            located_end=end if content else None,
                            read_only_finding=True,
                        )
                    )
                for finding in getattr(state, "assistant", ()) or ():
                    start = int(finding.start or 0)
                    end = int(finding.end if finding.end is not None else start)
                    anchor = (
                        make_anchor(content, version_id, start, end)
                        if content
                        else make_anchor("", version_id, 0, 0)
                    )
                    body_text = finding.message
                    if finding.suggestion:
                        body_text = f"{body_text}\nSuggestion: {finding.suggestion}"
                    synthetic = InlineComment(
                        workspace_id=workspace_id,
                        project_id=project_id,
                        id=f"finding:{finding.id}",
                        branch_id=branch_id,
                        target_kind=target_kind,
                        target_id=target_id,
                        anchor=anchor,
                        author_kind=CommentAuthorKind.ASSISTANT,
                        body=body_text,
                        status=CommentStatus.OPEN,
                        source_finding_id=str(finding.id),
                    )
                    threads.append(
                        CommentThread(
                            comment=synthetic,
                            located_start=start if content else None,
                            located_end=end if content else None,
                            read_only_finding=True,
                        )
                    )
            except Exception as error:  # noqa: BLE001 - findings overlay is best effort
                logger.warning(
                    "comments.findings_overlay_failed",
                    exc_info=True,
                    extra={"error_type": type(error).__name__, "target_id": target_id},
                )
        return threads

    async def list_project_comments(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        target_kind: CommentTargetKind | None = None,
        target_id: str | None = None,
        status: CommentStatus | None = None,
    ) -> list[CommentThread]:
        """List stored comment threads across the project with optional filters."""
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        branch_id = await self._branch_id(workspace_id, project_id)
        comments = await self._store.list_comments(
            workspace_id,
            project_id,
            target_kind=target_kind,
            target_id=target_id,
            branch_id=branch_id,
            status=status,
        )
        cids = [c.id for c in comments]
        replies_map = await self._store.list_replies_for(workspace_id, project_id, cids)
        patches_map = await self._store.list_patches_for(workspace_id, project_id, cids)
        return [
            CommentThread(
                comment=c,
                replies=tuple(replies_map.get(c.id, ())),
                patches=tuple(patches_map.get(c.id, ())),
            )
            for c in comments
        ]

    async def create_comment(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        target_kind: CommentTargetKind,
        target_id: str,
        body: str,
        start: int | None = None,
        end: int | None = None,
        quote: str = "",
        target_field: str = "",
        comment_kind: CommentKind = CommentKind.NOTE,
        origin_target_kind: CommentTargetKind | None = None,
        origin_target_id: str | None = None,
        author_kind: CommentAuthorKind = CommentAuthorKind.AUTHOR,
    ) -> InlineComment:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        cleaned_body = body.strip()
        if not cleaned_body:
            raise ValidationError("Write a comment first.")
        clean_origin_id = origin_target_id.strip() if origin_target_id else None
        if (origin_target_kind is None) != (clean_origin_id is None):
            raise ValidationError(
                "Provide both origin_target_kind and origin_target_id together, or omit both."
            )
        content, version_id, field = await self._resolve_surface(
            scope, workspace_id, project_id, target_kind, target_id, target_field
        )
        if comment_kind is CommentKind.RIPPLE and not quote.strip() and start is None:
            anchor = make_anchor("", version_id, 0, 0)
        elif start is not None and end is not None and content:
            anchor = make_anchor(content, version_id, start, end)
        elif quote and content:
            idx = content.find(quote)
            if idx >= 0:
                anchor = make_anchor(content, version_id, idx, idx + len(quote))
            else:
                anchor = make_anchor(quote, version_id, 0, len(quote))
        else:
            q = quote or content[: min(len(content), 160)]
            anchor = (
                make_anchor(content, version_id, 0, min(len(content), len(q)))
                if content
                else make_anchor(q, version_id, 0, len(q))
            )
        branch_id = await self._branch_id(workspace_id, project_id)
        comment = InlineComment(
            workspace_id=workspace_id,
            project_id=project_id,
            id=f"cmt_{uuid7()}",
            branch_id=branch_id,
            target_kind=target_kind,
            target_id=target_id,
            target_field=field,
            anchor=anchor,
            author_kind=author_kind,
            author_user_id=(
                scope.actor_user_id if author_kind is CommentAuthorKind.AUTHOR else None
            ),
            body=cleaned_body,
            status=CommentStatus.OPEN,
            comment_kind=comment_kind,
            origin_target_kind=origin_target_kind,
            origin_target_id=clean_origin_id,
        )
        await self._store.save_comment(comment)
        return comment

    async def propose_patch(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        scene_id: str,
        quote: str,
        replacement: str,
        reason: str = "",
        author_kind: CommentAuthorKind = CommentAuthorKind.ASSISTANT,
    ) -> tuple[InlineComment, InlinePatch]:
        """Validate ``quote`` against the scene's saved prose and queue an InlinePatch for review."""
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        if not quote:
            raise ValidationError("Provide the exact quote from the scene to replace.")
        content, version_id, _ = await self._resolve_surface(
            scope, workspace_id, project_id, CommentTargetKind.SCENE, scene_id, ""
        )
        if not content:
            raise ValidationError("This scene has no saved prose to patch yet.")
        idx = content.find(quote)
        if idx < 0:
            raise ValidationError("That quote was not found in the scene's current text.")
        anchor = make_anchor(content, version_id, idx, idx + len(quote))
        branch_id = await self._branch_id(workspace_id, project_id)
        body = reason.strip() or "Suggested prose patch"
        comment = InlineComment(
            workspace_id=workspace_id,
            project_id=project_id,
            id=f"cmt_{uuid7()}",
            branch_id=branch_id,
            target_kind=CommentTargetKind.SCENE,
            target_id=scene_id,
            target_field="",
            anchor=anchor,
            author_kind=author_kind,
            author_user_id=(
                scope.actor_user_id if author_kind is CommentAuthorKind.AUTHOR else None
            ),
            body=body,
            status=CommentStatus.OPEN,
        )
        await self._store.save_comment(comment)
        patch = InlinePatch(
            workspace_id=workspace_id,
            project_id=project_id,
            id=f"pch_{uuid7()}",
            comment_id=comment.id,
            target_kind=CommentTargetKind.SCENE,
            target_id=scene_id,
            target_field="",
            anchor=anchor,
            replacement=replacement,
            reason=body,
            status=PatchStatus.PROPOSED,
        )
        await self._store.save_patch(patch)
        return comment, patch

    async def reply(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        comment_id: str,
        body: str,
    ) -> CommentReply:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        comment = await self._store.get_comment(workspace_id, project_id, comment_id)
        if comment is None:
            raise NotFoundError("That comment was not found.")
        cleaned = body.strip()
        if not cleaned:
            raise ValidationError("Write a reply first.")
        reply = CommentReply(
            workspace_id=workspace_id,
            project_id=project_id,
            id=f"rpl_{uuid7()}",
            comment_id=comment_id,
            author_kind=CommentAuthorKind.AUTHOR,
            author_user_id=scope.actor_user_id,
            body=cleaned,
        )
        await self._store.add_reply(reply)
        await self._store.save_comment(replace(comment, updated_at=utcnow()))
        return reply

    async def set_status(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        comment_id: str,
        status: CommentStatus,
    ) -> InlineComment:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        comment = await self._store.get_comment(workspace_id, project_id, comment_id)
        if comment is None:
            raise NotFoundError("That comment was not found.")
        updated = replace(comment, status=status, updated_at=utcnow())
        await self._store.save_comment(updated)
        return updated

    async def ask_assistant(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        comment_id: str,
        *,
        mode: Literal["reply", "patch", "story_change"] = "reply",
        confirmed_tokens: int | None = None,
    ) -> tuple[CommentReply, InlinePatch | None]:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        comment = await self._store.get_comment(workspace_id, project_id, comment_id)
        if comment is None:
            raise NotFoundError("That comment was not found.")
        if self._agent_runtime is None:
            raise ValidationError("The assistant is not set up for comments.")
        content, _, _ = await self._resolve_surface(
            scope,
            workspace_id,
            project_id,
            comment.target_kind,
            comment.target_id,
            comment.target_field,
        )
        estimated = max(400, len((content[:1200] + comment.body).split()) * 2)
        if self._previews is not None:
            from backend.domain.context_parts import MediaLimits

            preview = await self._previews.preview(
                scope,
                workspace_id,
                words=len(content[:1200].split()),
                estimated_tokens=estimated,
                media=[],
                limits=MediaLimits(),
            )
            ask_before_sending(
                preview,
                estimated_tokens=estimated,
                confirmed_tokens=confirmed_tokens,
                threshold=None,
                doing="Answering this comment",
            )
        located = relocate_anchor(content, comment.anchor) if content else None
        surrounding = (
            content[max(0, located[0] - 250) : min(len(content), located[1] + 250)]
            if located
            else content[:600]
        )
        msgs = inline_comment_messages(
            mode=mode,
            target_kind=comment.target_kind.value,
            quote=comment.anchor.quote,
            comment_body=comment.body,
            surrounding=surrounding,
        )
        allowed: set[str] | None = None
        allow_writes = mode == "story_change"
        if mode == "reply":
            allowed = {"search_entries", "read_entry", "read_scene", "list_plan", "search_passages"}
        elif mode == "patch":
            allowed = {
                "search_entries",
                "read_entry",
                "read_scene",
                "search_passages",
                "propose_prose_patch",
            }
        elif mode == "story_change":
            allowed = {
                "search_entries",
                "read_entry",
                "read_scene",
                "list_plan",
                "search_passages",
                "run_checks",
                "suggest_changes",
            }
        outcome = await self._agent_runtime.run(
            scope,
            mode=AgentRunMode.INLINE_COMMENT,
            system_prompt=msgs[0]["content"],
            user_prompt=msgs[1]["content"],
            branch_id=comment.branch_id,
            target_kind=comment.target_kind.value,
            target_id=comment.target_id,
            budget=AgentBudget(max_rounds=4, max_tool_calls=6, max_tokens=16_000),
            allow_writes=allow_writes,
            allowed_tools=allowed,
        )
        proposal_id: str | None = None
        created_patch: InlinePatch | None = None
        for result in outcome.tool_results:
            if result.name == "suggest_changes" and result.ok:
                proposal_id = str(result.data.get("proposal_id") or "") or None
            if result.name == "propose_prose_patch" and result.ok and mode == "patch":
                replacement = str(result.data.get("replacement") or "")
                reason = str(result.data.get("reason") or "")
                patch = InlinePatch(
                    workspace_id=workspace_id,
                    project_id=project_id,
                    id=f"pch_{uuid7()}",
                    comment_id=comment.id,
                    target_kind=comment.target_kind,
                    target_id=comment.target_id,
                    target_field=comment.target_field,
                    anchor=comment.anchor,
                    replacement=replacement,
                    reason=reason,
                    status=PatchStatus.PROPOSED,
                    agent_run_id=outcome.run.id,
                )
                await self._store.save_patch(patch)
                created_patch = patch

        reply_body = outcome.text.strip() or (
            "Prepared a suggested edit below."
            if created_patch is not None
            else "Sent a suggestion to Review."
            if proposal_id is not None
            else "Done."
        )
        reply = CommentReply(
            workspace_id=workspace_id,
            project_id=project_id,
            id=f"rpl_{uuid7()}",
            comment_id=comment.id,
            author_kind=CommentAuthorKind.ASSISTANT,
            body=reply_body,
            agent_run_id=outcome.run.id,
            proposal_id=proposal_id,
        )
        await self._store.add_reply(reply)
        await self._store.save_comment(replace(comment, updated_at=utcnow()))
        log_msg = "comment.assisted"
        logger.debug("%s mode=%s prompt=%s", log_msg, mode, INLINE_COMMENT_PROMPT_VERSION)
        return reply, created_patch

    async def accept_patch(
        self, scope: AccessScope, workspace_id: str, project_id: str, patch_id: str
    ) -> InlinePatch:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        patch = await self._store.get_patch(workspace_id, project_id, patch_id)
        if patch is None:
            raise NotFoundError("That suggested edit was not found.")
        if patch.status is not PatchStatus.PROPOSED:
            raise ConflictError("That suggested edit was already decided.")
        parent_comment = await self._store.get_comment(workspace_id, project_id, patch.comment_id)
        branch_id = parent_comment.branch_id if parent_comment is not None else None
        branch_cm = working_in(branch_id) if branch_id else nullcontext()

        with branch_cm:
            content, version_id, field = await self._resolve_surface(
                scope,
                workspace_id,
                project_id,
                patch.target_kind,
                patch.target_id,
                patch.target_field,
            )
            located = relocate_anchor(content, patch.anchor)
            if located is None:
                await self._store.set_patch_status(
                    workspace_id, project_id, patch.id, PatchStatus.STALE, decided_at=utcnow()
                )
                raise StaleAnchorError(
                    "The passage changed too much to apply this edit safely. Please re-read and try again."
                )

            start, end = located
            new_text = f"{content[:start]}{patch.replacement}{content[end:]}"
            applied_version_id: str | None = None

            if patch.target_kind is CommentTargetKind.SCENE:
                assert self._studio is not None
                saved = await self._studio.save(
                    scope,
                    workspace_id,
                    project_id,
                    patch.target_id,
                    content=new_text,
                    base_version_id=version_id or None,
                )
                applied_version_id = saved.current.id if saved.current is not None else None
            elif patch.target_kind is CommentTargetKind.SOURCE_TEXT:
                assert self._sources is not None
                new_ver = await self._sources.write_version(
                    workspace_id,
                    project_id,
                    patch.target_id,
                    content=new_text,
                    actor_user_id=scope.actor_user_id,
                    parent_version_id=version_id or None,
                )
                applied_version_id = new_ver.id
            elif patch.target_kind is CommentTargetKind.PLAN_ITEM:
                branch = await self._journal.working_branch(
                    workspace_id=workspace_id, project_id=project_id
                )
                head = await self._reader.get_head(
                    workspace_id=workspace_id, project_id=project_id, branch_id=branch.id
                )
                proposal = await self._mutations.propose(
                    scope,
                    workspace_id=workspace_id,
                    project_id=project_id,
                    operations=[UpdatePlanItemOp(id=patch.target_id, summary=new_text)],
                    expected_head=head,
                )
                committed = await self._mutations.commit(scope, proposal.id)
                applied_version_id = f"rev:{committed.revision}"
            else:
                entity = await self._reader.get_entity(
                    workspace_id=workspace_id, project_id=project_id, entity_id=patch.target_id
                )
                if entity is None:
                    raise NotFoundError("That entry was not found.")
                # Preserve reserved marks (_tags, _importance, _trust) and other attributes.
                merged_attrs = {**entity.attributes, (field or "description"): new_text}
                branch = await self._journal.working_branch(
                    workspace_id=workspace_id, project_id=project_id
                )
                head = await self._reader.get_head(
                    workspace_id=workspace_id, project_id=project_id, branch_id=branch.id
                )
                proposal = await self._mutations.propose(
                    scope,
                    workspace_id=workspace_id,
                    project_id=project_id,
                    operations=[UpdateEntityOp(id=patch.target_id, attributes=merged_attrs)],
                    expected_head=head,
                )
                committed = await self._mutations.commit(scope, proposal.id)
                applied_version_id = f"rev:{committed.revision}"

        now = utcnow()
        await self._store.set_patch_status(
            workspace_id,
            project_id,
            patch.id,
            PatchStatus.ACCEPTED,
            decided_at=now,
            applied_version_id=applied_version_id,
        )
        return replace(
            patch,
            status=PatchStatus.ACCEPTED,
            decided_at=now,
            applied_version_id=applied_version_id,
        )

    async def reject_patch(
        self, scope: AccessScope, workspace_id: str, project_id: str, patch_id: str
    ) -> InlinePatch:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        patch = await self._store.get_patch(workspace_id, project_id, patch_id)
        if patch is None:
            raise NotFoundError("That suggested edit was not found.")
        if patch.status is not PatchStatus.PROPOSED:
            raise ConflictError("That suggested edit was already decided.")
        now = utcnow()
        await self._store.set_patch_status(
            workspace_id, project_id, patch.id, PatchStatus.REJECTED, decided_at=now
        )
        return replace(patch, status=PatchStatus.REJECTED, decided_at=now)
