"""Unit tests for ADR-029: <think> stripping, streaming filter, prompt roles, reasoning_effort, and gateway safety hook."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from openai import BadRequestError
from pydantic import BaseModel

from backend.adapters.ai import OpenAIGateway, stream_text
from backend.domain.ai_routing import ModelRole, ThinkStreamFilter, strip_thinking
from backend.domain.content_safety import ContentSafetyBlockedError, SafetySurface
from backend.domain.prompts import PROMPTS, prompt_role
from backend.domain.providers import (
    set_request_model,
    set_request_provider_spec,
    set_request_reasoning_effort,
)
from backend.ports import ImageInput

pytestmark = pytest.mark.unit


class _Answer(BaseModel):
    answer: str


def _bad_request(message: str) -> BadRequestError:
    req = httpx.Request("POST", "https://api.example.com/v1/chat/completions")
    resp = httpx.Response(400, request=req, json={"error": {"message": message}})
    return BadRequestError(message, response=resp, body={"error": {"message": message}})


def _completion(content: str) -> Any:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason="stop")],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
    )


def test_strip_thinking_preserves_plain_prose_and_removes_blocks() -> None:
    assert strip_thinking("She crossed the courtyard.") == "She crossed the courtyard."
    assert (
        strip_thinking("<think>Internal plan with {braces}</think>\n\nThe rain stopped.")
        == "The rain stopped."
    )
    assert strip_thinking('<THINK>uppercase</THINK>{"answer": "ok"}') == '{"answer": "ok"}'
    # Truncated unclosed think tag does not leak reasoning text.
    assert strip_thinking("Prose first.<think>truncated reasoning") == "Prose first."


def test_think_stream_filter_handles_split_tags_across_chunks() -> None:
    flt = ThinkStreamFilter()
    chunks = ["<th", "ink>hidden {json}", " plan</th", "ink>\n\nHel", "lo <wor", "ld>!"]
    emitted = [flt.feed(chunk) for chunk in chunks]
    tail = flt.flush()
    assert "".join(emitted) + tail == "Hello <world>!"


def test_think_stream_filter_streams_plain_text_without_buffering_delay() -> None:
    flt = ThinkStreamFilter()
    assert flt.feed("Once upon ") == "Once upon "
    assert flt.feed("a time") == "a time"
    assert flt.flush() == ""


def test_every_prompt_declares_expected_model_role() -> None:
    assert len(PROMPTS) >= 40
    assert prompt_role("scene-draft") is ModelRole.DRAFT
    assert prompt_role("inline-comment-assist") is ModelRole.AGENT
    assert prompt_role("what-if-sandbox-agent") is ModelRole.AGENT
    assert prompt_role("check-viewpoint") is ModelRole.CHECK
    assert prompt_role("subagent-bundle-audit") is ModelRole.CHECK
    assert prompt_role("falsify-findings") is ModelRole.CHECK
    assert prompt_role("plan-corrections") is ModelRole.CHECK
    assert prompt_role("describe-picture") is ModelRole.VISION
    assert prompt_role("check-pictures") is ModelRole.VISION
    assert prompt_role("visual-continuity-check") is ModelRole.VISION
    assert prompt_role("read-scene") is ModelRole.EXTRACT
    assert prompt_role("scene-summary") is ModelRole.EXTRACT
    assert prompt_role("lora-training-caption") is ModelRole.EXTRACT
    for spec in PROMPTS.values():
        assert isinstance(spec.role, ModelRole)


@pytest.mark.asyncio
async def test_prompted_structured_output_strips_think_braces_and_retries_reasoning_effort() -> (
    None
):
    calls: list[dict[str, Any]] = []

    class _Completions:
        async def create(self, **kwargs: Any) -> Any:
            calls.append(dict(kwargs))
            if "reasoning_effort" in kwargs:
                raise _bad_request("Unknown parameter: reasoning_effort")
            return _completion('<think>consider {"not": "the answer"}</think>\n{"answer": "yes"}')

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=_Completions()))
    parsed, _ = await OpenAIGateway._prompted(
        fake_client,
        "deepseek-v4.1-flash",
        [{"role": "user", "content": "Say yes."}],
        _Answer,
        reasoning_effort="low",
    )
    assert parsed == _Answer(answer="yes")
    assert len(calls) == 2
    assert calls[0]["reasoning_effort"] == "low"
    assert "reasoning_effort" not in calls[1]


@pytest.mark.asyncio
async def test_stream_text_suppresses_think_chunks_and_retries_reasoning_effort() -> None:
    calls: list[dict[str, Any]] = []

    class _FakeStream:
        def __init__(self, pieces: list[str]) -> None:
            self._pieces = pieces

        async def __aenter__(self) -> _FakeStream:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        def __aiter__(self) -> Any:
            async def _gen() -> Any:
                for p in self._pieces:
                    yield SimpleNamespace(
                        choices=[
                            SimpleNamespace(delta=SimpleNamespace(content=p), finish_reason=None)
                        ],
                        usage=None,
                    )
                yield SimpleNamespace(
                    choices=[
                        SimpleNamespace(delta=SimpleNamespace(content=None), finish_reason="stop")
                    ],
                    usage=SimpleNamespace(prompt_tokens=12, completion_tokens=8),
                )

            return _gen()

    class _Completions:
        async def create(self, **kwargs: Any) -> Any:
            calls.append(dict(kwargs))
            if "reasoning_effort" in kwargs:
                raise _bad_request("Unsupported parameter: reasoning_effort")
            return _FakeStream(["<thi", "nk>secret plan</thi", "nk>\n\nThe door ", "opened."])

    received: list[str] = []

    async def on_text(piece: str) -> None:
        received.append(piece)

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=_Completions()))
    result = await stream_text(
        fake_client,
        model="deepseek-v4.1-flash",
        messages=[{"role": "user", "content": "Write."}],
        max_tokens=200,
        on_text=on_text,
        reasoning_effort="medium",
    )
    assert result.text == "The door opened."
    assert "".join(received) == "The door opened."
    # Thinking chunks still triggered empty ticks for cancellation liveness.
    assert "" in received
    assert len(calls) == 2
    assert calls[0]["reasoning_effort"] == "medium"
    assert "reasoning_effort" not in calls[1]


@pytest.mark.asyncio
async def test_gateway_invokes_safety_hook_before_calling_provider() -> None:
    called_provider = False

    class _BlockingSafety:
        enabled = True

        async def check_text(self, text: str, *, surface: str, **kwargs: Any) -> Any:
            del text, kwargs
            raise ContentSafetyBlockedError(
                "blocked", categories=("sexual/minors",), surface=SafetySurface(surface)
            )

        async def check_image(
            self, data: bytes, *, content_type: str, surface: str, **kwargs: Any
        ) -> Any:
            del data, content_type, surface, kwargs
            return None

    class _Completions:
        async def create(self, **kwargs: Any) -> Any:
            nonlocal called_provider
            called_provider = True
            return _completion("should not reach")

    gw = OpenAIGateway(api_key="test-key", default_model="test-model", image_input=True)
    gw._client = SimpleNamespace(chat=SimpleNamespace(completions=_Completions()))
    gw.attach_safety(_BlockingSafety())
    set_request_model(None)
    set_request_reasoning_effort(None)
    set_request_provider_spec(None)

    with pytest.raises(ContentSafetyBlockedError) as exc_info:
        await gw.generate_text(
            messages=[{"role": "user", "content": "unsafe"}],
            max_tokens=100,
            images=[ImageInput(ref="img_1", data=b"\x89PNG\r\n\x1a\n", content_type="image/png")],
        )
    assert exc_info.value.status_code == 422
    assert exc_info.value.extensions["categories"] == ["sexual/minors"]
    assert called_provider is False
