"""Shared typed contracts and scoping helpers for all MCP tool modules (ADR-024, ADR-033)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from backend.domain.access_keys import AccessKeyScope
from backend.domain.branching import working_in
from backend.domain.errors import ForbiddenError, NotFoundError, ValidationError
from backend.domain.identity import AccessScope
from backend.domain.tenancy import Permission
from backend.services.access_key_service import MachineCaller

if TYPE_CHECKING:
    from backend.container import Container


@dataclass
class ToolCall:
    container: Container
    caller: MachineCaller
    arguments: BaseModel
    correlation_id: str = ""
    progress: Callable[[float, float | None, str], Awaitable[None]] | None = None


class BaseArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ScopedStoryArgs(BaseArgs):
    story: str | None = Field(
        default=None,
        max_length=200,
        description="The story's id, from list_stories. Leave out when the key is for one story.",
    )
    what_if: str | None = Field(
        default=None,
        max_length=200,
        description="Read or act in one of the story's what-ifs instead of the main story.",
    )


def scope_refusal_message(required: AccessKeyScope) -> str:
    if required is AccessKeyScope.SUGGEST_CANON:
        return "This key may only read."
    if required is AccessKeyScope.COMMIT_CANON:
        return (
            "This key is not allowed to approve or commit canon changes "
            "(requires an owner key with commit_canon)."
        )
    return f"This key does not have the {required.value!r} permission."


def require_scope(call: ToolCall, required: AccessKeyScope) -> None:
    if not call.caller.has_scope(required):
        raise ForbiddenError(scope_refusal_message(required))


async def emit_progress(call: ToolCall, progress: float, total: float | None, message: str) -> None:
    if call.progress is not None:
        await call.progress(progress, total, message)


def is_local_mode(call: ToolCall) -> bool:
    return not call.container.settings.is_hosted


async def resolve_story(
    call: ToolCall, permission: Permission = Permission.PROJECT_READ
) -> AccessScope:
    """Resolve and authorize the target story against the access key and holder's live role."""
    key = call.caller.key
    asked = getattr(call.arguments, "story", None) or None
    settings = call.container.settings
    if key.project_id is not None:
        if asked is not None and asked != key.project_id:
            raise NotFoundError("That story was not found.")
        project_id = key.project_id
    elif asked is not None:
        project_id = asked
    elif is_local_mode(call):
        project_id = settings.AUTH_LOCAL_PROJECT_ID
    else:
        raise ValidationError("Say which story: list_stories gives their ids.")
    scope = call.caller.scope(project_id, call.correlation_id)
    if is_local_mode(call):
        if project_id != settings.AUTH_LOCAL_PROJECT_ID:
            raise NotFoundError("That story was not found.")
    else:
        await call.container.tenancy_service.require_project(
            scope, key.workspace_id, project_id, permission
        )
    return scope


@asynccontextmanager
async def working_line(call: ToolCall, scope: AccessScope) -> AsyncIterator[None]:
    """Enter the requested what-if branch once verified as belonging to this story."""
    branch_id = getattr(call.arguments, "what_if", None) or None
    if branch_id is None:
        with working_in(None):
            yield
        return
    branch = await call.container.journal.get_branch(
        workspace_id=scope.workspace_id or "",
        project_id=scope.project_id or "",
        branch_id=branch_id,
    )
    if branch is None:
        raise NotFoundError("That what-if was not found.")
    with working_in(None if branch.is_root else branch.id):
        yield


def dump_model(model: BaseModel | dict[str, Any]) -> dict[str, Any]:
    if isinstance(model, BaseModel):
        return model.model_dump(mode="json")
    return TypeAdapter(dict[str, Any]).dump_python(model, mode="json")


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    arguments: type[BaseModel]
    run: Callable[[ToolCall], Awaitable[dict[str, Any]]]
    writes: bool = False
    scope: AccessKeyScope = AccessKeyScope.READ_ONLY
    streams_progress: bool = False

    def definition(self) -> dict[str, Any]:
        schema = self.arguments.model_json_schema()
        schema.pop("title", None)
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": schema,
            "annotations": {
                "title": self.title,
                "readOnlyHint": not self.writes,
                "destructiveHint": self.scope is AccessKeyScope.COMMIT_CANON,
                "idempotentHint": not self.writes,
                "openWorldHint": self.name
                in ("web_research_search", "web_research_fetch", "run_world_research_dossier"),
            },
        }


__all__ = [
    "BaseArgs",
    "ScopedStoryArgs",
    "Tool",
    "ToolCall",
    "dump_model",
    "emit_progress",
    "is_local_mode",
    "require_scope",
    "resolve_story",
    "scope_refusal_message",
    "working_line",
]
