"""Contract tests for isolated What-If sandbox autonomous agent runs (HAR-004, ADR-027)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from backend.domain.agent_harness import ToolCallRequest, ToolTurnResponse
from backend.domain.canon.plans import PlanKind
from backend.domain.identity import AccessScope, AuthMode
from backend.domain.jobs import JobStatus
from backend.domain.operations import CreateEntityOp, CreatePlanItemOp
from backend.services.schema_service import publish_starter_schema

pytestmark = pytest.mark.contract


def _seed_main_story(container: Any) -> tuple[str, str, str, int]:
    ws = container.settings.AUTH_LOCAL_WORKSPACE_ID
    prj = container.settings.AUTH_LOCAL_PROJECT_ID
    scope = AccessScope(
        actor_user_id="local-user",
        auth_mode=AuthMode.LOCAL,
        workspace_id=ws,
        project_id=prj,
    )

    async def _run() -> tuple[str, str, str, int]:
        await publish_starter_schema(
            container.schema_versions,
            workspace_id=ws,
            project_id=prj,
            created_by_user_id=scope.actor_user_id,
        )
        branch = await container.journal.working_branch(workspace_id=ws, project_id=prj)
        head = await container.canon_repository.get_head(
            workspace_id=ws, project_id=prj, branch_id=branch.id
        )
        proposal = await container.mutation_service.propose(
            scope,
            workspace_id=ws,
            project_id=prj,
            operations=[
                CreateEntityOp(id="tmp:mara", type="Character", name="Mara Voss"),
                CreatePlanItemOp(id="tmp:sc1", kind=PlanKind.SCENE, title="Harbour watch"),
            ],
            expected_head=head,
        )
        committed = await container.mutation_service.commit(scope, proposal.id)
        return ws, prj, branch.id, committed.revision

    return asyncio.run(_run())


def test_what_if_agent_runs_in_forked_branch_without_touching_main(
    auth_client: Any, fake_container: Any
) -> None:
    ws, prj, main_branch_id, main_head_before = _seed_main_story(fake_container)
    fake_container.ai.queue(
        ToolTurnResponse(
            text="",
            tool_calls=(
                ToolCallRequest(
                    id="call_1",
                    name="suggest_changes",
                    arguments={
                        "title": "Add harbour lookout",
                        "summary": "Sandbox lookout added inside what-if.",
                        "operations": [
                            {
                                "op": "create_entity",
                                "id": "tmp:lookout",
                                "type": "Character",
                                "name": "Sandbox Lookout",
                            }
                        ],
                    },
                ),
            ),
            prompt_tokens=120,
            completion_tokens=45,
        )
    )
    fake_container.ai.queue(
        ToolTurnResponse(
            text="Explored the harbour lookout idea inside the what-if branch.",
            tool_calls=(),
            prompt_tokens=80,
            completion_tokens=30,
        )
    )

    resp = auth_client.post(
        f"/api/v1/projects/{prj}/agent-runs/what-if",
        json={
            "title": "What if Mara had a lookout?",
            "goal": "Explore adding a harbour lookout without touching main.",
            "max_rounds": 4,
        },
    )
    assert resp.status_code == 202, resp.text
    started = resp.json()
    assert started["what_if_id"] != main_branch_id
    assert started["branch_name"] == "What if Mara had a lookout?"

    ran = asyncio.run(fake_container.job_runner.run_pending())
    assert len(ran) == 1

    # Main branch canon head and entities remain untouched.
    main_head_after = asyncio.run(
        fake_container.canon_repository.get_head(
            workspace_id=ws, project_id=prj, branch_id=main_branch_id
        )
    )
    assert main_head_after == main_head_before
    main_entities = asyncio.run(
        fake_container.canon_repository.list_entities(workspace_id=ws, project_id=prj, limit=50)
    )
    assert [e.name for e in main_entities] == ["Mara Voss"]

    # Trace recorded under what_if_sandbox mode.
    traces = auth_client.get(
        f"/api/v1/projects/{prj}/agent-runs",
        params={"job_id": started["job_id"]},
    )
    assert traces.status_code == 200, traces.text
    items = traces.json()["items"]
    assert len(items) == 1
    assert items[0]["mode"] == "what_if_sandbox"
    assert items[0]["branch_id"] == started["what_if_id"]
    assert items[0]["status"] == "succeeded"


def test_what_if_agent_budget_stop_and_cancel_preserve_partial_branch(
    auth_client: Any, fake_container: Any
) -> None:
    ws, prj, main_branch_id, main_head_before = _seed_main_story(fake_container)
    # Only 1 round allowed, yet the model keeps issuing tool calls.
    fake_container.ai.queue(
        ToolTurnResponse(
            text="",
            tool_calls=(
                ToolCallRequest(
                    id="call_1",
                    name="search_story",
                    arguments={"query": "Mara"},
                ),
            ),
            prompt_tokens=60,
            completion_tokens=20,
        )
    )
    fake_container.ai.queue(
        ToolTurnResponse(
            text="Should not be reached.",
            tool_calls=(),
            prompt_tokens=40,
            completion_tokens=10,
        )
    )

    resp = auth_client.post(
        f"/api/v1/projects/{prj}/agent-runs/what-if",
        json={"goal": "Search Mara repeatedly.", "max_rounds": 1},
    )
    assert resp.status_code == 202, resp.text
    started = resp.json()
    asyncio.run(fake_container.job_runner.run_pending())

    traces = auth_client.get(
        f"/api/v1/projects/{prj}/agent-runs",
        params={"job_id": started["job_id"]},
    )
    assert traces.status_code == 200
    assert traces.json()["items"][0]["status"] == "stopped_budget"

    # Forked branch still exists and main is unchanged.
    branch = asyncio.run(
        fake_container.journal.get_branch(
            workspace_id=ws, project_id=prj, branch_id=started["what_if_id"]
        )
    )
    assert branch is not None
    assert (
        asyncio.run(
            fake_container.canon_repository.get_head(
                workspace_id=ws, project_id=prj, branch_id=main_branch_id
            )
        )
        == main_head_before
    )

    # Now test cancellation before execution preserves the forked branch and partial status.
    resp2 = auth_client.post(
        f"/api/v1/projects/{prj}/agent-runs/what-if",
        json={"goal": "Explore cancelling mid-run.", "max_rounds": 3},
    )
    assert resp2.status_code == 202
    started2 = resp2.json()
    cancel_resp = auth_client.post(f"/api/v1/projects/{prj}/jobs/{started2['job_id']}/cancel")
    assert cancel_resp.status_code == 200, cancel_resp.text
    assert cancel_resp.json()["status"] == JobStatus.CANCELLED.value
    branch2 = asyncio.run(
        fake_container.journal.get_branch(
            workspace_id=ws, project_id=prj, branch_id=started2["what_if_id"]
        )
    )
    assert branch2 is not None
