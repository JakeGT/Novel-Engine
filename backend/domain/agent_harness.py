"""Bounded internal agent harness records, budgets, and tool-turn contracts (ADR-027)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from backend.domain.identity import utcnow


class AgentRunMode(StrEnum):
    INTERACTIVE = "interactive"
    VERIFY_REPAIR = "verify_repair"
    WHAT_IF_SANDBOX = "what_if_sandbox"
    SUBAGENT_AUDIT = "subagent_audit"
    INLINE_COMMENT = "inline_comment"


class AgentRunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    STOPPED_BUDGET = "stopped_budget"
    STOPPED_NO_PROGRESS = "stopped_no_progress"
    CANCELLED = "cancelled"
    FAILED = "failed"

    @property
    def finished(self) -> bool:
        return self not in (AgentRunStatus.QUEUED, AgentRunStatus.RUNNING)


@dataclass(frozen=True)
class AgentBudget:
    """Hard bounds enforced by ``AgentLoopRunner`` before every model/tool step."""

    max_rounds: int = 8
    max_repair_cycles: int = 2
    max_tokens: int = 40_000
    max_tool_calls: int = 20
    compact_after_messages: int = 16


@dataclass(frozen=True)
class ToolCallRequest:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ToolCallResult:
    call_id: str
    name: str
    ok: bool
    summary: str
    data: dict[str, Any] = field(default_factory=dict)
    duration_ms: float = 0.0
    error_code: str | None = None


@dataclass(frozen=True)
class ToolTurnResponse:
    """One model turn inside a bounded tool-calling loop."""

    text: str = ""
    tool_calls: tuple[ToolCallRequest, ...] = ()
    model: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_prompt_tokens: int = 0
    cost_usd: float | None = None
    used_prompted_fallback: bool = False


@dataclass(frozen=True)
class AgentRunRecord:
    """Redacted metadata for one agent harness run. Never carries story prose."""

    workspace_id: str
    project_id: str
    id: str
    mode: AgentRunMode
    status: AgentRunStatus
    branch_id: str | None = None
    target_kind: str | None = None
    target_id: str | None = None
    job_id: str | None = None
    actor_user_id: str | None = None
    rounds_used: int = 0
    tool_calls_used: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    web_touched: bool = False
    summary: str = ""
    error_code: str | None = None
    created_at: datetime = field(default_factory=utcnow)
    finished_at: datetime | None = None


@dataclass(frozen=True)
class AgentRunEvent:
    """Append-only redacted trace item shown to authors as plain-language steps."""

    workspace_id: str
    project_id: str
    run_id: str
    seq: int
    kind: str  # "tool_call", "check", "compact", "status", "subagent", "falsifier"
    name: str
    outcome: str  # "ok", "refused", "error", "dropped", "kept", "stopped"
    label: str  # Plain-language description with no story prose or secret values
    duration_ms: float = 0.0
    tokens_delta: int = 0
    created_at: datetime = field(default_factory=utcnow)


# Plain-language labels for tool trace steps (keeps author UI free of internal jargon).
TOOL_PLAIN_LABELS: dict[str, str] = {
    "list_stories": "Checked available stories",
    "search_entries": "Searched the story bible",
    "read_entry": "Read an entry and its facts",
    "list_plan": "Reviewed the story plan",
    "read_scene": "Read a scene and its plan card",
    "timeline": "Checked the timeline",
    "record_history": "Checked a record's history",
    "open_reviews": "Looked at waiting suggestions",
    "suggest_changes": "Drafted suggestions for review",
    "search_passages": "Searched your writing",
    "impact_preview": "Checked what a change touches",
    "run_checks": "Checked continuity and story rules",
    "propose_prose_patch": "Prepared a targeted edit",
    "web_search": "Searched the web for research",
    "fetch_page": "Read a web research page",
    "generate_visual_draft": "Started a picture draft",
}


def plain_tool_label(name: str, *, ok: bool, as_known_by: bool = False) -> str:
    if name == "read_entry" and as_known_by:
        return "Checked what a character knows" if ok else "Could not check character knowledge"
    base = TOOL_PLAIN_LABELS.get(name, f"Used {name.replace('_', ' ')}")
    return base if ok else f"{base} (could not finish)"
