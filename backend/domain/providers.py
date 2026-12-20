"""The AI providers a workspace can connect with its own key.

Every provider here is reached through its OpenAI-compatible endpoint, so one
adapter serves them all. What differs is the address, how the key is obtained,
and how reliably the provider can be made to answer in a required shape:

- ``schema``: the provider enforces a JSON schema itself (strict structured output).
- ``prompted``: the shape is described in the prompt and the answer is validated
  here. Used where the provider's compatible endpoint ignores or lacks schemas.

A provider marked ``schema`` still falls back to ``prompted`` when it refuses a
schema for the chosen model, so a model without that feature remains usable.

Default models are suggestions only. Model names change often; the product reads
the live list from the provider with the workspace's key and lets the owner choose.
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum


class StructuredMode(StrEnum):
    SCHEMA = "schema"
    PROMPTED = "prompted"


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    label: str
    base_url: str
    structured: StructuredMode
    # Where an owner creates a key, shown beside the key field.
    key_url: str
    # A sensible starting model, or None when the owner must choose one.
    default_model: str | None
    note: str = ""
    # SCN-002: whether a stream is asked to end with what it used
    # (``stream_options.include_usage``). A provider that refuses it is asked again
    # without it, and the use is then estimated.
    stream_usage: bool = True
    # Where a key is checked when it is saved. None = the models list through the
    # OpenAI-compatible client. OpenRouter's list answers 200 for any key, so it is
    # checked at ``GET /key``; Anthropic's own list wants its own headers.
    key_check_path: str | None = None
    # The headers a plain check at ``key_check_path`` sends: the key as a bearer token,
    # or in ``x-api-key`` with these extra headers (Anthropic).
    key_check_header: str = "bearer"
    key_check_extra: tuple[tuple[str, str], ...] = ()
    # Custom OpenAI-compatible endpoints (ADR-029) declare their own image/stream flags.
    supports_images: bool | None = None
    supports_streaming: bool = True


PROVIDERS: tuple[ProviderSpec, ...] = (
    ProviderSpec(
        id="openrouter",
        label="OpenRouter",
        base_url="https://openrouter.ai/api/v1",
        structured=StructuredMode.SCHEMA,
        key_url="https://openrouter.ai/keys",
        default_model="anthropic/claude-sonnet-5.5",
        note="One key for models from many companies.",
        key_check_path="/key",
    ),
    ProviderSpec(
        id="anthropic",
        label="Anthropic (Claude)",
        base_url="https://api.anthropic.com/v1/",
        structured=StructuredMode.PROMPTED,
        key_url="https://console.anthropic.com/settings/keys",
        default_model="claude-sonnet-5-5",
        key_check_path="/models?limit=1",
        key_check_header="x-api-key",
        key_check_extra=(("anthropic-version", "2023-06-01"),),
    ),
    ProviderSpec(
        id="openai",
        label="OpenAI",
        base_url="https://api.openai.com/v1",
        structured=StructuredMode.SCHEMA,
        key_url="https://platform.openai.com/api-keys",
        default_model=None,
    ),
    ProviderSpec(
        id="google",
        label="Google (Gemini)",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        structured=StructuredMode.SCHEMA,
        key_url="https://aistudio.google.com/apikey",
        default_model=None,
    ),
    ProviderSpec(
        id="xai",
        label="xAI (Grok)",
        base_url="https://api.x.ai/v1",
        structured=StructuredMode.SCHEMA,
        key_url="https://console.x.ai",
        default_model=None,
    ),
    ProviderSpec(
        id="mistral",
        label="Mistral",
        base_url="https://api.mistral.ai/v1",
        structured=StructuredMode.SCHEMA,
        key_url="https://console.mistral.ai/api-keys",
        default_model="mistral-large-latest",
    ),
    ProviderSpec(
        id="deepseek",
        label="DeepSeek",
        base_url="https://api.deepseek.com",
        structured=StructuredMode.PROMPTED,
        key_url="https://platform.deepseek.com/api_keys",
        default_model="deepseek-chat",
    ),
)

_BY_ID = {spec.id: spec for spec in PROVIDERS}


def provider_spec(provider_id: str) -> ProviderSpec | None:
    return _BY_ID.get(provider_id)


def spec_for_base_url(base_url: str | None) -> ProviderSpec | None:
    if not base_url:
        return None
    wanted = base_url.rstrip("/")
    active_custom = _request_provider_spec.get()
    if active_custom is not None and active_custom.base_url.rstrip("/") == wanted:
        return active_custom
    return next((spec for spec in PROVIDERS if spec.base_url.rstrip("/") == wanted), None)


# The model chosen for the workspace whose request is being served. Set once the
# provider route is resolved, read by the gateway; None means "use the configured
# default" (a self-hosted copy, where the operator sets the model).
_request_model: ContextVar[str | None] = ContextVar("ai_request_model", default=None)
# Optional reasoning_effort for the resolved role route (ADR-029); None / "default" omits it.
_request_reasoning_effort: ContextVar[str | None] = ContextVar(
    "ai_request_reasoning_effort", default=None
)
# Active custom endpoint spec for the request, when a role routes to ``custom:<id>`` (ADR-029).
_request_provider_spec: ContextVar[ProviderSpec | None] = ContextVar(
    "ai_request_provider_spec", default=None
)


def set_request_model(model: str | None) -> None:
    _request_model.set(model)


def request_model() -> str | None:
    return _request_model.get()


def set_request_reasoning_effort(effort: str | None) -> None:
    cleaned = (effort or "").strip().lower()
    _request_reasoning_effort.set(None if not cleaned or cleaned == "default" else cleaned)


def request_reasoning_effort() -> str | None:
    return _request_reasoning_effort.get()


def set_request_provider_spec(spec: ProviderSpec | None) -> None:
    _request_provider_spec.set(spec)


def request_provider_spec() -> ProviderSpec | None:
    return _request_provider_spec.get()


_request_safety_scope: ContextVar[tuple[str, str]] = ContextVar(
    "request_safety_scope", default=("", "")
)


def set_request_safety_scope(workspace_id: str = "", project_id: str = "") -> None:
    _request_safety_scope.set((workspace_id, project_id))


def request_safety_scope() -> tuple[str, str]:
    return _request_safety_scope.get()
