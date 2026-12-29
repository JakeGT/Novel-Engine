"""Shared wiring helper for the bounded agent harness, inline comments, and research (ADR-027)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from backend.services.agent_runtime import AgentLoopRunner
from backend.services.agent_tools import default_agent_tool_registry

if TYPE_CHECKING:
    from backend.container import Container


def wire_agent_harness(
    container: Container,
    *,
    run_store: Any,
    comment_store: Any = None,
    research_store: Any = None,
    research_adapter: Any = None,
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
    studio = container.studio_service
    previews = studio.previews if studio is not None else None
    tenancy = container.tenancy_service
    local_mode = not container.settings.is_hosted
    if studio is not None:
        studio.agent_runtime = container.agent_runtime
        studio.rule_service = container.rule_service

    if comment_store is not None:
        from backend.services.comment_service import CommentService

        container.comment_store = comment_store
        container.comment_service = CommentService(
            store=comment_store,
            reader=container.canon_repository,
            journal=container.journal,
            mutations=container.mutation_service,
            sources=container.source_service,
            studio=studio,
            agent_runtime=container.agent_runtime,
            previews=previews,
            tenancy=tenancy,
            local_mode=local_mode,
        )

    if research_store is not None and research_adapter is not None:
        from backend.services.research_service import ResearchService, register_research_tools

        container.research_store = research_store
        container.research_service = ResearchService(
            store=research_store,
            adapter=research_adapter,
            mutations=container.mutation_service,
            reader=container.canon_repository,
            journal=container.journal,
            tenancy=tenancy,
            local_mode=local_mode,
        )
        register_research_tools(container.agent_tools, container.research_service)
        purge = container.workspace_purge
        if purge is not None and hasattr(purge, "attach_research"):
            purge.attach_research(research_store)

    what_ifs = container.what_if_service
    runner = container.job_runner
    if what_ifs is not None and runner is not None:
        from backend.services.what_if_agent import WhatIfAgentService

        container.what_if_agent = WhatIfAgentService(
            what_ifs=what_ifs,
            agent_runtime=container.agent_runtime,
            runner=runner,
            previews=previews,
            tenancy=tenancy,
            local_mode=local_mode,
        )
        container.what_if_agent.register_jobs()

    from backend.services.review_bundles import ReviewBundleService

    container.review_bundles = ReviewBundleService(
        plan_service=container.plan_service,
        studio=studio,
        reader=container.canon_repository,
        tenancy=tenancy,
        local_mode=local_mode,
    )
    if runner is not None:
        from backend.services.subagent_audit import SubagentAuditService

        container.subagent_audit = SubagentAuditService(
            bundler=container.review_bundles,
            ai=container.ai,
            runner=runner,
            reader=container.canon_repository,
            run_store=run_store,
            comment_store=comment_store,
            settings=container.settings,
            credentials=container.credential_service,
            usage=container.usage_service,
            previews=previews,
            tenancy=tenancy,
            local_mode=local_mode,
            model=model,
        )
        container.subagent_audit.register_jobs()


__all__ = ["wire_agent_harness"]
