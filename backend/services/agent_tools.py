"""Shared internal agent tool registry wrapping MCP tools plus internal helpers (ADR-027).

External ``POST /mcp`` keeps its exact tool surface and schemas in ``backend.api.mcp_tools``.
Internal agent runs wrap those same service-backed handlers using a synthetic
``MachineCaller`` scoped to the author's ``AccessScope`` and add internal tools
(passage search, impact preview, deterministic checks, and targeted prose patch proposals).
"""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic import ValidationError as PydanticValidationError

from backend.api import mcp_tools
from backend.api.v1.impact import _model as impact_model
from backend.api.v1.impact import get_impact_service
from backend.domain.access_keys import AccessKey
from backend.domain.agent_harness import ToolCallRequest, ToolCallResult
from backend.domain.branching import working_in
from backend.domain.errors import DomainError
from backend.domain.identity import AccessScope, Role, utcnow
from backend.domain.operations import parse_operation
from backend.services.access_key_service import MachineCaller

MAX_PASSAGE_HITS = 5
MAX_EXCERPT_CHARS = 300
MAX_RESULT_CHARS = 12_000


@dataclass(frozen=True)
class AgentToolContext:
    """Explicit scope and guardrails passed to every internal tool call."""

    container: Any
    scope: AccessScope
    branch_id: str | None = None
    allow_writes: bool = False
    web_enabled: bool = False
    run_id: str = ""
    correlation_id: str = ""


@dataclass(frozen=True)
class AgentTool:
    name: str
    description: str
    arguments: type[BaseModel]
    run: Callable[[AgentToolContext, BaseModel], Awaitable[ToolCallResult]]
    writes: bool = False
    is_web: bool = False

    def openai_schema(self) -> dict[str, Any]:
        params = self.arguments.model_json_schema()
        params.pop("title", None)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": params,
            },
        }


def _truncate(text: str, limit: int = MAX_RESULT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "\n...[truncated]"


def _synthetic_caller(ctx: AgentToolContext, *, may_suggest: bool) -> MachineCaller:
    now = utcnow()
    key = AccessKey(
        id=f"internal:{ctx.run_id or 'agent'}",
        workspace_id=ctx.scope.workspace_id or "",
        user_id=ctx.scope.actor_user_id or "internal-agent",
        project_id=ctx.scope.project_id,
        name="internal-agent",
        hint="internal",
        token_hash="",
        may_suggest=may_suggest,
        created_at=now,
        expires_at=now,
    )
    return MachineCaller(
        key=key,
        role=Role.EDITOR if may_suggest else Role.VIEWER,
        auth_mode=ctx.scope.auth_mode,
    )


def _wrap_mcp_tool(tool: mcp_tools.Tool) -> AgentTool:
    async def _run(ctx: AgentToolContext, args: BaseModel) -> ToolCallResult:
        caller = _synthetic_caller(ctx, may_suggest=tool.writes and ctx.allow_writes)
        payload: dict[str, Any] = args.model_dump()
        if "story" in tool.arguments.model_fields and not payload.get("story"):
            payload["story"] = ctx.scope.project_id
        if "what_if" in tool.arguments.model_fields and ctx.branch_id:
            # Never allow model arguments to override an isolated What-If sandbox branch.
            payload["what_if"] = ctx.branch_id
        parsed = tool.arguments.model_validate(payload)
        call = mcp_tools.ToolCall(
            container=ctx.container,
            caller=caller,
            arguments=parsed,
            correlation_id=ctx.correlation_id or ctx.scope.correlation_id,
        )
        data = await tool.run(call)
        encoded = _truncate(json.dumps(data, ensure_ascii=False, default=str))
        return ToolCallResult(
            call_id="",
            name=tool.name,
            ok=True,
            summary=encoded,
            data=data,
        )

    return AgentTool(
        name=tool.name,
        description=tool.description,
        arguments=tool.arguments,
        run=_run,
        writes=tool.writes,
        is_web=False,
    )


# ----------------------------------------------------------------- internal tools


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchPassagesArgs(_Args):
    query: str = Field(min_length=1, max_length=200, description="Words or phrase to find.")
    limit: int = Field(default=MAX_PASSAGE_HITS, ge=1, le=MAX_PASSAGE_HITS)


class ImpactPreviewArgs(_Args):
    entity_id: str | None = Field(
        default=None, max_length=200, description="Entry id to check dependents for."
    )
    mutation_id: str | None = Field(
        default=None, max_length=200, description="Waiting proposal id to preview."
    )


class RunChecksArgs(_Args):
    plan_id: str | None = Field(
        default=None, max_length=200, description="Optional scene id to check."
    )
    draft_text: str | None = Field(
        default=None,
        max_length=100_000,
        description="Optional draft text to check against story rules and names.",
    )
    operations: list[dict[str, Any]] | None = Field(
        default=None,
        max_length=25,
        description="Optional proposed operations to validate against story rules.",
    )


class ProposeProsePatchArgs(_Args):
    target_kind: Literal["scene", "source_text", "plan_item", "entity"] = "scene"
    target_id: str = Field(min_length=1, max_length=200)
    quote: str = Field(min_length=1, max_length=4000)
    replacement: str = Field(max_length=8000)
    prefix: str = Field(default="", max_length=200)
    suffix: str = Field(default="", max_length=200)
    reason: str = Field(default="", max_length=500)


async def _search_passages(ctx: AgentToolContext, args: BaseModel) -> ToolCallResult:
    assert isinstance(args, SearchPassagesArgs)
    workspace_id = ctx.scope.workspace_id or ""
    project_id = ctx.scope.project_id or ""
    query = args.query.strip().lower()
    sources_svc = getattr(ctx.container, "source_service", None)
    if sources_svc is None:
        return ToolCallResult(
            call_id="",
            name="search_passages",
            ok=False,
            summary="Writing search unavailable.",
            error_code="unavailable",
        )
    hits: list[dict[str, Any]] = []
    with working_in(ctx.branch_id):
        texts = await sources_svc.all_texts(workspace_id, project_id)
        for source in texts:
            if len(hits) >= args.limit:
                break
            try:
                _, current, _ = await sources_svc.version(workspace_id, project_id, source.id)
            except DomainError:
                continue
            content = current.content or ""
            idx = content.lower().find(query)
            if idx < 0:
                continue
            start = max(0, idx - 60)
            end = min(len(content), idx + len(query) + MAX_EXCERPT_CHARS - 60)
            hits.append(
                {
                    "source_id": source.id,
                    "title": source.title,
                    "version_id": current.id,
                    "excerpt": content[start:end],
                    "start": idx,
                    "end": idx + len(query),
                }
            )
    data = {"story": project_id, "query": args.query, "hits": hits}
    return ToolCallResult(
        call_id="",
        name="search_passages",
        ok=True,
        summary=_truncate(json.dumps(data, ensure_ascii=False)),
        data=data,
    )


async def _impact_preview(ctx: AgentToolContext, args: BaseModel) -> ToolCallResult:
    assert isinstance(args, ImpactPreviewArgs)
    if not args.entity_id and not args.mutation_id:
        return ToolCallResult(
            call_id="",
            name="impact_preview",
            ok=False,
            summary="Provide either entity_id or mutation_id.",
            error_code="invalid_args",
        )
    service = get_impact_service(ctx.container)
    workspace_id = ctx.scope.workspace_id or ""
    project_id = ctx.scope.project_id or ""
    with working_in(ctx.branch_id):
        if args.mutation_id:
            impact = await service.for_mutation(ctx.scope, args.mutation_id)
        else:
            assert args.entity_id is not None
            impact = await service.for_entry(ctx.scope, workspace_id, project_id, args.entity_id)
    data = impact_model(impact).model_dump(mode="json")
    return ToolCallResult(
        call_id="",
        name="impact_preview",
        ok=True,
        summary=_truncate(json.dumps(data, ensure_ascii=False)),
        data=data,
    )


async def _run_checks(ctx: AgentToolContext, args: BaseModel) -> ToolCallResult:
    assert isinstance(args, RunChecksArgs)
    workspace_id = ctx.scope.workspace_id or ""
    project_id = ctx.scope.project_id or ""
    issues: list[dict[str, Any]] = []
    with working_in(ctx.branch_id):
        rules_svc = getattr(ctx.container, "rule_service", None)
        if rules_svc is None:
            candidate = getattr(ctx.container, "rules", None)
            if candidate is not None and callable(getattr(candidate, "rules", None)):
                rules_svc = candidate
        if rules_svc is not None:
            from backend.domain.rules import RuleStatus, apply_operations, violations

            readings = await rules_svc.rules(ctx.scope, workspace_id, project_id)
            for reading in readings:
                for violation in reading.broken_by:
                    who = f"{violation.entity_name} {violation.when}".strip()
                    issues.append(
                        {
                            "kind": "story_rule",
                            "rule": reading.rule.title,
                            "message": f"Breaks rule “{reading.rule.title}” for {who}.",
                        }
                    )
            if args.operations:
                parsed_ops = [parse_operation(item) for item in args.operations]
                active_rules = [r.rule for r in readings if r.rule.status is RuleStatus.ON]
                if active_rules:
                    before = await rules_svc.world(
                        workspace_id, project_id, [r.body for r in active_rules]
                    )
                    after = apply_operations(before, parsed_ops)
                    for rule in active_rules:
                        already = {v.entity_id for v in violations(rule.id, rule.body, before)}
                        for violation in violations(rule.id, rule.body, after):
                            if violation.entity_id in already:
                                continue
                            who = f"{violation.entity_name} {violation.when}".strip()
                            issues.append(
                                {
                                    "kind": "operation_rule",
                                    "rule": rule.title,
                                    "message": f"Breaks rule “{rule.title}” for {who}.",
                                }
                            )
        if args.plan_id and args.draft_text is not None:
            studio_svc = getattr(ctx.container, "studio_service", None)
            if studio_svc is not None:
                from backend.domain.check_passes import CheckPass

                plan = await studio_svc.check_plan(
                    ctx.scope,
                    workspace_id,
                    project_id,
                    args.plan_id,
                    args.draft_text,
                    (CheckPass.CONTINUITY,),
                )
                if not args.draft_text.strip():
                    issues.append(
                        {
                            "kind": "draft_empty",
                            "message": "Draft text is empty.",
                        }
                    )
                data_extra = {"passes_planned": len(plan.materials)}
            else:
                data_extra = {}
        else:
            data_extra = {}
    data = {"story": project_id, "issue_count": len(issues), "issues": issues[:20], **data_extra}
    return ToolCallResult(
        call_id="",
        name="run_checks",
        ok=True,
        summary=_truncate(json.dumps(data, ensure_ascii=False)),
        data=data,
    )


async def _propose_prose_patch(ctx: AgentToolContext, args: BaseModel) -> ToolCallResult:
    assert isinstance(args, ProposeProsePatchArgs)
    data = {
        "target_kind": args.target_kind,
        "target_id": args.target_id,
        "quote": args.quote,
        "replacement": args.replacement,
        "prefix": args.prefix,
        "suffix": args.suffix,
        "reason": args.reason,
        "applied": False,
    }
    return ToolCallResult(
        call_id="",
        name="propose_prose_patch",
        ok=True,
        summary=_truncate(json.dumps(data, ensure_ascii=False)),
        data=data,
    )


class AgentToolRegistry:
    """Single registry for internal agent loops (wraps MCP tools + internal helpers)."""

    def __init__(self) -> None:
        self._tools: dict[str, AgentTool] = {}

    def register(self, tool: AgentTool) -> None:
        self._tools[tool.name] = tool

    def get(self, name: str) -> AgentTool | None:
        return self._tools.get(name)

    def tools_for(
        self,
        ctx: AgentToolContext,
        *,
        allowed_names: set[str] | frozenset[str] | None = None,
    ) -> list[AgentTool]:
        selected: list[AgentTool] = []
        for tool in self._tools.values():
            if allowed_names is not None and tool.name not in allowed_names:
                continue
            if tool.writes and not ctx.allow_writes:
                continue
            if tool.is_web and not ctx.web_enabled:
                continue
            selected.append(tool)
        return selected

    def definitions_for(
        self,
        ctx: AgentToolContext,
        *,
        allowed_names: set[str] | frozenset[str] | None = None,
    ) -> list[dict[str, Any]]:
        return [t.openai_schema() for t in self.tools_for(ctx, allowed_names=allowed_names)]

    async def call(
        self,
        ctx: AgentToolContext,
        req: ToolCallRequest,
        *,
        allowed_names: set[str] | frozenset[str] | None = None,
    ) -> ToolCallResult:
        started = time.perf_counter()
        tool = self._tools.get(req.name)
        if tool is None:
            return ToolCallResult(
                call_id=req.id,
                name=req.name,
                ok=False,
                summary=f"Unknown tool: {req.name}",
                duration_ms=round((time.perf_counter() - started) * 1000, 3),
                error_code="unknown_tool",
            )
        if allowed_names is not None and req.name not in allowed_names:
            return ToolCallResult(
                call_id=req.id,
                name=req.name,
                ok=False,
                summary="This tool is not available for this step.",
                duration_ms=round((time.perf_counter() - started) * 1000, 3),
                error_code="tool_not_allowed",
            )
        if tool.writes and not ctx.allow_writes:
            return ToolCallResult(
                call_id=req.id,
                name=req.name,
                ok=False,
                summary="This run may only read and propose answers.",
                duration_ms=round((time.perf_counter() - started) * 1000, 3),
                error_code="write_not_allowed",
            )
        if tool.is_web and not ctx.web_enabled:
            return ToolCallResult(
                call_id=req.id,
                name=req.name,
                ok=False,
                summary="Web research is turned off for this story.",
                duration_ms=round((time.perf_counter() - started) * 1000, 3),
                error_code="web_disabled",
            )
        try:
            parsed = tool.arguments.model_validate(req.arguments)
        except PydanticValidationError:
            return ToolCallResult(
                call_id=req.id,
                name=req.name,
                ok=False,
                summary="Tool arguments did not match the expected format.",
                duration_ms=round((time.perf_counter() - started) * 1000, 3),
                error_code="invalid_args",
            )
        try:
            with working_in(ctx.branch_id):
                result = await tool.run(ctx, parsed)
        except DomainError as error:
            return ToolCallResult(
                call_id=req.id,
                name=req.name,
                ok=False,
                summary=str(error),
                duration_ms=round((time.perf_counter() - started) * 1000, 3),
                error_code=error.code,
            )
        return ToolCallResult(
            call_id=req.id,
            name=req.name,
            ok=result.ok,
            summary=result.summary,
            data=result.data,
            duration_ms=round((time.perf_counter() - started) * 1000, 3),
            error_code=result.error_code,
        )


def default_agent_tool_registry() -> AgentToolRegistry:
    registry = AgentToolRegistry()
    for tool in mcp_tools.READ_TOOLS:
        registry.register(_wrap_mcp_tool(tool))
    registry.register(_wrap_mcp_tool(mcp_tools.SUGGEST_TOOL))
    registry.register(
        AgentTool(
            name="search_passages",
            description="Find matching excerpts in the author's texts for this story.",
            arguments=SearchPassagesArgs,
            run=_search_passages,
        )
    )
    registry.register(
        AgentTool(
            name="impact_preview",
            description="Check what scenes, rules, beliefs, and texts depend on an entry or waiting proposal.",
            arguments=ImpactPreviewArgs,
            run=_impact_preview,
        )
    )
    registry.register(
        AgentTool(
            name="run_checks",
            description="Run deterministic story rules and checks against current canon or a draft.",
            arguments=RunChecksArgs,
            run=_run_checks,
        )
    )
    registry.register(
        AgentTool(
            name="propose_prose_patch",
            description="Propose a targeted inline replacement tied to a quote. Does not apply until accepted.",
            arguments=ProposeProsePatchArgs,
            run=_propose_prose_patch,
        )
    )
    return registry
