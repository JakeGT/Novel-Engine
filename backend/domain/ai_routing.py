"""Per-role model routing, custom OpenAI-compatible endpoints, and thinking-tag filtering (ADR-029).

Storage-neutral domain definitions shared by prompt specs, routing services, the AI
gateway, send previews, and API DTOs.
"""

from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from backend.domain.identity import utcnow


class ModelRole(StrEnum):
    """The five task roles a workspace or project can route to distinct models."""

    DRAFT = "draft"
    AGENT = "agent"
    CHECK = "check"
    EXTRACT = "extract"
    VISION = "vision"


class ReasoningEffort(StrEnum):
    """Optional reasoning-effort hint sent only when not ``DEFAULT``."""

    DEFAULT = "default"
    NONE = "none"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


ROLE_LABELS: dict[ModelRole, str] = {
    ModelRole.DRAFT: "Prose drafting",
    ModelRole.AGENT: "Agents & inline comments",
    ModelRole.CHECK: "Continuity checks & audits",
    ModelRole.EXTRACT: "Reading back & summaries",
    ModelRole.VISION: "Pictures & visual checks",
}

ROLE_DESCRIPTIONS: dict[ModelRole, str] = {
    ModelRole.DRAFT: "Writes scene prose in the studio.",
    ModelRole.AGENT: "Multi-step tool-calling tasks (inline comments, what-if explorer, agentic drafting).",
    ModelRole.CHECK: "Continuity passes, subagent audits, finding verification, and correction plans.",
    ModelRole.EXTRACT: "High-volume structured reading, scene summaries, plan cards, and captions.",
    ModelRole.VISION: "Describes uploaded pictures and checks scenes or drafts against visual canon.",
}

CUSTOM_PROVIDER_PREFIX = "custom:"
MAX_ENDPOINT_LABEL_LENGTH = 80
MAX_BASE_URL_LENGTH = 500


def is_custom_provider(provider: str | None) -> bool:
    return provider is not None and provider.startswith(CUSTOM_PROVIDER_PREFIX)


def custom_endpoint_id(provider: str) -> str | None:
    if not provider.startswith(CUSTOM_PROVIDER_PREFIX):
        return None
    ident = provider[len(CUSTOM_PROVIDER_PREFIX) :].strip()
    return ident or None


def custom_provider_id(endpoint_id: str) -> str:
    return f"{CUSTOM_PROVIDER_PREFIX}{endpoint_id}"


class CustomEndpoint(BaseModel):
    """Workspace-scoped custom OpenAI-compatible endpoint metadata. Never carries the secret."""

    id: str
    workspace_id: str
    label: str
    base_url: str
    structured_mode: str = "schema"  # "schema" or "prompted"
    supports_images: bool = False
    supports_streaming: bool = True
    has_api_key: bool = False
    key_hint: str = ""
    key_version: int = 1
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    @property
    def provider_id(self) -> str:
        return custom_provider_id(self.id)


class RoleRouteSetting(BaseModel):
    """An explicit provider/model/reasoning override for one task role."""

    role: ModelRole
    provider: str
    model: str
    reasoning_effort: ReasoningEffort = ReasoningEffort.DEFAULT
    # "project" | "workspace" | "default" | "env"
    source: str = "workspace"


class ResolvedRoleRoute(BaseModel):
    """The effective route resolved for one role, without any secret material."""

    role: ModelRole
    provider: str | None = None
    provider_label: str = ""
    model: str | None = None
    reasoning_effort: ReasoningEffort = ReasoningEffort.DEFAULT
    # "project" | "workspace" | "default" | "env" | "none"
    source: str = "none"


# --- <think>...</think> stripping ------------------------------------------------

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
_OPEN_THINK_RE = re.compile(r"<think>.*$", re.IGNORECASE | re.DOTALL)


def strip_thinking(text: str) -> str:
    """Remove leaked ``<think>...</think>`` blocks (and an unclosed trailing ``<think>``).

    Preserves ordinary prose untouched when no ``<think>`` tag is present.
    """
    if not text or "<think" not in text.lower():
        return text
    cleaned = _THINK_BLOCK_RE.sub("", text)
    cleaned = _OPEN_THINK_RE.sub("", cleaned)
    return cleaned.lstrip("\r\n")


class ThinkStreamFilter:
    """Incremental filter that suppresses ``<think>...</think>`` blocks during streaming.

    Handles tag boundaries split arbitrarily across chunks (e.g. ``"<th"`` + ``"ink>"``).
    Only holds back the minimal trailing prefix that could be the start of a tag so normal
    prose streams with zero unnecessary latency.
    """

    _OPEN = "<think>"
    _CLOSE = "</think>"

    def __init__(self) -> None:
        self._in_think = False
        self._buf = ""
        self._emitted_any = False
        self._strip_leading_newlines = False

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        self._buf += chunk
        out: list[str] = []
        while self._buf:
            if self._strip_leading_newlines and not self._in_think:
                stripped = self._buf.lstrip("\r\n")
                if not stripped:
                    self._buf = ""
                    break
                self._buf = stripped
                self._strip_leading_newlines = False
            lower = self._buf.lower()
            if self._in_think:
                end = lower.find(self._CLOSE)
                if end >= 0:
                    self._buf = self._buf[end + len(self._CLOSE) :]
                    self._in_think = False
                    # Swallow leading newlines immediately after </think> before prose,
                    # even when the newlines arrive in the next streamed chunk.
                    if not self._emitted_any:
                        self._strip_leading_newlines = True
                    continue
                # Keep only a suffix that could match the start of "</think>".
                keep = self._partial_suffix_len(lower, self._CLOSE)
                self._buf = self._buf[len(self._buf) - keep :] if keep else ""
                break
            start = lower.find(self._OPEN)
            if start >= 0:
                if start > 0:
                    piece = self._buf[:start]
                    out.append(piece)
                    self._emitted_any = True
                self._buf = self._buf[start + len(self._OPEN) :]
                self._in_think = True
                continue
            keep = self._partial_suffix_len(lower, self._OPEN)
            safe_end = len(self._buf) - keep
            if safe_end > 0:
                piece = self._buf[:safe_end]
                out.append(piece)
                self._emitted_any = True
                self._buf = self._buf[safe_end:]
            break
        return "".join(out)

    def flush(self) -> str:
        """Emit any buffered non-thinking tail once the stream completes."""
        if self._in_think:
            self._buf = ""
            return ""
        tail = self._buf
        self._buf = ""
        return tail

    @staticmethod
    def _partial_suffix_len(lower: str, tag: str) -> int:
        max_len = min(len(lower), len(tag) - 1)
        for length in range(max_len, 0, -1):
            if lower.endswith(tag[:length]):
                return length
        return 0


__all__ = [
    "CUSTOM_PROVIDER_PREFIX",
    "MAX_BASE_URL_LENGTH",
    "MAX_ENDPOINT_LABEL_LENGTH",
    "ROLE_DESCRIPTIONS",
    "ROLE_LABELS",
    "CustomEndpoint",
    "ModelRole",
    "ReasoningEffort",
    "ResolvedRoleRoute",
    "RoleRouteSetting",
    "ThinkStreamFilter",
    "custom_endpoint_id",
    "custom_provider_id",
    "is_custom_provider",
    "strip_thinking",
]
