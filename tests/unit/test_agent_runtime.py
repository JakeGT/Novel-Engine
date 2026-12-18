"""Unit tests for bounded AgentLoopRunner, compaction, no-progress detection, and tool fallback."""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from backend.adapters.agent_run_store import InMemoryAgentRunStore
from backend.domain.agent_harness import (
    AgentBudget,
    AgentRunMode,
    AgentRunStatus,
    ToolCallRequest,
    ToolCallResult,
    ToolTurnResponse,
)
from backend.domain.identity import AccessScope, AuthMode
from backend.services.agent_runtime import AgentLoopRunner
from backend.services.agent_tools import AgentTool, AgentToolRegistry
from tests.doubles import ScriptedAIGateway

pytestmark = pytest.mark.unit


class _EchoArgs(BaseModel):
    word: str


def _scope() -> AccessScope:
    return AccessScope(
        actor_user_id="usr_1",
        auth_mode=AuthMode.LOCAL,
        workspace_id="ws_1",
        project_id="prj_1",
    )


def _registry(*, fail: bool = False, is_web: bool = False) -> AgentToolRegistry:
    reg = AgentToolRegistry()

    async def _run(ctx: object, args: BaseModel) -> ToolCallResult:
        assert isinstance(args, _EchoArgs)
        if fail:
            return ToolCallResult(
                call_id="", name="echo_tool", ok=False, summary="Nope", error_code="boom"
            )
        return ToolCallResult(call_id="", name="echo_tool", ok=True, summary=f"echo:{args.word}")

    reg.register(
        AgentTool(
            name="echo_tool",
            description="Echo a word.",
            arguments=_EchoArgs,
            run=_run,
            is_web=is_web,
        )
    )
    return reg


@pytest.mark.anyio
async def test_stops_on_repeated_failed_tool_call() -> None:
    ai = ScriptedAIGateway(
        [
            ToolTurnResponse(
                tool_calls=(
                    ToolCallRequest(id="c1", name="echo_tool", arguments={"word": "secret"}),
                ),
                prompt_tokens=10,
                completion_tokens=5,
            ),
            ToolTurnResponse(
                tool_calls=(
                    ToolCallRequest(id="c2", name="echo_tool", arguments={"word": "secret"}),
                ),
                prompt_tokens=10,
                completion_tokens=5,
            ),
        ]
    )
    store = InMemoryAgentRunStore()
    runner = AgentLoopRunner(
        ai=ai, tools=_registry(fail=True), store=store, container_provider=dict, settings=object()
    )
    outcome = await runner.run(
        _scope(),
        mode=AgentRunMode.INTERACTIVE,
        system_prompt="sys",
        user_prompt="usr",
        budget=AgentBudget(max_rounds=5),
    )
    assert outcome.run.status is AgentRunStatus.STOPPED_NO_PROGRESS
    assert outcome.run.error_code == "no_progress"
    assert outcome.run.tool_calls_used == 2
    # Ensure secret story words never appear in redacted step event labels.
    assert all("secret" not in evt.label for evt in outcome.events)


@pytest.mark.anyio
async def test_stops_on_token_budget_and_compacts_long_history() -> None:
    ai = ScriptedAIGateway(
        [
            ToolTurnResponse(
                tool_calls=(ToolCallRequest(id="c1", name="echo_tool", arguments={"word": "one"}),),
                prompt_tokens=50,
                completion_tokens=10,
            ),
            ToolTurnResponse(
                tool_calls=(ToolCallRequest(id="c2", name="echo_tool", arguments={"word": "two"}),),
                prompt_tokens=50,
                completion_tokens=10,
            ),
            ToolTurnResponse(text="done", prompt_tokens=50, completion_tokens=10),
        ]
    )
    store = InMemoryAgentRunStore()
    runner = AgentLoopRunner(
        ai=ai, tools=_registry(), store=store, container_provider=dict, settings=object()
    )
    outcome = await runner.run(
        _scope(),
        mode=AgentRunMode.INTERACTIVE,
        system_prompt="sys",
        user_prompt="usr",
        budget=AgentBudget(max_rounds=5, max_tokens=110, compact_after_messages=3),
    )
    assert outcome.run.status is AgentRunStatus.STOPPED_BUDGET
    assert outcome.run.error_code == "token_budget"
    assert any(evt.kind == "compact" for evt in outcome.events)


@pytest.mark.anyio
async def test_verify_repair_and_web_taint_tracking() -> None:
    calls = 0

    async def verify(text: str) -> list[str]:
        nonlocal calls
        calls += 1
        return ["Missing Lantern."] if "lantern" not in text.lower() else []

    ai = ScriptedAIGateway(
        [
            ToolTurnResponse(
                tool_calls=(ToolCallRequest(id="c1", name="echo_tool", arguments={"word": "hi"}),),
                prompt_tokens=20,
                completion_tokens=5,
            ),
            ToolTurnResponse(
                text="Mara walked onto the quay.", prompt_tokens=20, completion_tokens=6
            ),
            ToolTurnResponse(
                text="Mara carried the lantern onto the quay.",
                prompt_tokens=25,
                completion_tokens=8,
            ),
        ]
    )
    store = InMemoryAgentRunStore()
    runner = AgentLoopRunner(
        ai=ai,
        tools=_registry(is_web=True),
        store=store,
        container_provider=dict,
        settings=object(),
    )
    outcome = await runner.run(
        _scope(),
        mode=AgentRunMode.VERIFY_REPAIR,
        system_prompt="sys",
        user_prompt="Draft scene",
        web_enabled=True,
        budget=AgentBudget(max_rounds=5, max_repair_cycles=2),
        verify_fn=verify,
    )
    assert outcome.run.status is AgentRunStatus.SUCCEEDED
    assert outcome.run.web_touched is True
    assert calls == 2
    assert "lantern" in outcome.text.lower()
    persisted = await store.get_run("ws_1", "prj_1", outcome.run.id)
    assert persisted is not None and persisted.web_touched is True
    assert all("quay" not in evt.label for evt in outcome.events)


@pytest.mark.anyio
async def test_tool_disabled_when_web_is_off() -> None:
    reg = _registry(is_web=True)
    ai = ScriptedAIGateway(
        [
            ToolTurnResponse(
                tool_calls=(ToolCallRequest(id="c1", name="echo_tool", arguments={"word": "x"}),),
            ),
            ToolTurnResponse(text="stopped safely"),
        ]
    )
    store = InMemoryAgentRunStore()
    runner = AgentLoopRunner(
        ai=ai, tools=reg, store=store, container_provider=dict, settings=object()
    )
    outcome = await runner.run(
        _scope(),
        mode=AgentRunMode.INTERACTIVE,
        system_prompt="sys",
        user_prompt="usr",
        web_enabled=False,
        budget=AgentBudget(max_rounds=3),
    )
    assert outcome.tool_results[0].ok is False
    assert outcome.tool_results[0].error_code == "web_disabled"
    assert outcome.text == "stopped safely"


@pytest.mark.anyio
async def test_openai_gateway_tool_turn_prompted_fallback() -> None:
    from types import SimpleNamespace

    from backend.adapters.ai import OpenAIGateway

    calls: list[dict[str, object]] = []

    class _Completions:
        async def create(self, **kwargs: object) -> object:
            calls.append(kwargs)
            if "tools" in kwargs:
                import httpx
                from openai import BadRequestError

                req = httpx.Request("POST", "https://example.com/v1/chat/completions")
                resp = httpx.Response(400, request=req)
                raise BadRequestError("tools unsupported", response=resp, body=None)
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content='{"reply":"All set.","tool_calls":[]}')
                    )
                ],
                usage=SimpleNamespace(prompt_tokens=12, completion_tokens=6),
            )

    gw = OpenAIGateway(
        api_key="test-key",
        default_model="test-model",
        base_url="https://example.com/v1",
    )
    gw._client = SimpleNamespace(chat=SimpleNamespace(completions=_Completions()))
    turn = await gw.generate_tool_turn(
        messages=[{"role": "user", "content": "Hello"}],
        tools=[{"type": "function", "function": {"name": "search_entries", "parameters": {}}}],
    )
    assert turn.used_prompted_fallback is True
    assert turn.text == "All set."
    assert len(calls) == 2
