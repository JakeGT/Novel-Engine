"""Bounded internal agent loop runner with compaction, progress checks, and redacted trace (ADR-027)."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any, Protocol

from backend.adapters.system import uuid7
from backend.core.logging import log_event
from backend.domain.agent_harness import (
    AgentBudget,
    AgentRunEvent,
    AgentRunMode,
    AgentRunRecord,
    AgentRunStatus,
    ToolCallResult,
    plain_tool_label,
)
from backend.domain.identity import AccessScope, utcnow
from backend.ports import AIGateway, AIUsage
from backend.services.agent_tools import AgentToolContext, AgentToolRegistry
from backend.services.provider_route import resolve_provider

logger = logging.getLogger(__name__)


class AgentRunStore(Protocol):
    async def save_run(self, run: AgentRunRecord) -> None: ...
    async def append_event(self, event: AgentRunEvent) -> None: ...
    async def get_run(
        self, workspace_id: str, project_id: str, run_id: str
    ) -> AgentRunRecord | None: ...
    async def list_events(
        self, workspace_id: str, project_id: str, run_id: str
    ) -> list[AgentRunEvent]: ...
    async def list_runs(
        self,
        workspace_id: str,
        project_id: str,
        *,
        job_id: str | None = None,
        limit: int = 30,
    ) -> list[AgentRunRecord]: ...


@dataclass(frozen=True)
class AgentRunOutcome:
    run: AgentRunRecord
    text: str
    events: tuple[AgentRunEvent, ...]
    tool_results: tuple[ToolCallResult, ...]
    verify_issues: tuple[str, ...] = ()
    model: str = ""
    cached_prompt_tokens: int = 0
    cost_usd: float | None = None


def _compact_messages(
    messages: list[dict[str, Any]],
    *,
    summary_lines: list[str],
    keep_tail: int = 4,
) -> list[dict[str, Any]]:
    """Keep system prompt, initial user prompt, a short step ledger, and an intact tail.

    Never splits between an ``assistant`` tool-call message and its ``tool`` results,
    and avoids injecting a mid-conversation ``system`` role that some providers reject.
    """
    if len(messages) <= keep_tail + 2:
        return list(messages)
    split = max(2, len(messages) - keep_tail)
    while split > 2 and messages[split].get("role") == "tool":
        split -= 1
    if split <= 2:
        return list(messages)
    head = messages[:2]
    tail = messages[split:]
    note = "Earlier tool steps summary (compact ledger):\n" + (
        "\n".join(summary_lines[-12:]) if summary_lines else "None."
    )
    return [*head, {"role": "user", "content": note}, *tail]


def _args_digest(name: str, arguments: dict[str, Any]) -> str:
    raw = json.dumps({"n": name, "a": arguments}, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class AgentLoopRunner:
    """Runs one bounded tool-calling loop with redacted step events and strict limits."""

    def __init__(
        self,
        *,
        ai: AIGateway,
        tools: AgentToolRegistry,
        store: AgentRunStore,
        container_provider: Callable[[], Any],
        settings: Any,
        credentials: Any = None,
        usage: Any = None,
        model: str | None = None,
    ) -> None:
        self._ai = ai
        self._tools = tools
        self._store = store
        self._container_provider = container_provider
        self._settings = settings
        self._credentials = credentials
        self._usage = usage
        self._model = model

    async def run(
        self,
        scope: AccessScope,
        *,
        mode: AgentRunMode,
        system_prompt: str,
        user_prompt: str,
        branch_id: str | None = None,
        target_kind: str | None = None,
        target_id: str | None = None,
        job_id: str | None = None,
        budget: AgentBudget | None = None,
        allow_writes: bool = False,
        web_enabled: bool = False,
        allowed_tools: set[str] | frozenset[str] | None = None,
        max_tokens_per_turn: int = 2048,
        verify_fn: Callable[[str], Awaitable[list[str]]] | None = None,
        is_cancelled: Callable[[], Awaitable[bool]] | None = None,
        on_step: Callable[[str, int], Awaitable[None]] | None = None,
    ) -> AgentRunOutcome:
        workspace_id = scope.workspace_id or ""
        project_id = scope.project_id or ""
        budget = budget or AgentBudget()
        run_id = f"run_{uuid7()}"
        run = AgentRunRecord(
            workspace_id=workspace_id,
            project_id=project_id,
            id=run_id,
            mode=mode,
            status=AgentRunStatus.RUNNING,
            branch_id=branch_id,
            target_kind=target_kind,
            target_id=target_id,
            job_id=job_id,
            actor_user_id=scope.actor_user_id,
        )
        await self._store.save_run(run)

        events: list[AgentRunEvent] = []
        seq = 0

        async def emit(
            kind: str,
            name: str,
            outcome: str,
            label: str,
            *,
            duration_ms: float = 0.0,
            tokens_delta: int = 0,
        ) -> None:
            nonlocal seq
            seq += 1
            evt = AgentRunEvent(
                workspace_id=workspace_id,
                project_id=project_id,
                run_id=run_id,
                seq=seq,
                kind=kind,
                name=name,
                outcome=outcome,
                label=label,
                duration_ms=duration_ms,
                tokens_delta=tokens_delta,
            )
            events.append(evt)
            await self._store.append_event(evt)

        api_key: str | None = None
        base_url: str | None = None
        sink: Any = None
        ctx = AgentToolContext(
            container=self._container_provider(),
            scope=scope,
            branch_id=branch_id,
            allow_writes=allow_writes,
            web_enabled=web_enabled,
            run_id=run_id,
            correlation_id=scope.correlation_id,
        )
        tool_defs = self._tools.definitions_for(ctx, allowed_names=allowed_tools)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        summary_lines: list[str] = []
        collected: list[ToolCallResult] = []
        last_failed_sig: str | None = None
        last_verify_sig: str | None = None
        repair_cycles = 0
        final_text = ""
        verify_issues: list[str] = []
        last_model = self._model or ""
        total_cached = 0
        total_cost: float | None = None
        status = AgentRunStatus.SUCCEEDED
        error_code: str | None = None
        summary_text = ""

        try:
            if self._credentials is not None or self._usage is not None:
                _, api_key, base_url, sink = await resolve_provider(
                    settings=self._settings,
                    credentials=self._credentials,
                    usage=self._usage,
                    scope=scope,
                    estimated_tokens=min(budget.max_tokens, 2000),
                    idempotency_key=f"{run_id}:start",
                    role="agent",
                )

            for round_num in range(1, budget.max_rounds + 1):
                if is_cancelled is not None and await is_cancelled():
                    status = AgentRunStatus.CANCELLED
                    summary_text = "Stopped at your request."
                    await emit("status", "cancel", "stopped", summary_text)
                    break

                total_tokens = run.prompt_tokens + run.completion_tokens
                if total_tokens >= budget.max_tokens:
                    status = AgentRunStatus.STOPPED_BUDGET
                    error_code = "token_budget"
                    summary_text = "Stopped after reaching the word limit for this run."
                    await emit("status", "budget", "stopped", summary_text)
                    break

                if round_num > 1 and self._usage is not None:
                    await self._usage.ensure_within_limits(
                        workspace_id=workspace_id,
                        actor_user_id=scope.actor_user_id,
                        estimated_tokens=min(max_tokens_per_turn, budget.max_tokens - total_tokens),
                        idempotency_key=f"{run_id}:r{round_num}",
                    )

                if len(messages) > budget.compact_after_messages:
                    messages = _compact_messages(messages, summary_lines=summary_lines)
                    await emit(
                        "compact",
                        "compact",
                        "ok",
                        "Trimmed older step details to stay within limits",
                    )

                if on_step is not None:
                    await on_step(
                        "Thinking through the next step",
                        min(92, 10 + int(80 * round_num / max(1, budget.max_rounds))),
                    )

                turn = await self._ai.generate_tool_turn(
                    messages=messages,
                    tools=tool_defs,
                    max_tokens=max_tokens_per_turn,
                    model=self._model,
                    api_key=api_key,
                    base_url=base_url,
                )
                if turn.model:
                    last_model = turn.model
                total_cached += turn.cached_prompt_tokens
                if turn.cost_usd is not None:
                    total_cost = (total_cost or 0.0) + turn.cost_usd
                turn_tokens = turn.prompt_tokens + turn.completion_tokens
                run = replace(
                    run,
                    rounds_used=round_num,
                    prompt_tokens=run.prompt_tokens + turn.prompt_tokens,
                    completion_tokens=run.completion_tokens + turn.completion_tokens,
                )
                if sink is not None and turn_tokens > 0:
                    await sink(
                        AIUsage(
                            prompt_tokens=turn.prompt_tokens,
                            completion_tokens=turn.completion_tokens,
                            cached_prompt_tokens=turn.cached_prompt_tokens,
                            cost_usd=turn.cost_usd,
                        ),
                        turn.model or self._model or "",
                        idempotency_key=f"{run_id}:r{round_num}",
                    )
                await self._store.save_run(run)

                if not turn.tool_calls:
                    final_text = turn.text
                    if verify_fn is None:
                        summary_text = "Finished."
                        break
                    verify_issues = await verify_fn(final_text)
                    if not verify_issues:
                        await emit("check", "verify", "ok", "Checks passed")
                        summary_text = "Finished with checks passing."
                        break
                    await emit(
                        "check",
                        "verify",
                        "refused",
                        f"Checks found {len(verify_issues)} issue"
                        f"{'' if len(verify_issues) == 1 else 's'} to fix",
                    )
                    verify_sig = hashlib.sha256(
                        "\n".join(sorted(verify_issues)).encode("utf-8")
                    ).hexdigest()[:16]
                    if verify_sig == last_verify_sig:
                        status = AgentRunStatus.STOPPED_NO_PROGRESS
                        error_code = "no_progress"
                        summary_text = "Stopped because the same issues came back unchanged."
                        await emit("status", "no_progress", "stopped", summary_text)
                        break
                    last_verify_sig = verify_sig
                    if repair_cycles >= budget.max_repair_cycles:
                        status = AgentRunStatus.STOPPED_BUDGET
                        error_code = "repair_limit"
                        summary_text = "Stopped after reaching the fix-attempt limit."
                        await emit("status", "repair_limit", "stopped", summary_text)
                        break
                    repair_cycles += 1
                    messages.append({"role": "assistant", "content": final_text})
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "Checks found these issues. Please revise and fix them:\n- "
                                + "\n- ".join(verify_issues[:10])
                            ),
                        }
                    )
                    continue

                assistant_msg: dict[str, Any] = {
                    "role": "assistant",
                    "content": turn.text or "",
                    "tool_calls": [
                        {
                            "id": req.id,
                            "type": "function",
                            "function": {
                                "name": req.name,
                                "arguments": json.dumps(req.arguments, ensure_ascii=False),
                            },
                        }
                        for req in turn.tool_calls
                    ],
                }
                messages.append(assistant_msg)

                stop_loop = False
                for req in turn.tool_calls:
                    if run.tool_calls_used >= budget.max_tool_calls:
                        status = AgentRunStatus.STOPPED_BUDGET
                        error_code = "tool_budget"
                        summary_text = "Stopped after reaching the step limit for this run."
                        await emit("status", "tool_budget", "stopped", summary_text)
                        stop_loop = True
                        break
                    registered = self._tools.get(req.name)
                    if registered is not None and registered.is_web:
                        run = replace(run, web_touched=True)
                    result = await self._tools.call(ctx, req, allowed_names=allowed_tools)
                    collected.append(result)
                    run = replace(run, tool_calls_used=run.tool_calls_used + 1)
                    as_known = req.name == "read_entry" and bool(req.arguments.get("as_known_by"))
                    await emit(
                        "tool_call",
                        req.name,
                        "ok" if result.ok else "refused",
                        plain_tool_label(req.name, ok=result.ok, as_known_by=as_known),
                        duration_ms=result.duration_ms,
                        tokens_delta=turn_tokens if req is turn.tool_calls[0] else 0,
                    )
                    summary_lines.append(
                        f"- {req.name}: {'ok' if result.ok else result.error_code or 'failed'}"
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": req.id,
                            "name": req.name,
                            "content": result.summary,
                        }
                    )
                    if not result.ok:
                        sig = _args_digest(req.name, req.arguments)
                        if sig == last_failed_sig:
                            status = AgentRunStatus.STOPPED_NO_PROGRESS
                            error_code = "no_progress"
                            summary_text = (
                                "Stopped because the same step failed twice without progress."
                            )
                            await emit("status", "no_progress", "stopped", summary_text)
                            stop_loop = True
                            break
                        last_failed_sig = sig
                    else:
                        last_failed_sig = None
                await self._store.save_run(run)
                if stop_loop:
                    break
            else:
                status = AgentRunStatus.STOPPED_BUDGET
                error_code = "round_limit"
                summary_text = "Stopped after reaching the step limit for this run."
                await emit("status", "round_limit", "stopped", summary_text)
        except Exception as error:
            from backend.domain.jobs import JobCancelled

            if isinstance(error, JobCancelled):
                status = AgentRunStatus.CANCELLED
                error_code = None
                summary_text = "Stopped at your request."
                await emit("status", "cancel", "stopped", summary_text)
                run = replace(
                    run,
                    status=status,
                    error_code=None,
                    summary=summary_text,
                    finished_at=utcnow(),
                )
                await self._store.save_run(run)
                raise
            status = AgentRunStatus.FAILED
            error_code = type(error).__name__
            summary_text = "The run stopped because something went wrong."
            await emit("status", "error", "error", summary_text)
            log_event(
                logger,
                "agent_run.failed",
                level=logging.WARNING,
                run_id=run_id,
                mode=mode.value,
                error_type=error_code,
            )
            run = replace(
                run,
                status=status,
                error_code=error_code,
                summary=summary_text,
                finished_at=utcnow(),
            )
            await self._store.save_run(run)
            raise

        run = replace(
            run,
            status=status,
            error_code=error_code,
            summary=summary_text,
            finished_at=utcnow(),
        )
        await self._store.save_run(run)
        log_event(
            logger,
            "agent_run.finished",
            run_id=run_id,
            mode=mode.value,
            status=status.value,
            rounds=run.rounds_used,
            tool_calls=run.tool_calls_used,
            prompt_tokens=run.prompt_tokens,
            completion_tokens=run.completion_tokens,
            web_touched=run.web_touched,
        )
        return AgentRunOutcome(
            run=run,
            text=final_text,
            events=tuple(events),
            tool_results=tuple(collected),
            verify_issues=tuple(verify_issues),
            model=last_model,
            cached_prompt_tokens=total_cached,
            cost_usd=total_cost,
        )
