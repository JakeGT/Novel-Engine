"""Shared wiring helper for the bounded agent harness and inline comments (ADR-027)."""

from __future__ import annotations

from typing import Any

from backend.services.agent_runtime import AgentLoopRunner
from backend.services.agent_tools import default_agent_tool_registry


def wire_agent_harness(
    container: Any,
    *,
    run_store: Any,
    comment_store: Any = None,
    model: str | None = None,
) -> None:
    container.agent_run_store = run_store
    container.agent_tools = default_agent_tool_registry()
    container.agent_runtime = AgentLoopRunner(
        ai=container.ai,
        tools=container.agent_tools,
        store=run_store,
        container_provider=lambda: container,
        settings=container.settings,
        credentials=container.credential_service,
        usage=container.usage_service,
        model=model,
    )
    studio = getattr(container, "studio_service", None)
    if studio is not None:
        studio.agent_runtime = container.agent_runtime

    if comment_store is not None:
        from backend.services.comment_service import CommentService

        container.comment_store = comment_store
        container.comment_service = CommentService(
            store=comment_store,
            reader=container.canon_repository,
            journal=container.journal,
            mutations=container.mutation_service,
            sources=getattr(container, "source_service", None),
            studio=studio,
            agent_runtime=container.agent_runtime,
            previews=getattr(studio, "previews", None) if studio is not None else None,
            tenancy=getattr(container, "tenancy_service", None),
            local_mode=not container.settings.is_hosted,
        )


__all__ = ["wire_agent_harness"]
