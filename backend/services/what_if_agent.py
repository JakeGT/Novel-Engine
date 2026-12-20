"""Long-running autonomous agent runs isolated inside a forked What-If branch (HAR-004, ADR-027).

The main branch is never modified. Every tool call and suggestion runs inside
``working_in(what_if.id)`` with leased job heartbeats, spend confirmation, and
cancellation checks. If stopped by budget cap, no-progress guard, or author
cancellation, the forked What-If branch retains all partial work for inspection.
"""

from __future__ import annotations

import logging
from typing import Any

from backend.domain.agent_harness import AgentBudget, AgentRunMode
from backend.domain.branching import working_in
from backend.domain.errors import ValidationError
from backend.domain.identity import AccessScope
from backend.domain.jobs import Job
from backend.domain.journal import Branch
from backend.domain.prompts import prompt_version
from backend.domain.tenancy import Permission
from backend.services.job_runner import JobContext, JobSubmission
from backend.services.send_preview import ask_before_sending

logger = logging.getLogger(__name__)

WHAT_IF_AGENT_JOB = "what_if_agent"
WHAT_IF_PROMPT_VERSION = prompt_version("what-if-sandbox-agent")
MAX_GOAL_CHARS = 4000


def what_if_agent_messages(goal: str, branch_name: str) -> list[dict[str, str]]:
    return [
        {
            "role": "system",
            "content": (
                "You are exploring a fictional 'what if' sandbox branch. "
                "The main story is untouched. Read the current plan and entries, "
                "use suggest_changes to explore coherent consequences inside this branch, "
                "and finish with a concise summary of what you tried."
            ),
        },
        {
            "role": "user",
            "content": f"What-if branch: {branch_name}\nGoal:\n{goal}",
        },
    ]


class WhatIfAgentService:
    def __init__(
        self,
        *,
        what_ifs: Any,
        agent_runtime: Any,
        runner: Any,
        previews: Any = None,
        tenancy: Any = None,
        local_mode: bool = False,
    ) -> None:
        self._what_ifs = what_ifs
        self._agent_runtime = agent_runtime
        self._runner = runner
        self._previews = previews
        self._tenancy = tenancy
        self._local_mode = local_mode

    def register_jobs(self) -> None:
        self._runner.register(WHAT_IF_AGENT_JOB, self.run_job, keeps_partial=True)

    async def _authorize(
        self, scope: AccessScope, workspace_id: str, project_id: str, permission: Permission
    ) -> None:
        if self._local_mode or self._tenancy is None:
            return
        await self._tenancy.require_project(scope, workspace_id, project_id, permission)

    async def start(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        goal: str,
        title: str = "",
        max_rounds: int = 8,
        max_tokens: int = 32_000,
        idempotency_key: str = "",
        confirmed_tokens: int | None = None,
    ) -> tuple[Job, Branch, int]:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        cleaned_goal = goal.strip()
        if not cleaned_goal:
            raise ValidationError("Describe what you want the assistant to try.")
        if len(cleaned_goal) > MAX_GOAL_CHARS:
            raise ValidationError(f"Keep the goal under {MAX_GOAL_CHARS} characters.")
        rounds = max(1, min(int(max_rounds), 20))
        tokens = max(1000, min(int(max_tokens), 120_000))
        estimated = min(tokens, max(2000, len(cleaned_goal.split()) * 10 + rounds * 600))

        if self._previews is not None:
            from backend.domain.context_parts import MediaLimits

            preview = await self._previews.preview(
                scope,
                workspace_id,
                words=len(cleaned_goal.split()),
                estimated_tokens=estimated,
                media=[],
                limits=MediaLimits(),
            )
            ask_before_sending(
                preview,
                estimated_tokens=estimated,
                confirmed_tokens=confirmed_tokens,
                threshold=None,
                doing="Running a what-if exploration",
            )

        if idempotency_key and hasattr(self._runner, "find_by_key"):
            existing_job = await self._runner.find_by_key(
                scope, workspace_id, project_id, idempotency_key
            )
            if existing_job is not None:
                existing_branch_id = str(existing_job.payload.get("what_if_id") or "")
                existing_branch = await self._what_ifs.get(
                    scope, workspace_id, project_id, existing_branch_id
                )
                return existing_job, existing_branch, estimated

        branch_name = (title.strip() or f"Sandbox: {cleaned_goal[:48]}").strip()[:120]
        branch = await self._what_ifs.start(
            scope,
            workspace_id,
            project_id,
            name=branch_name,
            description=f"Sandbox exploration: {cleaned_goal[:500]}",
        )
        job: Job = await self._runner.submit(
            scope,
            workspace_id,
            project_id,
            JobSubmission(
                kind=WHAT_IF_AGENT_JOB,
                payload={
                    "what_if_id": branch.id,
                    "branch_name": branch.name,
                    "goal": cleaned_goal,
                    "max_rounds": rounds,
                    "max_tokens": tokens,
                },
                idempotency_key=idempotency_key,
            ),
        )
        return job, branch, estimated

    async def run_job(self, ctx: JobContext) -> dict[str, Any]:
        payload = ctx.job.payload
        what_if_id = str(payload["what_if_id"])
        branch_name = str(payload.get("branch_name") or "What-if sandbox")
        goal = str(payload.get("goal") or "")
        rounds = int(payload.get("max_rounds", 8))
        max_tokens = int(payload.get("max_tokens", 32_000))
        msgs = what_if_agent_messages(goal, branch_name)
        ctx.partial = {"what_if_id": what_if_id, "branch_name": branch_name}
        await ctx.step("Opening what-if branch", 5)
        with working_in(what_if_id):
            async with ctx.holding():
                outcome = await self._agent_runtime.run(
                    ctx.scope,
                    mode=AgentRunMode.WHAT_IF_SANDBOX,
                    system_prompt=msgs[0]["content"],
                    user_prompt=msgs[1]["content"],
                    branch_id=what_if_id,
                    target_kind="what_if",
                    target_id=what_if_id,
                    job_id=ctx.job.id,
                    budget=AgentBudget(
                        max_rounds=rounds,
                        max_tokens=max_tokens,
                        max_tool_calls=max(6, rounds * 2),
                    ),
                    allow_writes=True,
                    on_step=ctx.step,
                    is_cancelled=(ctx.is_cancelled if hasattr(ctx, "is_cancelled") else None),
                )
        await ctx.step("Finished what-if run", 98)
        logger.debug("what_if_agent done prompt=%s run=%s", WHAT_IF_PROMPT_VERSION, outcome.run.id)
        return {
            "what_if_id": what_if_id,
            "agent_run_id": outcome.run.id,
            "status": outcome.run.status.value,
            "summary": outcome.text[:1000] or outcome.run.summary,
        }
